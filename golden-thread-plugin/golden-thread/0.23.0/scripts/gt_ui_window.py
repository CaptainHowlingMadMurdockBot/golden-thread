#!/usr/bin/env python3
"""gt_ui_window.py: open the gt console in its own clean browser window (0.23.0).

Why: the console page carries a session token in its URL and acts for the owner. In the everyday browser any
extension with access to localhost, or to tab URLs, could read that URL (the token) or watch the page. This module
opens the console in a Chromium-family browser started with a profile of its own and extensions switched off:

  W1  its own profile directory (<ui dir>/console-profile): no extensions, bookmarks, history or saved logins
  W2  --disable-extensions on every launch; never --remote-debugging-*; no flag that loads anything from outside
  W3  --app mode: no tab strip, no address bar, no bookmarks bar; its own window
  W4  the token never appears on the command line: the browser is pointed at a small file in the owner's gt
      folder (mode 600) that forwards to the console URL, so `ps` shows a file path only
  W5  only browsers on a fixed list are used (Chrome, Edge, Brave, Chromium); anything else falls back to the
      default browser (the old behaviour) and says so
  W6  the launcher icon (make_launcher) is optional: a Mac app, a Linux menu entry or a Windows Start menu
      shortcut that runs `gt_ui.py open`. Its icon is the owner's design (templates/ui/icon/gt-<size>.png); the
      code-drawn gold knot is the fallback when those files are missing

Settings (read from ~/.claude/vault-config.json): ui_window = app (default) | chrome | browser, ui_window_browser =
auto (default) | chrome | edge | brave | chromium. Company-forced extensions are outside what this can stop.

0.23.0 (D9): on macOS, `app` first tries the native gt window (gt_ui_host.py: a Swift host built here, then a JXA
host), then this Chrome window, then the default browser; `chrome` keeps this Chrome window and skips the native one.
"""
import http.client
import json
import os
import re
import secrets
import shutil
import struct
import subprocess
import sys
import time
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent

ORDER = ("chrome", "edge", "brave", "chromium")
# where each browser lives. A path starting with / or a drive letter is checked as a file (environment variables
# expanded from `env`); a bare name is looked up on PATH.
CANDIDATES = {
    "darwin": {
        "chrome": ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                   "~/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"],
        "edge": ["/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"],
        "brave": ["/Applications/Brave Browser.app/Contents/MacOS/Brave Browser"],
        "chromium": ["/Applications/Chromium.app/Contents/MacOS/Chromium"],
    },
    "win32": {
        "chrome": ["%ProgramFiles%\\Google\\Chrome\\Application\\chrome.exe",
                   "%ProgramFiles(x86)%\\Google\\Chrome\\Application\\chrome.exe",
                   "%LocalAppData%\\Google\\Chrome\\Application\\chrome.exe"],
        "edge": ["%ProgramFiles(x86)%\\Microsoft\\Edge\\Application\\msedge.exe",
                 "%ProgramFiles%\\Microsoft\\Edge\\Application\\msedge.exe"],
        "brave": ["%ProgramFiles%\\BraveSoftware\\Brave-Browser\\Application\\brave.exe",
                  "%LocalAppData%\\BraveSoftware\\Brave-Browser\\Application\\brave.exe"],
        "chromium": ["%LocalAppData%\\Chromium\\Application\\chrome.exe"],
    },
    "linux": {
        "chrome": ["google-chrome", "google-chrome-stable"],
        "edge": ["microsoft-edge", "microsoft-edge-stable"],
        "brave": ["brave-browser", "brave"],
        "chromium": ["chromium", "chromium-browser"],
    },
}
BROWSER_VALUES = ("auto",) + ORDER
WINDOW_VALUES = ("app", "chrome", "browser")
LAUNCHER_NAME = "Golden Thread Console"


def _platform_key(platform):
    return "darwin" if platform == "darwin" else "win32" if platform.startswith("win") else "linux"


def ui_dir(home=None):
    return Path(home or os.path.expanduser("~")) / ".claude" / "golden-thread" / "ui"


def profile_dir(home=None):
    return ui_dir(home) / "console-profile"


def fallback_file(home=None):
    """Where the last native-window failure is noted: next to the console profile folder."""
    return profile_dir(home).parent / "window-fallback.json"


FALLBACK_MAX_BYTES = 4096
_FALLBACK_GENERIC = "the gt window failed"


def _clean_fallback_reason(why, url):
    """The reason as stored: control characters removed, at most 200 characters, never any part of the URL."""
    text = why if isinstance(why, str) else ""
    text = "".join(c for c in text if ord(c) >= 32 and ord(c) != 127).strip()
    if not text:
        return _FALLBACK_GENERIC
    bad = ["#t="]
    if isinstance(url, str) and url:
        bad.append(url)
        m = re.search(r"#t=([^&#]+)", url)
        if m:
            bad.append(m.group(1))
        m = re.match(r"https?://[^/?#]+(/[^#]*)?", url)
        if m:
            bad.append(m.group(0))
    if any(b and b in text for b in bad):
        return _FALLBACK_GENERIC
    return text[:200]


