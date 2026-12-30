// gt-console-host.js: the native gt console window in JavaScript for Automation (gt 0.23.0, design 27 D9).
//
// The fallback when this Mac cannot build the Swift host (no developer tools, or local binaries are refused): Apple's
// own /bin/sh and osascript run it from ~/.claude/golden-thread/bin/gt.app (Contents/Resources/host.js). It keeps the
// same contract as gt-console-host.swift:
//   * the URL (it carries the session token) comes ONLY from a mode-600 file in a fixed folder the host holds open
//     (~/.claude/golden-thread/ui/host/inbox), read with openat on that descriptor and unlinked before use; never from
//     argv, never from an Apple Event; nothing logs a URL or a token;
//   * each window may load only its own origin; a clicked web link asks first (full URL, one sheet at a time);
//   * a non-persistent data store; the same menus, context-menu filter, typing defaults, leave-page check and panels.
// argv: <bundle path> [--gt-launch]   (in this wrapper NSBundle.mainBundle is /usr/bin, so the bundle path is passed)
ObjC.import('Cocoa');
ObjC.import('WebKit');

ObjC.bindFunction('open', ['int', ['char *', 'int']]);
ObjC.bindFunction('openat', ['int', ['int', 'char *', 'int']]);
// FSTAT-BINDING-BEGIN
// host.js reads mode and uid at the 64-bit-inode struct stat offsets. On x86_64 the plain `fstat` is the old 32-bit
// inode one (other offsets) and `fstat$INODE64` is the right one; on arm64 only `fstat` exists and is 64-bit. Bind
// the INODE64 name first; bindFunction throws "function not found" where it does not exist.
var FSTAT = 'fstat';
try { ObjC.bindFunction('fstat$INODE64', ['int', ['int', 'void *']]); FSTAT = 'fstat$INODE64'; }
catch (e) { ObjC.bindFunction('fstat', ['int', ['int', 'void *']]); }
// FSTAT-BINDING-END
ObjC.bindFunction('close', ['int', ['int']]);
ObjC.bindFunction('unlinkat', ['int', ['int', 'char *', 'int']]);
ObjC.bindFunction('getuid', ['int', []]);
ObjC.bindFunction('malloc', ['void *', ['int']]);
ObjC.bindFunction('free', ['void', ['void *']]);

var O_NONBLOCK = 0x4, O_NOFOLLOW = 0x100, O_DIRECTORY = 0x100000, O_CLOEXEC = 0x1000000;
var G = {keep: []};                   // every ObjC object and block we hand out stays reachable (JXA's GC)
var H = {windows: [], views: [], latest: null, lastAlert: null, linkSheetUp: false, quitConfirmed: false,
         menuObserver: null, started: Date.now()};

function note(s) { console.log('gt window: ' + s); }      // osascript's console.log goes to stderr; paths only

function keep(o) { G.keep.push(o); return o; }
function nil(o) { return o === undefined || o === null || (o.isNil && o.isNil()); }
function str(o) { return nil(o) ? null : o.js; }

// --- blocks handed to us: invoked through NSInvocation (JXA cannot call them directly) ---
function intBytes(n) {                // 8 little-endian bytes holding n, for an NSInvocation argument
  var b = [], v = n;
  for (var i = 0; i < 8; i++) { b.push(v & 0xff); v = Math.floor(v / 256); }
  return keep($.NSData.alloc.initWithBase64EncodedStringOptions($(b64(b)), 0));
}
function ptrBytesOf(obj) {
  keep(obj);
  var v = $.NSValue.valueWithNonretainedObject(obj);
  var buf = keep($.NSMutableData.dataWithLength(8));
  v.getValue(buf.mutableBytes);
  return buf;
}
function callBlock(block, types, argData) {
  var inv = $.NSInvocation.invocationWithMethodSignature($.NSMethodSignature.signatureWithObjCTypes(types));
  inv.setArgumentAtIndex(argData.bytes, 1);
  inv.invokeWithTarget(block);
}
function decide(handler, n) { callBlock(handler, 'v@?q', intBytes(n)); }
function complete(handler, obj) { callBlock(handler, 'v@?@', nil(obj) ? intBytes(0) : ptrBytesOf(obj)); }

