// gt-console-host.swift: the native gt console window on macOS (gt 0.23.0, design 27 D9).
//
// Built on this Mac by gt_ui_host.py (swiftc -O, ad-hoc signed, hardened runtime) into
// ~/.claude/golden-thread/bin/gt.app. Nothing here is shipped as a binary.
//
// What it does: shows gt's own loopback pages (http://127.0.0.1:<port>) in a WKWebView window named gt.
//   * The URL (it carries the session token) comes ONLY from a mode-600 file in a fixed folder the host holds
//     open (~/.claude/golden-thread/ui/host/inbox), read with openat on that descriptor and unlinked before use.
//     Never from argv, never from an Apple Event. Nothing here logs a URL or a token (paths only, to stderr).
//   * Each window may load only its own origin. A clicked web link asks first (full URL, one sheet at a time);
//     everything else elsewhere is cancelled and opened nowhere.
//   * A non-persistent data store: no cookies, cache or storage are written.
//   * Started with --gt-launch (by gt_ui.py open): wait up to 30 s for a URL. Started from the Dock, Finder or
//     Spotlight: run Contents/Resources/launch.sh once, which runs `gt_ui.py open`, which verifies this very
//     process (its CDHash) before it hands over a URL.
import AppKit
import Darwin
import WebKit

let inboxPath = NSHomeDirectory() + "/.claude/golden-thread/ui/host/inbox"
let launchedByGt = CommandLine.arguments.contains("--gt-launch")
let urlFileName = try! NSRegularExpression(pattern: "^[0-9a-f]{32}\\.url$")

func note(_ s: String) {
    FileHandle.standardError.write(("gt window: " + s + "\n").data(using: .utf8)!)
}

// Commands typed into the console are sent as typed: no smart quotes or dashes, no text replacement, no
// autocorrection. The registration domain (memory only, nothing written); the argument domain (also volatile)
// makes it hold even where the owner turned smart quotes on for every app.
let typingOff: [String: Any] = [
    "NSAutomaticQuoteSubstitutionEnabled": false, "NSAutomaticDashSubstitutionEnabled": false,
    "NSAutomaticTextReplacementEnabled": false, "NSAutomaticSpellingCorrectionEnabled": false,
    "WebAutomaticQuoteSubstitutionEnabled": false, "WebAutomaticDashSubstitutionEnabled": false,
    "WebAutomaticTextReplacementEnabled": false, "WebAutomaticSpellingCorrectionEnabled": false,
]
UserDefaults.standard.register(defaults: typingOff)
var argDomain = UserDefaults.standard.volatileDomain(forName: UserDefaults.argumentDomain)
for (k, v) in typingOff { argDomain[k] = v }
UserDefaults.standard.setVolatileDomain(argDomain, forName: UserDefaults.argumentDomain)

// MARK: - URL handoff

struct LoopbackURL {
    let url: URL
    let port: Int
}

/// One line `http://127.0.0.1:<1024-65535>/<path>[#fragment]`, no user info.
func parseLoopback(_ raw: String) -> LoopbackURL? {
    var t = raw
    if t.hasSuffix("\n") { t.removeLast() }
    let prefix = "http://127.0.0.1:"
    guard t.count <= 4000, !t.contains("\n"), !t.contains("\r"), t.hasPrefix(prefix) else { return nil }
    let rest = t.dropFirst(prefix.count)
    let digits = rest.prefix(while: { $0 >= "0" && $0 <= "9" })
    guard (1...5).contains(digits.count), rest.dropFirst(digits.count).first == "/",
          let port = Int(digits), port >= 1024, port <= 65535,
          let u = URL(string: t), u.scheme == "http", u.host == "127.0.0.1", u.port == port,
          u.user == nil, u.password == nil else { return nil }
    return LoopbackURL(url: u, port: port)
}

/// The inbox folder, opened once (O_DIRECTORY|O_NOFOLLOW) and checked by fstat: ours, nothing for group/other.
final class Inbox {
    let fd: Int32

    init?(path: String) {
        let d = open(path, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC)
        guard d >= 0 else { return nil }
        var st = stat()
        guard fstat(d, &st) == 0, st.st_uid == getuid(), (st.st_mode & 0o077) == 0 else {
            close(d)
            return nil
        }
        fd = d
    }