def _record_fallback(home, why, url):
    """Write {"at", "why"} to fallback_file atomically, mode 600. Never raises."""
    tmp = None
    try:
        f = fallback_file(home)
        f.parent.mkdir(parents=True, exist_ok=True)
        data = json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                           "why": _clean_fallback_reason(why, url)})
        tmp = f.parent / ("window-fallback.json.%d.tmp" % os.getpid())
        try:
            tmp.unlink()
        except OSError:
            pass
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(data)
        os.replace(str(tmp), str(f))
        tmp = None
    except Exception:                             # noqa: BLE001  never stops the console
        pass
    finally:
        if tmp is not None:
            try:
                tmp.unlink()
            except OSError:
                pass


def _clear_fallback(home):
    try:
        fallback_file(home).unlink()
    except Exception:                             # noqa: BLE001  missing or not removable: fine
        pass


def last_fallback(home=None):
    """{"at", "why"} of the last native-window failure, or None (missing, unreadable, over 4 KB, wrong shape)."""
    try:
        f = fallback_file(home)
        if f.stat().st_size > FALLBACK_MAX_BYTES:
            return None
        obj = json.loads(f.read_text(encoding="utf-8"))
        if not isinstance(obj, dict):
            return None
        at, why = obj.get("at"), obj.get("why")
        if not isinstance(at, str) or not isinstance(why, str):
            return None
        return {"at": at, "why": why}
    except Exception:                             # noqa: BLE001
        return None


def read_settings(home=None):
    """(ui_window, ui_window_browser) from vault-config.json; anything unknown or unreadable is the default."""
    try:
        cfg = json.loads((Path(home or os.path.expanduser("~")) / ".claude" / "vault-config.json").read_text())
        if not isinstance(cfg, dict):
            cfg = {}
    except (OSError, ValueError):
        cfg = {}
    win = str(cfg.get("ui_window", "app")).strip().lower()
    br = str(cfg.get("ui_window_browser", "auto")).strip().lower()
    return (win if win in WINDOW_VALUES else "app", br if br in BROWSER_VALUES else "auto")


def _expand(path, env):
    out = path
    for k, v in env.items():
        out = re.sub(re.escape("%" + k + "%"), lambda m, v=v: v, out, flags=re.IGNORECASE)
    return os.path.expanduser(out)


def find_browser(pref="auto", platform=None, env=None, is_file=os.path.isfile, which=shutil.which):
    """(name, executable) of the first allowed browser installed, or None. `pref` is a name from ORDER or auto."""
    platform = platform or sys.platform
    env = os.environ if env is None else env
    table = CANDIDATES[_platform_key(platform)]
    for name in (ORDER if pref == "auto" else (pref,)):
        for cand in table.get(name, []):
            if cand.startswith(("/", "~", "%")) or (len(cand) > 2 and cand[1] == ":"):
                p = _expand(cand, env)
                if is_file(p):
                    return name, p
            else:
                p = which(cand)
                if p:
                    return name, p
    return None


def flags(profile, platform=None):
    """The fixed launch flags (W1 to W3). Nothing here loads code from outside the profile, and no debugging port."""
    out = ["--user-data-dir=" + str(profile), "--disable-extensions", "--no-first-run",
           "--no-default-browser-check", "--disable-background-networking", "--disable-sync",
           "--window-size=1320,900"]
    if (platform or sys.platform) == "darwin":
        # a throwaway profile has no keychain entry: without these macOS asks the owner to unlock the login keychain
        out += ["--use-mock-keychain", "--password-store=basic"]
    return out


BRIDGE_STALE_SECONDS = 300
NONCE_RE = re.compile(r"[0-9a-f]{32}\Z")
LAUNCH_URL_RE = re.compile(r"(https?://[^/?#]+)/p/([a-z][a-z0-9-]{0,31})((?:#.*)?)\Z")


def bridge_dir(home=None):
    """Where the launch pages go (review R1, 0.23.0): ui/private, 0700, read-denied by gt sandbox mode, since each
    page holds the session token until the window arrives. Never ui/ itself."""
    d = ui_dir(home) / "private"
    d.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(str(d), 0o700)
    except OSError:
        pass
    return d


def bridge_name(nonce):
    return "console-launch-%s.html" % nonce


def remove_bridge(home=None, nonce=None):
    """Delete ONE launch's forwarding page (it holds the session token), by its nonce; a missing or malformed nonce
    removes nothing. The console calls this when the window follows the launch URL. -> True when a file went."""
    if not isinstance(nonce, str) or not NONCE_RE.match(nonce):
        return False
    try:
        (bridge_dir(home) / bridge_name(nonce)).unlink()
        return True
    except OSError:
        return False