var B64 = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
function b64(bytes) {
  var s = '';
  for (var i = 0; i < bytes.length; i += 3) {
    var a = bytes[i], b = bytes[i + 1], c = bytes[i + 2];
    s += B64[a >> 2] + B64[((a & 3) << 4) | ((b || 0) >> 4)] +
      (b === undefined ? '=' : B64[((b & 15) << 2) | ((c || 0) >> 6)]) + (c === undefined ? '=' : B64[c & 63]);
  }
  return s;
}
function unb64(s) {
  var out = [], buf = 0, bits = 0;
  for (var i = 0; i < s.length; i++) {
    var v = B64.indexOf(s[i]);
    if (v < 0) continue;
    buf = (buf << 6) | v; bits += 6;
    if (bits >= 8) { bits -= 8; out.push((buf >> bits) & 0xff); }
  }
  return out;
}
function le(b, off, n) { var v = 0; for (var i = n - 1; i >= 0; i--) v = v * 256 + b[off + i]; return v; }

// --- typing: commands are sent as typed (memory only: registration and argument domains) ---
var TYPING_OFF = ['NSAutomaticQuoteSubstitutionEnabled', 'NSAutomaticDashSubstitutionEnabled',
  'NSAutomaticTextReplacementEnabled', 'NSAutomaticSpellingCorrectionEnabled', 'WebAutomaticQuoteSubstitutionEnabled',
  'WebAutomaticDashSubstitutionEnabled', 'WebAutomaticTextReplacementEnabled', 'WebAutomaticSpellingCorrectionEnabled'];
function typingDefaults() {
  var d = $.NSMutableDictionary.dictionary;
  TYPING_OFF.forEach(function (k) { d.setObjectForKey($.NSNumber.numberWithBool(false), $(k)); });
  var ud = $.NSUserDefaults.standardUserDefaults;
  ud.registerDefaults(d);
  var arg = $.NSMutableDictionary.dictionaryWithDictionary(ud.volatileDomainForName($.NSArgumentDomain));
  arg.addEntriesFromDictionary(d);
  ud.setVolatileDomainForName(arg, $.NSArgumentDomain);
}

// --- the URL handoff ---
function parseLoopback(raw) {
  var t = raw.replace(/\n$/, '');
  var m = /^http:\/\/127\.0\.0\.1:(\d{1,5})\/[^\s]*$/.exec(t);
  if (!m || t.length > 4000) return null;
  var port = parseInt(m[1], 10);
  if (port < 1024 || port > 65535) return null;
  var u = $.NSURL.URLWithString($(t));
  if (nil(u) || str(u.scheme) !== 'http' || str(u.host) !== '127.0.0.1' || nil(u.port) || u.port.intValue !== port ||
      !nil(u.user) || !nil(u.password)) return null;
  return {url: keep(u), port: port};
}