    private func names() -> [String] {
        let copy = dup(fd)
        guard copy >= 0, let dir = fdopendir(copy) else { return [] }
        defer { closedir(dir) }
        rewinddir(dir)
        var out: [String] = []
        while let e = readdir(dir) {
            let name = withUnsafePointer(to: e.pointee.d_name) {
                $0.withMemoryRebound(to: CChar.self, capacity: 1024) { String(cString: $0) }
            }
            if urlFileName.firstMatch(in: name, range: NSRange(name.startIndex..., in: name)) != nil {
                out.append(name)
            }
        }
        return out.sorted()
    }

    /// Every acceptable URL file, each unlinked before use. A file that fails a rule is left unread.
    func take() -> [LoopbackURL] {
        var out: [LoopbackURL] = []
        for name in names() {
            let f = openat(fd, name, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC)
            if f < 0 { continue }
            var st = stat()
            let now = time(nil)
            guard fstat(f, &st) == 0, (st.st_mode & S_IFMT) == S_IFREG, st.st_uid == getuid(),
                  (st.st_mode & 0o077) == 0, st.st_size > 0, st.st_size <= 4096,
                  abs(now - st.st_mtimespec.tv_sec) <= 10 else {
                close(f)
                continue
            }
            var buf = [UInt8](repeating: 0, count: 4097)
            let n = read(f, &buf, 4097)
            close(f)
            guard n > 0, n <= 4096 else { continue }
            unlinkat(fd, name, 0)
            if let s = String(bytes: buf[0..<n], encoding: .utf8), let u = parseLoopback(s) {
                out.append(u)
            } else {
                note("refused a malformed URL file in the inbox")
            }
        }
        return out
    }
}

// MARK: - the web view

final class GTWebView: WKWebView {
    var port = 0
    weak var host: Host?

    /// Context-menu items that would bypass the leave-page check (Reload, Back, Forward) or the loopback rule
    /// (open in a new window, download a linked file, image or media). Copy, Copy Link, Look Up and spelling stay.
    static let removedItems: Set<String> = [
        "WKMenuItemIdentifierReload", "WKMenuItemIdentifierGoBack", "WKMenuItemIdentifierGoForward",
        "WKMenuItemIdentifierOpenLinkInNewWindow", "WKMenuItemIdentifierOpenImageInNewWindow",
        "WKMenuItemIdentifierOpenFrameInNewWindow", "WKMenuItemIdentifierOpenMediaInNewWindow",
        "WKMenuItemIdentifierDownloadLinkedFile", "WKMenuItemIdentifierDownloadImage",
        "WKMenuItemIdentifierDownloadMedia",
    ]

    static func filter(_ menu: NSMenu) {
        for item in menu.items.reversed() where removedItems.contains(item.identifier?.rawValue ?? "") {
            menu.removeItem(item)
        }
        var lastWasSeparator = true
        for item in menu.items {
            if item.isSeparatorItem && lastWasSeparator { menu.removeItem(item) } else { lastWasSeparator = item.isSeparatorItem }
        }
        if let last = menu.items.last, last.isSeparatorItem { menu.removeItem(last) }
    }

    override func willOpenMenu(_ menu: NSMenu, with event: NSEvent) {
        GTWebView.filter(menu)
        super.willOpenMenu(menu, with: event)
        host?.menuObserver?(menu)
    }
}

func isLoopbackHost(_ h: String?) -> Bool {
    guard let h = h?.lowercased() else { return false }
    return h == "localhost" || h.hasSuffix(".localhost") || h.hasPrefix("127.") || h == "::1" || h == "[::1]"
        || h == "0.0.0.0" || h == "0"
}

// MARK: - the app