def sweep_stale_bridges(home=None, max_age=BRIDGE_STALE_SECONDS, now=None):
    """Remove forwarding pages (and half-written .tmp copies) older than `max_age` seconds that no window ever
    consumed. -> how many were removed."""
    import time
    now = time.time() if now is None else now
    n = 0
    try:
        names = os.listdir(str(bridge_dir(home)))
    except OSError:
        return 0
    for name in names:
        if name != "console-launch.html" and not (name.startswith("console-launch-") and name.endswith((".html", ".tmp"))):
            continue
        p = bridge_dir(home) / name
        try:
            if os.path.islink(str(p)) or now - p.stat().st_mtime <= max_age:
                continue
            p.unlink()
            n += 1
        except OSError:
            pass
    return n


def write_bridge(url, home=None):
    """The forwarding page (W4), mode 600 in ui/private (bridge_dir), named for this launch alone; returns its file:// URI.
    The URL goes in as JSON. A console launch URL (.../p/<page>#t=token) is sent through the console's one-shot
    /go/<nonce>/<page> route, which deletes exactly this file when the window arrives (remove_bridge); a stale one is
    swept here."""
    nonce = secrets.token_hex(16)
    m = LAUNCH_URL_RE.match(url or "")
    if m:
        url = "%s/go/%s/%s%s" % (m.group(1), nonce, m.group(2), m.group(3))
    d = bridge_dir(home)
    sweep_stale_bridges(home)
    p = d / bridge_name(nonce)
    body = ("<!doctype html><meta charset=utf-8><title>Golden Thread console</title>"
            "<script>location.replace(%s);</script>" % json.dumps(url).replace("<", "\\u003c"))
    tmp = d / (bridge_name(nonce) + ".%d.tmp" % os.getpid())        # a new file, never an existing one with looser rights
    try:
        tmp.unlink()
    except OSError:
        pass
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
        f.write(body)
    os.replace(str(tmp), str(p))
    return p.resolve().as_uri()


def command(exe, profile, target, platform=None):
    return [exe] + flags(profile, platform) + ["--app=" + target]


def _native_open(url, home=None, ui_window="app"):
    import gt_ui_host
    return gt_ui_host.open_native(url, home, ui_window=ui_window)


REUSE_URL_RE = re.compile(r"http://127\.0\.0\.1:([0-9]{1,5})/p/([a-z][a-z0-9-]{0,31})"
                          r"#t=([A-Za-z0-9_-]+)(?:&s=([A-Za-z0-9_-]{1,64}))?\Z")


def reuse_window(url, version=None, timeout=6.0, connect=None):
    """Ask the console server for a live window. -> "shown", "closing" or "none"; never raises."""
    conn = None
    try:
        if not isinstance(url, str):
            return "none"
        m = REUSE_URL_RE.match(url)
        if not m:
            return "none"
        port = int(m.group(1))
        if not 0 < port < 65536:
            return "none"
        page, token, sid = m.group(2), m.group(3), m.group(4)
        if version is None:
            version = HERE.parent.name
        body = json.dumps({"page": page, "sid": sid, "version": version}).encode("utf-8")
        origin = "http://127.0.0.1:%d" % port
        headers = {"Host": "127.0.0.1:%d" % port, "Origin": origin, "X-GT-UI-Token": token,
                   "Content-Type": "application/json"}
        conn = (connect or http.client.HTTPConnection)("127.0.0.1", port, timeout=timeout)
        conn.request("POST", "/api/window/show", body=body, headers=headers)
        resp = conn.getresponse()
        data = resp.read()
        if resp.status != 200:
            return "none"
        obj = json.loads(data.decode("utf-8"))
        result = obj.get("result") if isinstance(obj, dict) else None
        return result if result in ("shown", "closing", "none") else "none"
    except Exception:                             # noqa: BLE001  never raises
        return "none"
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:                     # noqa: BLE001
                pass


def raise_window(home=None, platform=None, run=subprocess.run):
    """Best effort: bring the console's Chrome window to the front on macOS. -> bool; never raises."""
    try:
        platform = platform or sys.platform
        if platform != "darwin":
            return False
        target = os.readlink(str(profile_dir(home) / "SingletonLock"))
        if "-" not in target:
            return False
        pid = target.rsplit("-", 1)[-1]
        if not re.fullmatch(r"[0-9]+", pid):
            return False
        script = ('ObjC.import("AppKit"); $.NSRunningApplication.runningApplicationWithProcessIdentifier(%s)'
                  '.activateWithOptions(2)' % pid)
        r = run(["/usr/bin/osascript", "-l", "JavaScript", "-e", script], capture_output=True, timeout=5)
        return r.returncode == 0
    except Exception:                             # noqa: BLE001
        return False