var INBOX = { fd: -1 };
function openInbox(path) {
  var d = $.open(path, O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
  if (d < 0) return false;
  var st = fstatOf(d);
  if (!st || st.uid !== $.getuid() || (st.mode & 63) !== 0) { $.close(d); return false; }
  INBOX.fd = d; INBOX.path = path;
  return true;
}
function fstatOf(fd) {
  var buf = $.malloc(144);
  try {
    if ($[FSTAT](fd, buf) !== 0) return null;
    var b = unb64($.NSData.dataWithBytesLength(buf, 144).base64EncodedStringWithOptions(0).js);
    return {mode: le(b, 4, 2), uid: le(b, 16, 4), mtime: le(b, 48, 8), size: le(b, 96, 8)};
  } finally { $.free(buf); }
}
function takeInbox() {
  var out = [];
  if (INBOX.fd < 0) return out;
  var names = $.NSFileManager.defaultManager.contentsOfDirectoryAtPathError($(INBOX.path), null);
  if (nil(names)) return out;
  var list = [];
  for (var i = 0; i < names.count; i++) list.push(names.objectAtIndex(i).js);
  list.sort().forEach(function (name) {
    if (!/^[0-9a-f]{32}\.url$/.test(name)) return;
    var f = $.openat(INBOX.fd, name, O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
    if (f < 0) return;
    var st = fstatOf(f), now = Math.floor(Date.now() / 1000);
    if (!st || (st.mode & 0xF000) !== 0x8000 || st.uid !== $.getuid() || (st.mode & 63) !== 0 || st.size <= 0 ||
        st.size > 4096 || Math.abs(now - st.mtime) > 10) { $.close(f); return; }
    var fh = $.NSFileHandle.alloc.initWithFileDescriptorCloseOnDealloc(f, false);
    var data = fh.readDataOfLength(4097);
    $.close(f);
    if (data.length <= 0 || data.length > 4096) return;
    $.unlinkat(INBOX.fd, name, 0);                                      // unlink before use
    var s = $.NSString.alloc.initWithDataEncoding(data, $.NSUTF8StringEncoding);
    var u = nil(s) ? null : parseLoopback(s.js);
    if (u) out.push(u); else note('refused a malformed URL file in the inbox');
  });
  return out;
}
function drain() {
  takeInbox().forEach(function (u) { H.latest = u; H.openWindow(u.url, u.port); });
}

// --- policy ---
function hostOf(u) { return nil(u) ? null : str(u.host); }
function portOf(u) { return nil(u) || nil(u.port) ? -1 : u.port.intValue; }
function allowed(u, port) {
  if (nil(u)) return false;
  var s = str(u.absoluteString);
  if (s === 'about:blank' || s === 'about:srcdoc') return true;
  return str(u.scheme) === 'http' && hostOf(u) === '127.0.0.1' && portOf(u) === port;
}
function localData(u, port) {
  if (nil(u) || nil(u.scheme)) return false;
  var sc = u.scheme.js.toLowerCase();
  if (sc === 'data') return true;
  if (sc === 'blob') return allowed($.NSURL.URLWithString($(u.absoluteString.js.slice(5))), port);
  return false;
}
function isLoopbackHost(h) {
  if (!h) return false;
  h = h.toLowerCase();
  return h === 'localhost' || /\.localhost$/.test(h) || /^127\./.test(h) || h === '::1' || h === '[::1]' ||
    h === '0.0.0.0' || h === '0';
}
function isWebLink(u) {
  if (nil(u) || nil(u.scheme)) return false;
  var sc = u.scheme.js.toLowerCase();
  return (sc === 'http' || sc === 'https') && !isLoopbackHost(hostOf(u));
}
function viewRec(wv) {
  for (var i = 0; i < H.views.length; i++) if (H.views[i].wv.isEqual(wv)) return H.views[i];
  return null;
}
function portFor(wv) { var r = viewRec(wv); return r ? r.port : -1; }

H.removedItems = ['WKMenuItemIdentifierReload', 'WKMenuItemIdentifierGoBack', 'WKMenuItemIdentifierGoForward',
  'WKMenuItemIdentifierOpenLinkInNewWindow', 'WKMenuItemIdentifierOpenImageInNewWindow',
  'WKMenuItemIdentifierOpenFrameInNewWindow', 'WKMenuItemIdentifierOpenMediaInNewWindow',
  'WKMenuItemIdentifierDownloadLinkedFile', 'WKMenuItemIdentifierDownloadImage', 'WKMenuItemIdentifierDownloadMedia'];
H.filter = function (menu) {
  for (var i = menu.numberOfItems - 1; i >= 0; i--) {
    var it = menu.itemAtIndex(i), id = nil(it.identifier) ? '' : it.identifier.js;
    if (H.removedItems.indexOf(id) >= 0) menu.removeItemAtIndex(i);
  }
  var lastSep = true;
  for (var j = 0; j < menu.numberOfItems; j++) {
    var x = menu.itemAtIndex(j);
    if (x.separatorItem && lastSep) { menu.removeItemAtIndex(j); j--; } else lastSep = x.separatorItem;
  }
  if (menu.numberOfItems > 0 && menu.itemAtIndex(menu.numberOfItems - 1).separatorItem) {
    menu.removeItemAtIndex(menu.numberOfItems - 1);
  }
};

function after(sec, fn) {               // a timer that also fires in modal loops (sheets, a pending quit)
  var t = $.NSTimer.timerWithTimeIntervalRepeatsBlock(sec, false, function () { fn(); });
  $.NSRunLoop.currentRunLoop.addTimerForMode(t, $.NSRunLoopCommonModes);
  keep(t);
  return t;
}

function alert(message, info, buttons, w, done) {
  var a = $.NSAlert.alloc.init;
  a.messageText = $(message);
  if (info) a.informativeText = $(info);
  buttons.forEach(function (b) { a.addButtonWithTitle($(b)); });
  keep(a);
  H.lastAlert = a;
  var fin = function (r) { H.lastAlert = null; done(Number(r) - 1000); };
  if (!nil(w)) a.beginSheetModalForWindowCompletionHandler(w, keep(fin));
  else fin(a.runModal);
}

function confirmExternal(u, w) {
  if (H.linkSheetUp || !isWebLink(u)) return;
  H.linkSheetUp = true;
  var s = u.absoluteString.js;
  alert('Open this link in your browser?', s, ['Open', 'Copy link', 'Cancel'], w, function (i) {
    H.linkSheetUp = false;
    if (i === 0) $.NSWorkspace.sharedWorkspace.openURL(u);
    else if (i === 1) {
      var pb = $.NSPasteboard.generalPasteboard;
      pb.clearContents;
      pb.setStringForType($(s), $.NSPasteboardTypeString);
    }
  });
}

function isArmed(wv, done) {
  var answered = false;
  var finish = function (v) { if (!answered) { answered = true; done(v); } };
  wv.evaluateJavaScriptCompletionHandler($('document.body && document.body.getAttribute("data-unload")'),
    keep(function (r, e) { finish(!nil(r) && r.js === 'armed'); }));
  after(1.0, function () { finish(false); });
}
H.confirmLeave = function (w, proceed) {
  var wv = w.contentView;
  if (nil(wv) || !viewRec(wv)) return proceed(true);
  if (!nil(w.attachedSheet)) return proceed(false);
  isArmed(wv, function (armed) {
    if (!armed) return proceed(true);
    alert('A console is still live (a session, a running turn or an unsent draft). Close anyway?', null,
      ['Close', 'Cancel'], w, function (i) { proceed(i === 0); });
  });
};

function run(argv) {
  var bundle = argv[0] || '';
  var gtLaunch = argv.indexOf('--gt-launch') >= 0;
  // the menu bar and Dock name is gt, before NSApp exists (in this wrapper the main bundle is osascript's)
  $.NSProcessInfo.processInfo.processName = 'gt';
  var info = $.NSBundle.mainBundle.infoDictionary;
  try { info.setObjectForKey($('gt'), $('CFBundleName')); } catch (e) { note('could not set the app name'); }
  typingDefaults();
  var home = $.NSHomeDirectory().js;
  var inboxPath = home + '/.claude/golden-thread/ui/host/inbox';

  var app = $.NSApplication.sharedApplication;
  app.setActivationPolicy($.NSApplicationActivationPolicyRegular);
  var icon = $.NSImage.alloc.initWithContentsOfFile($(bundle + '/Contents/Resources/gt.icns'));
  if (!nil(icon)) { app.applicationIconImage = icon; keep(icon); }
  $.NSWindow.setAllowsAutomaticWindowTabbing(false);
  G.store = keep($.WKWebsiteDataStore.nonPersistentDataStore);

  ObjC.registerSubclass({ name: 'GTWebView', superclass: 'WKWebView', methods: {
    'willOpenMenu:withEvent:': { types: ['void', ['id', 'id']], implementation: function (menu, event) {
      // no super call: WKWebView does not override NSView's (empty) willOpenMenu:withEvent:, and JXA's
      // ObjC.super re-enters this override on a WKWebView subclass (endless recursion, found by the contract test)
      H.filter(menu);
      if (H.menuObserver) H.menuObserver(menu);
    }}
  }});

  ObjC.registerSubclass({ name: 'GTAppDelegate', superclass: 'NSObject', methods: {
    'applicationShouldTerminateAfterLastWindowClosed:': { types: ['bool', ['id']], implementation: function () { return true; } },
    'applicationDidBecomeActive:': { types: ['void', ['id']], implementation: function () { drain(); } },
    'applicationShouldTerminate:': { types: ['unsigned long', ['id']], implementation: function () {
      if (H.quitConfirmed || H.windows.length === 0) return 1;
      var pending = H.windows.slice();
      var next = function () {
        if (!pending.length) { H.quitConfirmed = true; app.replyToApplicationShouldTerminate(true); return; }
        var w = pending.shift();
        H.confirmLeave(w, function (ok) { if (ok) next(); else app.replyToApplicationShouldTerminate(false); });
      };
      after(0.0, next);
      return 2;
    }}
  }});

  ObjC.registerSubclass({ name: 'GTWindowDelegate', superclass: 'NSObject', methods: {
    'windowShouldClose:': { types: ['bool', ['id']], implementation: function (w) {
      H.confirmLeave(w, function (ok) { if (ok) w.close; });
      return false;
    }},
    'windowWillClose:': { types: ['void', ['id']], implementation: function (n) {
      var w = n.object;
      H.windows = H.windows.filter(function (x) { return !x.isEqual(w); });
      H.views = H.views.filter(function (r) { return !r.win.isEqual(w); });
    }}
  }});

  ObjC.registerSubclass({ name: 'GTTarget', superclass: 'NSObject', methods: {
    'newWindow:': { types: ['void', ['id']], implementation: function () {
      if (H.latest) H.openWindow(H.latest.url, H.latest.port);
    }},
    'reloadPage:': { types: ['void', ['id']], implementation: function () { H.reloadPage(); } },
    'actualSize:': { types: ['void', ['id']], implementation: function () { var v = H.keyWebView(); if (v) v.pageZoom = 1.0; } },
    'zoomIn:': { types: ['void', ['id']], implementation: function () { var v = H.keyWebView(); if (v) v.pageZoom = Math.min(3.0, v.pageZoom * 1.1); } },
    'zoomOut:': { types: ['void', ['id']], implementation: function () { var v = H.keyWebView(); if (v) v.pageZoom = Math.max(0.5, v.pageZoom / 1.1); } }
  }});

  ObjC.registerSubclass({ name: 'GTWebDelegate', superclass: 'NSObject', methods: {
    'webView:decidePolicyForNavigationAction:decisionHandler:': { types: ['void', ['id', 'id', 'id']],
      implementation: function (wv, action, handler) {
        var port = portFor(wv), u = action.request.URL;
        if (action.shouldPerformDownload) return decide(handler, localData(u, port) || allowed(u, port) ? 2 : 0);
        if (allowed(u, port)) return decide(handler, 1);
        var main = nil(action.targetFrame) || action.targetFrame.mainFrame;
        if (Number(action.navigationType) === 0 && main && isWebLink(u)) confirmExternal(u, wv.window);
        decide(handler, 0);
      }},
    'webView:decidePolicyForNavigationResponse:decisionHandler:': { types: ['void', ['id', 'id', 'id']],
      implementation: function (wv, resp, handler) {
        var r = resp.response, cd = '';
        if (r.isKindOfClass($.NSHTTPURLResponse)) {
          var v = r.valueForHTTPHeaderField($('Content-Disposition'));
          if (!nil(v)) cd = v.js.toLowerCase();
        }
        if (!resp.canShowMIMEType || cd.indexOf('attachment') === 0) {
          var port = portFor(wv);
          return decide(handler, allowed(r.URL, port) || localData(r.URL, port) ? 2 : 0);
        }
        decide(handler, 1);
      }},
    'webView:navigationAction:didBecomeDownload:': { types: ['void', ['id', 'id', 'id']],
      implementation: function (wv, a, dl) { dl.delegate = G.web; } },
    'webView:navigationResponse:didBecomeDownload:': { types: ['void', ['id', 'id', 'id']],
      implementation: function (wv, a, dl) { dl.delegate = G.web; } },
    'webView:createWebViewWithConfiguration:forNavigationAction:windowFeatures:': { types: ['id', ['id', 'id', 'id', 'id']],
      implementation: function (wv, cfg, action) {
        var u = action.request.URL, port = portFor(wv), s = nil(u) ? '' : u.absoluteString.js;
        if (s && s !== 'about:blank' && s !== 'about:srcdoc' && allowed(u, port)) return H.openWindow(null, port, cfg);
        if (Number(action.navigationType) === 0 && isWebLink(u)) confirmExternal(u, wv.window);
        return $();
      }},
    'webViewDidClose:': { types: ['void', ['id']], implementation: function (wv) { if (!nil(wv.window)) wv.window.close; } },
    'webViewWebContentProcessDidTerminate:': { types: ['void', ['id']], implementation: function (wv) {
      var rec = viewRec(wv), now = Date.now();
      if (rec && rec.ended && now - rec.ended < 10000) {
        wv.loadHTMLStringBaseURL($('<!doctype html><meta charset=utf-8><title>gt</title><p style="font:14px ' +
          '-apple-system,sans-serif;margin:2em">The gt page stopped twice. Close this window and open the console ' +
          'again.</p>'), $());
      } else { if (rec) rec.ended = now; wv.reload(null); }
    }},
    'webView:requestMediaCapturePermissionForOrigin:initiatedByFrame:type:decisionHandler:': {
      types: ['void', ['id', 'id', 'id', 'long', 'id']],
      implementation: function (wv, origin, frame, type, handler) { decide(handler, 2); } },
    'webView:runOpenPanelWithParameters:initiatedByFrame:completionHandler:': { types: ['void', ['id', 'id', 'id', 'id']],
      implementation: function (wv, params, frame, handler) {
        H.openPanel(params, wv.window, function (urls) { complete(handler, urls); });
      }},
    'download:decideDestinationUsingResponse:suggestedFilename:completionHandler:': { types: ['void', ['id', 'id', 'id', 'id']],
      implementation: function (dl, resp, name, handler) {
        H.savePanel(name.js, nil(dl.webView) ? null : dl.webView.window, function (url) {
          if (!nil(url)) $.NSFileManager.defaultManager.removeItemAtURLError(url, null);
          complete(handler, url);
        });
      }},
    'download:didFailWithError:resumeData:': { types: ['void', ['id', 'id', 'id']],
      implementation: function () { note('a download failed'); } }
  }});

  G.appd = keep($.GTAppDelegate.alloc.init);
  G.wind = keep($.GTWindowDelegate.alloc.init);
  G.target = keep($.GTTarget.alloc.init);
  G.web = keep($.GTWebDelegate.alloc.init);
  app.delegate = G.appd;

  H.openPanel = function (params, w, done) {
    var o = $.NSOpenPanel.openPanel;
    o.allowsMultipleSelection = params.allowsMultipleSelection;
    o.canChooseDirectories = params.allowsDirectories;
    o.canChooseFiles = true;
    keep(o);
    var fin = function (r) { done(Number(r) === 1 ? o.URLs : null); };
    if (!nil(w)) o.beginSheetModalForWindowCompletionHandler(w, keep(fin)); else fin(o.runModal);
  };
  H.savePanel = function (name, w, done) {
    var p = $.NSSavePanel.savePanel;
    p.nameFieldStringValue = $(name);
    p.directoryURL = $.NSFileManager.defaultManager.URLsForDirectoryInDomains($.NSDownloadsDirectory,
      $.NSUserDomainMask).firstObject;
    keep(p);
    var fin = function (r) { done(Number(r) === 1 ? p.URL : null); };
    if (!nil(w)) p.beginSheetModalForWindowCompletionHandler(w, keep(fin)); else fin(p.runModal);
  };

  H.openWindow = function (url, port, cfg) {
    var c = cfg;
    if (nil(c)) {
      c = $.WKWebViewConfiguration.alloc.init;
      c.websiteDataStore = G.store;
      c.preferences.javaScriptCanOpenWindowsAutomatically = false;
    }
    var frame = $.NSMakeRect(0, 0, 1320, 900);
    var wv = $.GTWebView.alloc.initWithFrameConfiguration(frame, c);
    wv.navigationDelegate = G.web;
    wv.UIDelegate = G.web;
    wv.allowsBackForwardNavigationGestures = false;
    var w = $.NSWindow.alloc.initWithContentRectStyleMaskBackingDefer(frame, 15, $.NSBackingStoreBuffered, false);
    w.releasedWhenClosed = false;
    w.restorable = false;
    w.minSize = $.NSMakeSize(640, 480);
    w.collectionBehavior = w.collectionBehavior | 128;
    w.contentView = wv;
    w.title = $('gt');
    w.delegate = G.wind;
    var last = H.windows.length ? H.windows[H.windows.length - 1] : null;
    if (last) {
      var f = last.frame;
      w.setFrameTopLeftPoint(w.cascadeTopLeftFromPoint($.NSMakePoint(f.origin.x, f.origin.y + f.size.height)));
    } else w.center;
    keep(wv); keep(w); keep(c);
    H.windows.push(w);
    H.views.push({wv: wv, win: w, port: port, ended: 0});
    w.makeKeyAndOrderFront(null);
    app.activateIgnoringOtherApps(true);
    if (!app.active) $.NSRunningApplication.currentApplication.activateWithOptions(2);
    if (!nil(url)) wv.loadRequest($.NSURLRequest.requestWithURL(url));
    return wv;
  };
  H.keyWebView = function () {
    var w = app.keyWindow;
    if (nil(w)) w = app.mainWindow;
    var r = nil(w) ? null : viewRec(w.contentView);
    if (!r && H.views.length) r = H.views[H.views.length - 1];
    return r ? r.wv : null;
  };
  H.reloadPage = function () {
    var wv = H.keyWebView();
    if (!wv) return;
    H.confirmLeave(wv.window, function (ok) { if (ok) wv.reload(null); });   // reload: (JXA maps reload to it)
  };

  // menus: Cmd+N belongs to the page (a new Console tab); a new window is Shift+Cmd+N
  var main = $.NSMenu.alloc.initWithTitle($('gt'));
  function top(title, items) {
    var it = $.NSMenuItem.alloc.init, m = $.NSMenu.alloc.initWithTitle($(title));
    items.forEach(function (x) {
      if (x === '-') { m.addItem($.NSMenuItem.separatorItem); return; }
      var mi = m.addItemWithTitleActionKeyEquivalent($(x[0]), x[1], $(x[2]));
      if (x[3]) mi.target = x[3];
      if (x[4]) mi.keyEquivalentModifierMask = x[4];
    });
    it.submenu = m; main.addItem(it); keep(m); keep(it);
    return m;
  }
  top('gt', [['Hide gt', 'hide:', 'h'], ['Hide Others', 'hideOtherApplications:', 'h', null, (1 << 20) | (1 << 19)],
    ['Show All', 'unhideAllApplications:', ''], '-', ['Quit gt', 'terminate:', 'q']]);
  top('File', [['New Window', 'newWindow:', 'N', G.target], ['Close Window', 'performClose:', 'w']]);
  top('Edit', [['Undo', 'undo:', 'z'], ['Redo', 'redo:', 'Z'], '-', ['Cut', 'cut:', 'x'], ['Copy', 'copy:', 'c'],
    ['Paste', 'paste:', 'v'], ['Select All', 'selectAll:', 'a']]);
  top('View', [['Reload', 'reloadPage:', 'r', G.target], '-', ['Actual Size', 'actualSize:', '0', G.target],
    ['Zoom In', 'zoomIn:', '=', G.target], ['Zoom Out', 'zoomOut:', '-', G.target]]);
  var winMenu = top('Window', [['Minimize', 'performMiniaturize:', 'm'], ['Zoom', 'performZoom:', ''], '-',
    ['Bring All to Front', 'arrangeInFront:', '']]);
  app.mainMenu = main; keep(main);
  app.windowsMenu = winMenu;

  // titles follow the page
  keep($.NSTimer.scheduledTimerWithTimeIntervalRepeatsBlock(0.25, true, function () {
    H.views.forEach(function (r) {
      var t = r.wv.title;
      if (!nil(t) && t.length > 0 && !r.win.title.isEqualToString(t)) r.win.title = t;
    });
  }));

  // the inbox: opened once, then watched (every 250 ms)
  var tryOpen = function () {
    if (INBOX.fd >= 0) return;
    if (openInbox(inboxPath)) drain();
  };
  tryOpen();
  keep($.NSTimer.scheduledTimerWithTimeIntervalRepeatsBlock(0.25, true, function () {
    if (INBOX.fd < 0) { if (Date.now() - H.started < 30000) tryOpen(); return; }
    drain();
  }));

  if (gtLaunch) {
    after(30, function () { if (!H.windows.length && !H.latest) app.terminate(null); });
  } else {
    // started from the Dock, Finder or Spotlight: launch.sh runs `gt_ui.py open`, which checks this process
    // before it hands over a URL. stdout (the URL) is discarded; stderr is kept for an error.
    var task = $.NSTask.alloc.init;
    task.launchPath = $('/bin/sh');
    task.arguments = $([bundle + '/Contents/Resources/launch.sh']);
    task.standardInput = $.NSFileHandle.fileHandleWithNullDevice;
    task.standardOutput = $.NSFileHandle.fileHandleWithNullDevice;
    var pipe = $.NSPipe.pipe;
    task.standardError = pipe;
    keep(task); keep(pipe);
    var errText = '';
    try { task.launch; } catch (e) { note('could not run launch.sh'); }
    var poll = $.NSTimer.scheduledTimerWithTimeIntervalRepeatsBlock(0.25, true, function () {
      if (task.running) return;
      poll.invalidate;
      var d = pipe.fileHandleForReading.readDataToEndOfFile;
      var s = $.NSString.alloc.initWithDataEncoding(d, $.NSUTF8StringEncoding);
      errText = nil(s) ? '' : s.js;
      if (task.terminationStatus !== 0) {
        var lines = errText.split('\n').filter(function (x) { return x.trim(); });
        var a = $.NSAlert.alloc.init;
        a.messageText = $('gt could not open the console');
        a.informativeText = $(lines.length ? lines[lines.length - 1] : 'gt_ui.py open failed.');
        a.runModal;
        app.terminate(null);
        return;
      }
      var wait = Math.max(0, 20 - (Date.now() - H.started) / 1000);
      after(wait, function () { if (!H.windows.length) app.terminate(null); });
    });
    keep(poll);
  }

  if (typeof gtHostAttach === 'function') gtHostAttach(H, app);
  app.run;
}