final class Host: NSObject, NSApplicationDelegate, NSWindowDelegate, WKNavigationDelegate, WKUIDelegate,
    WKDownloadDelegate {
    let store = WKWebsiteDataStore.nonPersistent()
    var windows: [NSWindow] = []
    var latest: LoopbackURL?
    var inbox: Inbox?
    var watch: DispatchSourceFileSystemObject?
    var titles: [ObjectIdentifier: NSKeyValueObservation] = [:]
    var ended: [ObjectIdentifier: Date] = [:]
    var linkSheetUp = false
    var lastAlert: NSAlert?
    var quitConfirmed = false
    let started = Date()
    var launchExited = false
    var launchErr = Data()

    // The panels the page asks for. A test build swaps these for scripted answers.
    var savePanel: (String, NSWindow?, @escaping (URL?) -> Void) -> Void = Host.realSavePanel
    var openPanel: (WKOpenPanelParameters, NSWindow?, @escaping ([URL]?) -> Void) -> Void = Host.realOpenPanel
    var menuObserver: ((NSMenu) -> Void)?

    // MARK: start

    func applicationDidFinishLaunching(_ n: Notification) {
        NSWindow.allowsAutomaticWindowTabbing = false
        NSApp.setActivationPolicy(.regular)
        buildMenu()
        openInbox()
        if launchedByGt {
            DispatchQueue.main.asyncAfter(deadline: .now() + 30) {
                if self.windows.isEmpty && self.latest == nil { NSApp.terminate(nil) }
            }
        } else {
            runLaunchScript()
        }
        #if GT_HOST_SELFTEST
        HostSelfTest.attach(self)
        #endif
    }

    func openInbox() {
        if let box = Inbox(path: inboxPath) {
            inbox = box
            let src = DispatchSource.makeFileSystemObjectSource(fileDescriptor: box.fd, eventMask: .write, queue: .main)
            src.setEventHandler { [weak self] in self?.drain() }
            src.resume()
            watch = src
            drain()
        } else if Date().timeIntervalSince(started) < 30 {
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) { self.openInbox() }
        } else {
            note("the inbox folder is missing or not private: " + inboxPath)
        }
    }

    func drain() {
        guard let box = inbox else { return }
        for u in box.take() {
            latest = u
            openWindow(u.url, port: u.port)
        }
    }

    func applicationDidBecomeActive(_ n: Notification) { drain() }

    /// Started from the Dock, Finder or Spotlight: launch.sh runs `gt_ui.py open`, which hands this process a URL
    /// once it has checked its CDHash. Its stdout (the URL) is discarded; its stderr is kept for an error.
    func runLaunchScript() {
        let script = Bundle.main.bundleURL.appendingPathComponent("Contents/Resources/launch.sh").path
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/bin/sh")
        p.arguments = [script]
        p.standardInput = FileHandle.nullDevice
        p.standardOutput = FileHandle.nullDevice
        let err = Pipe()
        p.standardError = err
        err.fileHandleForReading.readabilityHandler = { [weak self] h in
            let d = h.availableData
            DispatchQueue.main.async {
                guard let self = self else { return }
                self.launchErr.append(d)
                if self.launchErr.count > 16384 { self.launchErr = self.launchErr.suffix(8192) }
            }
        }
        p.terminationHandler = { [weak self] proc in
            DispatchQueue.main.async { self?.launchDone(proc.terminationStatus) }
        }
        do {
            try p.run()
        } catch {
            launchDone(127)
        }
    }

    func launchDone(_ status: Int32) {
        launchExited = true
        if status != 0 {
            let lines = String(decoding: launchErr, as: UTF8.self).split(separator: "\n")
            let a = NSAlert()
            a.messageText = "gt could not open the console"
            a.informativeText = lines.last.map(String.init) ?? "gt_ui.py open exited with status \(status)."
            a.runModal()
            NSApp.terminate(nil)
            return
        }
        let wait = max(0.0, 20.0 - Date().timeIntervalSince(started))
        DispatchQueue.main.asyncAfter(deadline: .now() + wait) {
            if self.windows.isEmpty { NSApp.terminate(nil) }
        }
    }

    // MARK: windows

    func makeConfig() -> WKWebViewConfiguration {
        let c = WKWebViewConfiguration()
        c.websiteDataStore = store
        c.preferences.javaScriptCanOpenWindowsAutomatically = false
        return c
    }

    @discardableResult
    func openWindow(_ url: URL?, port: Int, config: WKWebViewConfiguration? = nil) -> GTWebView {
        let frame = NSRect(x: 0, y: 0, width: 1320, height: 900)
        let wv = GTWebView(frame: frame, configuration: config ?? makeConfig())
        wv.port = port
        wv.host = self
        wv.navigationDelegate = self
        wv.uiDelegate = self
        wv.allowsBackForwardNavigationGestures = false
        let w = NSWindow(contentRect: frame, styleMask: [.titled, .closable, .miniaturizable, .resizable],
                         backing: .buffered, defer: false)
        w.isReleasedWhenClosed = false
        w.isRestorable = false
        w.minSize = NSSize(width: 640, height: 480)
        w.collectionBehavior.insert(.fullScreenPrimary)
        w.contentView = wv
        w.title = "gt"
        w.delegate = self
        if let last = windows.last {
            w.setFrameTopLeftPoint(w.cascadeTopLeft(from: NSPoint(x: last.frame.minX, y: last.frame.maxY)))
        } else {
            w.center()
        }
        titles[ObjectIdentifier(w)] = wv.observe(\.title, options: [.new]) { [weak w] v, _ in
            if let t = v.title, !t.isEmpty { w?.title = t }
        }
        windows.append(w)
        w.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        if let url = url { wv.load(URLRequest(url: url)) }
        return wv
    }

    func windowWillClose(_ n: Notification) {
        guard let w = n.object as? NSWindow else { return }
        titles[ObjectIdentifier(w)] = nil
        if let wv = w.contentView as? WKWebView { ended[ObjectIdentifier(wv)] = nil }
        windows.removeAll { $0 == w }
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ s: NSApplication) -> Bool { true }

    @objc func newWindow(_ sender: Any?) {
        guard let u = latest else { return }
        openWindow(u.url, port: u.port)
    }

    func keyWebView() -> GTWebView? {
        (NSApp.keyWindow?.contentView as? GTWebView) ?? (NSApp.mainWindow?.contentView as? GTWebView)
            ?? (windows.last?.contentView as? GTWebView)
    }

    @objc func reloadPage(_ sender: Any?) {
        guard let wv = keyWebView(), let w = wv.window else { return }
        confirmLeave(w) { ok in if ok { wv.reload() } }
    }

    @objc func actualSize(_ sender: Any?) { keyWebView()?.pageZoom = 1.0 }
    @objc func zoomIn(_ sender: Any?) { if let wv = keyWebView() { wv.pageZoom = min(3.0, wv.pageZoom * 1.1) } }
    @objc func zoomOut(_ sender: Any?) { if let wv = keyWebView() { wv.pageZoom = max(0.5, wv.pageZoom / 1.1) } }

    func buildMenu() {
        let main = NSMenu()
        func top(_ title: String) -> NSMenu {
            let item = NSMenuItem()
            let m = NSMenu(title: title)
            item.submenu = m
            main.addItem(item)
            return m
        }
        let app = top("gt")
        app.addItem(withTitle: "Hide gt", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        let others = app.addItem(withTitle: "Hide Others", action: #selector(NSApplication.hideOtherApplications(_:)),
                                 keyEquivalent: "h")
        others.keyEquivalentModifierMask = [.command, .option]
        app.addItem(withTitle: "Show All", action: #selector(NSApplication.unhideAllApplications(_:)), keyEquivalent: "")
        app.addItem(.separator())
        app.addItem(withTitle: "Quit gt", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        // Cmd+N belongs to the page (a new Console tab); a new window is Shift+Cmd+N.
        let file = top("File")
        file.addItem(withTitle: "New Window", action: #selector(newWindow(_:)), keyEquivalent: "N").target = self
        file.addItem(withTitle: "Close Window", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        let edit = top("Edit")
        edit.addItem(withTitle: "Undo", action: Selector(("undo:")), keyEquivalent: "z")
        edit.addItem(withTitle: "Redo", action: Selector(("redo:")), keyEquivalent: "Z")
        edit.addItem(.separator())
        edit.addItem(withTitle: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        edit.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        edit.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        edit.addItem(withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        let view = top("View")
        view.addItem(withTitle: "Reload", action: #selector(reloadPage(_:)), keyEquivalent: "r").target = self
        view.addItem(.separator())
        view.addItem(withTitle: "Actual Size", action: #selector(actualSize(_:)), keyEquivalent: "0").target = self
        view.addItem(withTitle: "Zoom In", action: #selector(zoomIn(_:)), keyEquivalent: "=").target = self
        view.addItem(withTitle: "Zoom Out", action: #selector(zoomOut(_:)), keyEquivalent: "-").target = self
        let win = top("Window")
        win.addItem(withTitle: "Minimize", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        win.addItem(withTitle: "Zoom", action: #selector(NSWindow.performZoom(_:)), keyEquivalent: "")
        win.addItem(.separator())
        win.addItem(withTitle: "Bring All to Front", action: #selector(NSApplication.arrangeInFront(_:)), keyEquivalent: "")
        NSApp.mainMenu = main
        NSApp.windowsMenu = win
    }

    // MARK: leaving a live console

    /// WKWebView asks no beforeunload question, so the host asks: the console mirrors its armed state in
    /// body[data-unload]. No answer within 1 s counts as not armed.
    func isArmed(_ wv: WKWebView, _ done: @escaping (Bool) -> Void) {
        var answered = false
        let finish: (Bool) -> Void = { v in
            if !answered {
                answered = true
                done(v)
            }
        }
        wv.evaluateJavaScript("document.body && document.body.getAttribute(\"data-unload\")") { r, _ in
            finish((r as? String) == "armed")
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 1) { finish(false) }
    }

    func confirmLeave(_ w: NSWindow, _ proceed: @escaping (Bool) -> Void) {
        guard let wv = w.contentView as? WKWebView else { return proceed(true) }
        if w.attachedSheet != nil { return proceed(false) }
        isArmed(wv) { armed in
            if !armed { return proceed(true) }
            let a = NSAlert()
            a.messageText = "A console is still live (a session, a running turn or an unsent draft). Close anyway?"
            a.addButton(withTitle: "Close")
            a.addButton(withTitle: "Cancel")
            self.lastAlert = a
            a.beginSheetModal(for: w) { r in
                self.lastAlert = nil
                proceed(r == .alertFirstButtonReturn)
            }
        }
    }

    func windowShouldClose(_ w: NSWindow) -> Bool {
        confirmLeave(w) { ok in if ok { w.close() } }
        return false
    }

    func applicationShouldTerminate(_ s: NSApplication) -> NSApplication.TerminateReply {
        if quitConfirmed || windows.isEmpty { return .terminateNow }
        var pending = windows
        func next() {
            guard let w = pending.first else {
                quitConfirmed = true
                NSApp.reply(toApplicationShouldTerminate: true)
                return
            }
            pending.removeFirst()
            confirmLeave(w) { ok in
                if ok { next() } else { NSApp.reply(toApplicationShouldTerminate: false) }
            }
        }
        next()
        return .terminateLater
    }

    // MARK: navigation policy

    func allowed(_ u: URL?, _ port: Int) -> Bool {
        guard let u = u else { return false }
        let s = u.absoluteString
        if s == "about:blank" || s == "about:srcdoc" { return true }
        return u.scheme == "http" && u.host == "127.0.0.1" && u.port == port
    }

    func localData(_ u: URL?, _ port: Int) -> Bool {
        guard let u = u, let scheme = u.scheme?.lowercased() else { return false }
        if scheme == "data" { return true }
        if scheme == "blob" {
            let inner = String(u.absoluteString.dropFirst("blob:".count))
            return allowed(URL(string: inner), port)
        }
        return false
    }

    func isWebLink(_ u: URL?) -> Bool {
        guard let u = u, let s = u.scheme?.lowercased(), s == "http" || s == "https" else { return false }
        return !isLoopbackHost(u.host)
    }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let wv = webView as? GTWebView else { return decisionHandler(.cancel) }
        let u = action.request.url
        if action.shouldPerformDownload {
            return decisionHandler(localData(u, wv.port) || allowed(u, wv.port) ? .download : .cancel)
        }
        if allowed(u, wv.port) { return decisionHandler(.allow) }
        if action.navigationType == .linkActivated, action.targetFrame?.isMainFrame ?? true, isWebLink(u), let u = u {
            confirmExternal(u, wv.window)
        }
        decisionHandler(.cancel)
    }

    func webView(_ webView: WKWebView, decidePolicyFor response: WKNavigationResponse,
                 decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
        guard let wv = webView as? GTWebView else { return decisionHandler(.cancel) }
        let disp = (response.response as? HTTPURLResponse)?.value(forHTTPHeaderField: "Content-Disposition") ?? ""
        if !response.canShowMIMEType || disp.lowercased().hasPrefix("attachment") {
            let u = response.response.url
            return decisionHandler(allowed(u, wv.port) || localData(u, wv.port) ? .download : .cancel)
        }
        decisionHandler(.allow)
    }

    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                 for action: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        guard let opener = webView as? GTWebView else { return nil }
        let u = action.request.url
        if let s = u?.absoluteString, s != "about:blank", s != "about:srcdoc", allowed(u, opener.port) {
            return openWindow(nil, port: opener.port, config: configuration)
        }
        if action.navigationType == .linkActivated, isWebLink(u), let u = u { confirmExternal(u, opener.window) }
        return nil
    }

    /// "Open this link in your browser?" with the full URL; http(s) only; one sheet at a time.
    func confirmExternal(_ u: URL, _ w: NSWindow?) {
        guard !linkSheetUp, isWebLink(u) else { return }
        linkSheetUp = true
        let a = NSAlert()
        a.messageText = "Open this link in your browser?"
        a.informativeText = u.absoluteString
        a.addButton(withTitle: "Open")
        a.addButton(withTitle: "Copy link")
        a.addButton(withTitle: "Cancel")
        lastAlert = a
        let done: (NSApplication.ModalResponse) -> Void = { r in
            self.linkSheetUp = false
            self.lastAlert = nil
            if r == .alertFirstButtonReturn {
                NSWorkspace.shared.open(u)
            } else if r == .alertSecondButtonReturn {
                let pb = NSPasteboard.general
                pb.clearContents()
                pb.setString(u.absoluteString, forType: .string)
            }
        }
        if let w = w { a.beginSheetModal(for: w, completionHandler: done) } else { done(a.runModal()) }
    }

    func webViewDidClose(_ webView: WKWebView) { webView.window?.close() }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        let id = ObjectIdentifier(webView)
        let now = Date()
        if let t = ended[id], now.timeIntervalSince(t) < 10 {
            webView.loadHTMLString("<!doctype html><meta charset=utf-8><title>gt</title><p style=\"font:14px "
                + "-apple-system,sans-serif;margin:2em\">The gt page stopped twice. Close this window and open the "
                + "console again.</p>", baseURL: nil)
        } else {
            ended[id] = now
            webView.reload()
        }
    }

    func webView(_ webView: WKWebView, requestMediaCapturePermissionFor origin: WKSecurityOrigin,
                 initiatedByFrame frame: WKFrameInfo, type: WKMediaCaptureType,
                 decisionHandler: @escaping (WKPermissionDecision) -> Void) {
        decisionHandler(.deny)
    }

    // MARK: files

    func webView(_ webView: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping ([URL]?) -> Void) {
        openPanel(parameters, webView.window, completionHandler)
    }

    static func realOpenPanel(_ p: WKOpenPanelParameters, _ w: NSWindow?, _ done: @escaping ([URL]?) -> Void) {
        let o = NSOpenPanel()
        o.allowsMultipleSelection = p.allowsMultipleSelection
        o.canChooseDirectories = p.allowsDirectories
        o.canChooseFiles = true
        if let w = w {
            o.beginSheetModal(for: w) { r in done(r == .OK ? o.urls : nil) }
        } else {
            done(o.runModal() == .OK ? o.urls : nil)
        }
    }

    static func realSavePanel(_ name: String, _ w: NSWindow?, _ done: @escaping (URL?) -> Void) {
        let p = NSSavePanel()
        p.nameFieldStringValue = name
        p.directoryURL = FileManager.default.urls(for: .downloadsDirectory, in: .userDomainMask).first
        if let w = w {
            p.beginSheetModal(for: w) { r in done(r == .OK ? p.url : nil) }
        } else {
            done(p.runModal() == .OK ? p.url : nil)
        }
    }

    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) {
        download.delegate = self
    }

    func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) {
        download.delegate = self
    }

    /// Downloads always ask (a save sheet starting in ~/Downloads); the panel itself asks before replacing.
    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse, suggestedFilename: String,
                  completionHandler: @escaping (URL?) -> Void) {
        savePanel(suggestedFilename, download.webView?.window) { url in
            guard let url = url else { return completionHandler(nil) }
            try? FileManager.default.removeItem(at: url)
            completionHandler(url)
        }
    }

    func download(_ download: WKDownload, didFailWithError error: Error, resumeData: Data?) {
        note("a download failed")
    }
}

let app = NSApplication.shared
let host = Host()
app.delegate = host
app.run()