def open_window(url, home=None, platform=None, env=None, popen=subprocess.Popen, is_file=os.path.isfile,
                which=shutil.which, native=None, reuse=None, raiser=None, run=subprocess.run):
    """Open `url` in the clean window. Returns (True, note) when a window was started, (False, reason) when the
    caller should fall back to the default browser. On macOS with ui_window = app the native gt window is tried
    first (`native`, default gt_ui_host.open_native); its failure falls through silently to the Chrome window."""
    platform = platform or sys.platform
    env = os.environ if env is None else env
    win, pref = read_settings(home)
    if win == "browser":
        return False, "ui_window is browser: using the default browser"
    lead = ""
    if win == "app" and platform == "darwin":
        try:
            ok, why = (native or _native_open)(url, home, ui_window=win)
        except Exception as e:                    # noqa: BLE001  the console always opens somewhere
            ok, why = False, "gt window unavailable (%s)" % type(e).__name__
        if ok:
            _clear_fallback(home)
            return True, why
        _record_fallback(home, why, url)
        lead = (why + "; ") if why else ""
    try:
        verdict = (reuse or reuse_window)(url)
    except Exception:                             # noqa: BLE001
        verdict = "none"
    if verdict == "shown":
        try:
            (raiser or raise_window)(home, platform)
        except Exception:                         # noqa: BLE001
            pass
        return True, lead + "switched to the open console window"
    if verdict == "closing":
        time.sleep(0.5)
        lead += "closed the older console window; "
    if platform.startswith("linux") and env.get("WSL_DISTRO_NAME"):
        candidates = [
            ("Chrome", "/mnt/c/Program Files/Google/Chrome/Application/chrome.exe"),
            ("Chrome", "/mnt/c/Program Files (x86)/Google/Chrome/Application/chrome.exe"),
            ("Edge", "/mnt/c/Program Files (x86)/Microsoft/Edge/Application/msedge.exe"),
            ("Edge", "/mnt/c/Program Files/Microsoft/Edge/Application/msedge.exe"),
        ]
        found = next(((name, path) for name, path in candidates if is_file(path)), None)
        if not found:
            return False, lead + "no Windows Chrome or Edge found: using the default browser"
        name, exe = found
        powershell = shutil.which("powershell.exe") or "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
        local = None
        try:
            result = run([powershell, "-NoProfile", "-NonInteractive", "-Command",
                          "$env:LOCALAPPDATA"], capture_output=True, timeout=30)
            if getattr(result, "returncode", 1) == 0:
                output = getattr(result, "stdout", b"") or b""
                if isinstance(output, bytes):
                    output = output.decode("utf-8", "replace")
                local = str(output).strip() or None
        except Exception:                             # noqa: BLE001
            local = None
        profile = (local + r"\GoldenThread\console-profile") if local else None
        target = write_bridge(url, home)
        target = "file://wsl.localhost/%s/%s" % (env["WSL_DISTRO_NAME"], target[len("file:///"):])
        launch_flags = flags(profile or "", "win32")
        if not profile:
            launch_flags = [x for x in launch_flags if not x.startswith("--user-data-dir=")]
        kw = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
              "close_fds": True, "start_new_session": True}
        popen([exe] + launch_flags + ["--app=" + target], **kw)
        return True, lead + "opened in Windows %s" % name

    found = find_browser(pref, platform, env, is_file, which)
    if not found:
        return False, lead + "no Chrome, Edge, Brave or Chromium found: using the default browser"
    name, exe = found
    prof = profile_dir(home)
    prof.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(str(prof), 0o700)
    except OSError:
        pass
    target = write_bridge(url, home)
    kw = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "close_fds": True}
    if platform.startswith("win"):
        kw["creationflags"] = 0x00000008 | 0x00000200 | 0x08000000
    else:
        kw["start_new_session"] = True
    popen(command(exe, prof, target, platform), **kw)
    return True, lead + "opened in a clean %s window (own profile, extensions off)" % name


# --- the optional launcher icon (W6) ------------------------------------------------------------------------------
_MASTER = []


def _master():
    """The icon drawn once at 512 px as premultiplied float rows: a deep-navy rounded tile with a soft warm glow and one
    continuous gold thread tied in a trefoil knot, passing over and under itself (a navy edge marks each crossing). No
    letter, no logo. Standard library only; every edge is anti-aliased from its distance."""
    if _MASTER:
        return _MASTER[0]
    import math
    N = 512
    px = 1.0 / N
    SEG = 240
    hw, halo = 0.040, 0.016
    pts, zs = [], []
    for k in range(SEG + 1):
        t = 2 * math.pi * k / SEG
        pts.append((0.5 + 0.093 * (math.sin(t) + 2 * math.sin(2 * t)), 0.5 - 0.093 * (math.cos(t) - 2 * math.cos(2 * t))))
        zs.append(-math.sin(3 * t))                                                # height: alternates over and under
    cell = 1.0 / 32
    grid = {}
    for k in range(SEG):
        x0, y0 = pts[k]
        x1, y1 = pts[k + 1]
        for gx in range(int((min(x0, x1) - 0.07) / cell), int((max(x0, x1) + 0.07) / cell) + 1):
            for gy in range(int((min(y0, y1) - 0.07) / cell), int((max(y0, y1) + 0.07) / cell) + 1):
                grid.setdefault((gx, gy), []).append(k)

    def aa(sd):
        return 0.0 if sd > px else 1.0 if sd < -px else 0.5 - sd / (2 * px)

    def apart(a, b):
        d = abs(a - b)
        return min(d, SEG - d) > 20                       # a different pass of the thread, not its own neighbour

    def near(x, y, reach):
        """[(z, edge distance, share inside, segment)] for the segments within `reach` of the thread's edge."""
        out = []
        for k in grid.get((int(x / cell), int(y / cell)), ()):
            x0, y0 = pts[k]
            vx, vy = pts[k + 1][0] - x0, pts[k + 1][1] - y0
            s = min(1.0, max(0.0, ((x - x0) * vx + (y - y0) * vy) / (vx * vx + vy * vy)))
            d = math.hypot(x - (x0 + s * vx), y - (y0 + s * vy)) - hw
            if d < reach:
                out.append((zs[k] + (zs[k + 1] - zs[k]) * s, d, max(0.0, min(1.0, -d / hw)), k))
        return out

    rows = []
    for j in range(N):
        y = (j + 0.5) * px
        row = []
        for i in range(N):
            x = (i + 0.5) * px
            qx, qy = abs(x - 0.5) - (0.5 - 0.225), abs(y - 0.5) - (0.5 - 0.225)
            sd_tile = math.hypot(max(qx, 0), max(qy, 0)) + min(max(qx, qy), 0) - 0.225
            a_tile = aa(sd_tile)
            if a_tile <= 0.0:
                row.append((0.0, 0.0, 0.0, 0.0))
                continue
            r, g, b = 26 - 18 * y, 38 - 26 * y, 84 - 56 * y                       # top-lit navy
            glow = max(0.0, 1.0 - math.hypot(x - 0.5, y - 0.5) / 0.5)
            glow *= glow * 0.15
            r, g, b = r + (255 - r) * glow, g + (205 - g) * glow, b + (110 - b) * glow
            rim = max(0.0, 1.0 - abs(sd_tile + 0.008) / 0.008) * 0.35
            r, g, b = r + (110 - r) * rim, g + (130 - g) * rim, b + (200 - b) * rim
            if 0.10 < x < 0.90 and 0.10 < y < 0.90:
                sh = [c[1] for c in near(x - 0.004, y - 0.016, 0.03)]               # soft drop shadow of the whole knot
                if sh:
                    a = max(0.0, min(1.0, 0.5 - min(sh) / 0.06)) * 0.45
                    r, g, b = r * (1 - a), g * (1 - a), b * (1 - a)
                cands = near(x, y, halo + px)
                body = [c for c in cands if c[1] < px]
                if body:
                    top = max(body, key=lambda c: c[0])
                    same = [c for c in body if not apart(c[3], top[3])]
                    top = (top[0], min(c[1] for c in same), max(c[2] for c in same), top[3])
                    u = min(1.0, max(0.0, (x * 0.55 + (1 - y) * 0.45 - 0.2) / 0.75))   # light from the upper left
                    gr, gg, gb = 204 + 51 * u, 140 + 96 * u, 24 + 106 * u
                    lift = 0.78 + 0.22 * top[2]
                    gr, gg, gb = min(255, gr * lift + 18 * top[2]), min(255, gg * lift + 14 * top[2]), min(255, gb * lift)
                    cov = aa(top[1])
                    ha = 0.0
                    for c in cands:                                                 # a strand clearly above edges this one
                        if c[0] > top[0] + 0.25 and apart(c[3], top[3]):
                            ha = max(ha, aa(c[1] - halo))
                    gr, gg, gb = gr * (1 - ha) + 14 * ha, gg * (1 - ha) + 20 * ha, gb * (1 - ha) + 50 * ha
                    r, g, b = r * (1 - cov) + gr * cov, g * (1 - cov) + gg * cov, b * (1 - cov) + gb * cov
            row.append((r * a_tile, g * a_tile, b * a_tile, a_tile))
        rows.append(row)
    _MASTER.append(rows)
    return rows


def _drawn_png(size):
    """The icon as a size x size RGBA PNG (size a power of two up to 512), box-filtered down from the master."""
    m = _master()
    f = 512 // size
    raw = bytearray()
    for j in range(size):
        raw.append(0)
        for i in range(size):
            if f == 1:
                pr, pg, pb, pa = m[j][i]
            else:
                pr = pg = pb = pa = 0.0
                for yy in range(j * f, j * f + f):
                    r_ = m[yy]
                    for xx in range(i * f, i * f + f):
                        c = r_[xx]
                        pr += c[0]
                        pg += c[1]
                        pb += c[2]
                        pa += c[3]
                n = f * f
                pr, pg, pb, pa = pr / n, pg / n, pb / n, pa / n
            if pa <= 0.0:
                raw += b"\x00\x00\x00\x00"
            else:
                raw += bytes((min(255, round(pr / pa)), min(255, round(pg / pa)), min(255, round(pb / pa)),
                              min(255, round(pa * 255))))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(raw), 9)) + chunk(b"IEND", b""))


ICON_DIR = HERE.parent / "templates" / "ui" / "icon"


def _png(size):
    """The launcher icon as a size x size RGBA PNG. The shipped files (templates/ui/icon/gt-<size>.png, the owner's
    design: the whole tile with its caption at 128 px and up, the chip and swirl alone at 48 and 64 px, a bold gold GT on a
    plain dark tile at 32 and 16 px) win; with
    a size missing, or the folder missing, the code-drawn gold knot is made instead."""
    f = ICON_DIR / ("gt-%d.png" % size)
    try:
        data = f.read_bytes()
        if data[:8] == b"\x89PNG\r\n\x1a\n" and struct.unpack(">II", data[16:24]) == (size, size):
            return data
    except (OSError, struct.error):
        pass
    return _drawn_png(size)


def _ico(png256):
    """A one-image .ico holding a 256 px PNG (Windows Vista and later)."""
    return struct.pack("<HHH", 0, 1, 1) + struct.pack("<BBBBHHII", 0, 0, 0, 0, 1, 32, len(png256), 22) + png256


def _launch_sh(gt_ui):
    """Shell body that runs `gt_ui.py open`; if the baked path is gone after an upgrade it takes the newest copy."""
    return ('#!/bin/sh\nU=%s\n'
            '[ -f "$U" ] || U=$(ls -d "$HOME"/.claude/plugins/cache/golden-thread-plugin/gt/*/scripts/gt_ui.py '
            '2>/dev/null | sort -V | tail -1)\n'
            '[ -n "$U" ] || exit 1\nexec %s -B "$U" open\n') % (_sq(str(gt_ui)), _sq(sys.executable))


def _sq(s):
    return "'" + s.replace("'", "'\\''") + "'"


def launcher_path(home=None, platform=None):
    home = Path(home or os.path.expanduser("~"))
    platform = platform or sys.platform
    if platform == "darwin":
        return home / "Applications" / (LAUNCHER_NAME + ".app")
    if platform.startswith("win"):
        return home / "AppData" / "Roaming" / "Microsoft" / "Windows" / "Start Menu" / "Programs" / (LAUNCHER_NAME + ".lnk")
    return home / ".local" / "share" / "applications" / "golden-thread-console.desktop"


def _write_icns(dest, work, run=subprocess.run):
    """gt.icns at `dest` from the launcher icon PNGs, via iconutil on an iconset made inside `work` (removed after).
    -> True when iconutil succeeded. Shared by the launcher and the native gt window (gt_ui_host)."""
    iconset = Path(work) / "gt.iconset"
    iconset.mkdir(parents=True, exist_ok=True)
    cache = {}
    try:
        for name, px in (("16x16", 16), ("16x16@2x", 32), ("32x32", 32), ("32x32@2x", 64), ("128x128", 128),
                         ("128x128@2x", 256), ("256x256", 256), ("256x256@2x", 512), ("512x512", 512)):
            cache.setdefault(px, _png(px))
            (iconset / ("icon_%s.png" % name)).write_bytes(cache[px])
        r = run(["/usr/bin/iconutil", "-c", "icns", str(iconset), "-o", str(dest)], capture_output=True)
    finally:
        shutil.rmtree(str(iconset), ignore_errors=True)
    return getattr(r, "returncode", 1) == 0


def launcher_sealed_refusal(home=None, platform=None):
    """Under sealed mode (integrity active and paranoid.seal_all) D1 seals the Mac launcher at its fixed path, so it
    is written only inside the gt install's holder. -> the refusal text, or None when writing is allowed."""
    if (platform or sys.platform) != "darwin":
        return None
    try:
        import gt_ui_host
        if gt_ui_host.sealed_mode(home) and not gt_ui_host.inside_install_holder(home):
            return "sealed: the launcher is locked core; run the gt install (gt_integrity.py upgrade <tree>)"
    except Exception:                             # noqa: BLE001  no integrity tools: open mode
        return None
    return None


def make_launcher(home=None, platform=None, gt_ui=None, run=subprocess.run, allow_sealed=False, desktop=False, env=None):
    """Create the launcher for this OS. Returns (path, note). Never touches anything outside the owner's own
    Applications / menu folders and ~/.claude/golden-thread/ui. Under sealed mode only the install writes it."""
    home = Path(home or os.path.expanduser("~"))
    platform = platform or sys.platform
    env = os.environ if env is None else env
    gt_ui = Path(gt_ui or HERE / "gt_ui.py")
    out = launcher_path(home, platform)
    if not allow_sealed:
        why = launcher_sealed_refusal(home, platform)
        if why:
            return None, why
    icons = ui_dir(home) / "icons"
    icons.mkdir(parents=True, exist_ok=True)
    if platform == "darwin":
        res, macos = out / "Contents" / "Resources", out / "Contents" / "MacOS"
        res.mkdir(parents=True, exist_ok=True)
        macos.mkdir(parents=True, exist_ok=True)
        if not _write_icns(res / "gt.icns", icons, run):
            return None, "iconutil failed: the launcher was not created"
        sh = macos / "launch"
        # the same bytes as the native host's launch.sh: nothing baked in (no python3 or gt_ui path of whoever ran this,
        # which at install is install.sh's python3), so a rebuild by any caller leaves the launcher the same
        import gt_ui_host
        sh.write_bytes(gt_ui_host.LAUNCH_SH)
        sh.chmod(0o755)
        (out / "Contents" / "Info.plist").write_bytes((
            '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
            '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n<plist version="1.0"><dict>\n'
            '<key>CFBundleName</key><string>%s</string>\n<key>CFBundleDisplayName</key><string>%s</string>\n'
            '<key>CFBundleIdentifier</key><string>com.goldenthread.console</string>\n'
            '<key>CFBundleExecutable</key><string>launch</string>\n<key>CFBundleIconFile</key><string>gt</string>\n'
            '<key>CFBundlePackageType</key><string>APPL</string>\n<key>CFBundleVersion</key><string>1</string>\n'
            '<key>LSUIElement</key><true/>\n'
            '</dict></plist>\n' % (LAUNCHER_NAME, LAUNCHER_NAME)).encode("utf-8"))
        # LSUIElement: the launcher itself never shows in the Dock, so the open console is ONE gt icon (D9, O10)
        return out, "created; the open console shows as gt in the Dock (the native window) or as the browser " \
                    "(the Chrome window); this icon is for Finder, Launchpad and Spotlight"
    if platform.startswith("win"):
        ico = icons / "gt.ico"
        ico.write_bytes(_ico(_png(256)))
        out.parent.mkdir(parents=True, exist_ok=True)
        py = sys.executable.replace("python.exe", "pythonw.exe") if sys.executable.endswith("python.exe") else sys.executable
        q = lambda x: str(x).replace("'", "''")      # noqa: E731 -- one quote style for PowerShell single-quoted text
        ps = ("$w=New-Object -ComObject WScript.Shell;$s=$w.CreateShortcut('%s');$s.TargetPath='%s';"
              "$s.Arguments='-B \"%s\" open';$s.IconLocation='%s';$s.Save()"
              % (q(out), q(py), q(gt_ui), q(ico)))
        if desktop:
            # the real Desktop folder (it may be redirected, as OneDrive does); never replaces a file already there
            ps += (";$p=Join-Path ([Environment]::GetFolderPath('Desktop')) '%s.lnk';if(-not (Test-Path -LiteralPath $p)){"
                   "$t=$w.CreateShortcut($p);$t.TargetPath='%s';$t.Arguments='-B \"%s\" open';$t.IconLocation='%s';$t.Save()}"
                   % (q(LAUNCHER_NAME), q(py), q(gt_ui), q(ico)))
        r = run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True)
        if getattr(r, "returncode", 1) != 0:
            return None, "PowerShell could not create the shortcut"
        return out, "created in the Start menu" + (" and on the Desktop" if desktop else "")
    icon = icons / "gt.png"
    icon.write_bytes(_png(256))
    sh = ui_dir(home) / "console-launch.sh"
    sh.write_bytes(_launch_sh(gt_ui).encode("utf-8"))
    sh.chmod(0o755)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(("[Desktop Entry]\nType=Application\nName=%s\nExec=%s\nIcon=%s\nTerminal=false\nCategories=Utility;\n"
                   % (LAUNCHER_NAME, _sq(str(sh)), icon)).encode("utf-8"))
    if platform.startswith("linux") and env.get("WSL_DISTRO_NAME"):
        ico = icons / "gt.ico"
        ico.write_bytes(_ico(_png(256)))
        powershell = shutil.which("powershell.exe") or "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
        distro = str(env["WSL_DISTRO_NAME"])
        win_ico = "\\\\wsl.localhost\\%s\\%s" % (distro, str(ico).replace("/", "\\"))
        launch_path = str(sh)
        args = ('--headless wsl.exe -d "%s" -- bash -lc "sh %s > /tmp/gt-console-launch.log 2>&1; '
                'while pgrep -f \'gt_ui[.]py serve\' >/dev/null; do sleep 30; done"') % (
            distro, _sq(launch_path))
        q = lambda x: str(x).replace("'", "''")  # noqa: E731
        ps = ("$ErrorActionPreference='Stop';$w=New-Object -ComObject WScript.Shell;"
              "$d=Join-Path $env:LOCALAPPDATA 'GoldenThread';New-Item -ItemType Directory -Force -Path $d | Out-Null;"
              "$ico=Join-Path $d 'gt.ico';Copy-Item -LiteralPath '%s' -Destination $ico -Force;"
              "$p=Join-Path ([Environment]::GetFolderPath('Programs')) 'Golden Thread Console.lnk';"
              "$s=$w.CreateShortcut($p);$s.TargetPath=(Join-Path $env:SystemRoot 'System32\\conhost.exe');"
              "$s.Arguments='%s';$s.IconLocation=$ico;$s.Save()"
              % (q(win_ico), q(args)))
        if desktop:
            ps += (";$p=Join-Path ([Environment]::GetFolderPath('Desktop')) 'Golden Thread Console.lnk';"
                   "if(-not (Test-Path -LiteralPath $p)){"
                   "$s=$w.CreateShortcut($p);$s.TargetPath=(Join-Path $env:SystemRoot 'System32\\conhost.exe');"
                   "$s.Arguments='%s';$s.IconLocation=$ico;$s.Save()}" % q(args))
        try:
            r = run([powershell, "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True)
        except OSError as e:
            return None, "Windows shortcut not created: %s" % (str(e).strip().splitlines() or ["PowerShell not found"])[0]
        if getattr(r, "returncode", 1) != 0:
            err = getattr(r, "stderr", b"") or getattr(r, "stdout", b"") or b"PowerShell failed"
            if isinstance(err, bytes):
                err = err.decode("utf-8", "replace")
            return None, "Windows shortcut not created: %s" % (str(err).strip().splitlines() or ["PowerShell failed"])[0]
        return out, "created in the Windows Start menu" + (" and on the Desktop" if desktop else "")
    return out, "created in the applications menu"


def remove_launcher(home=None, platform=None, run=subprocess.run, env=None):
    out = launcher_path(home, platform)
    if out.is_dir():
        shutil.rmtree(str(out))
    elif out.exists():
        out.unlink()
    if (platform or sys.platform).startswith("linux") and (os.environ if env is None else env).get("WSL_DISTRO_NAME"):
        powershell = shutil.which("powershell.exe") or "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
        q = lambda x: str(x).replace("'", "''")  # noqa: E731
        ps = ("$ErrorActionPreference='Stop';"
              "$p=Join-Path ([Environment]::GetFolderPath('Programs')) 'Golden Thread Console.lnk';"
              "if(Test-Path -LiteralPath $p){Remove-Item -LiteralPath $p -Force};"
              "$p=Join-Path ([Environment]::GetFolderPath('Desktop')) 'Golden Thread Console.lnk';"
              "if(Test-Path -LiteralPath $p){Remove-Item -LiteralPath $p -Force}")
        try:
            run([powershell, "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True)
        except OSError:
            pass
    return out


def main(argv=None):
    a = list(sys.argv[1:] if argv is None else argv)
    cmd = a[0] if a else "check"
    if cmd == "launcher":
        sub = a[1] if len(a) > 1 else "create"
        if sub == "remove":
            why = launcher_sealed_refusal()
            if why:
                print("not removed: " + why, file=sys.stderr)
                return 1
            print("removed " + str(remove_launcher()))
            return 0
        p, note = make_launcher(desktop="--desktop" in a)
        print("%s: %s" % (p or "not created", note))
        return 0 if p else 1
    if cmd == "check":
        import gt_ui_host
        if "--reset" in a:
            print("marks cleared" if gt_ui_host.clear_marks(gt_ui_host.Paths()) else "no marks to clear")
            return 0
        if "--repro" in a:
            return gt_ui_host.repro()
        win, pref = read_settings()
        found = find_browser(pref)
        print("ui_window=%s ui_window_browser=%s; browser: %s" % (win, pref, found[1] if found else "none found"))
        fb = last_fallback()
        if fb:
            print("last time the gt window did not open: %s (%s)" % (fb["why"], fb["at"]))
        if sys.platform == "darwin":
            for line in gt_ui_host.status():
                print(line)
        return 0
    print("usage: gt_ui_window.py [check [--reset | --repro] | launcher create [--desktop] | launcher remove]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
