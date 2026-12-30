import ctypes
import ctypes.wintypes
import os
import plistlib
import stat as stat_module
import subprocess
import sys

from gt_unlock_display import display_state


_MINIMAL_ENV = {"PATH": "/usr/bin:/bin", "LANG": "C"}


def _default_stat(path):
    value = os.stat(path)
    return stat_module.S_ISSOCK(value.st_mode), value.st_uid


class _WindowsAPI:
    def __init__(self):
        self._kernel32 = ctypes.windll.kernel32
        self._user32 = ctypes.windll.user32

    def process_session_id(self):
        session_id = ctypes.wintypes.DWORD()
        ok = self._kernel32.ProcessIdToSessionId(
            self._kernel32.GetCurrentProcessId(),
            ctypes.byref(session_id),
        )
        if not ok:
            return None
        return session_id.value

    def console_session_id(self):
        value = self._kernel32.WTSGetActiveConsoleSessionId()
        if value == 0xFFFFFFFF:
            return None
        return value

    def input_desktop_name(self):
        handle = self._user32.OpenInputDesktop(0, False, 0x0001)
        if not handle:
            return None
        try:
            size = ctypes.wintypes.DWORD()
            buffer = ctypes.create_unicode_buffer(256)
            if not self._user32.GetUserObjectInformationW(
                handle,
                2,
                buffer,
                ctypes.sizeof(buffer),
                ctypes.byref(size),
            ):
                return None
            return buffer.value
        finally:
            self._user32.CloseDesktop(handle)


def _run(run, args):
    try:
        result = run(
            args,
            capture_output=True,
            text=True,
            timeout=5,
            env=dict(_MINIMAL_ENV),
        )
        if result.returncode != 0:
            return None
        return result.stdout
    except Exception:
        return None


def _darwin_probes(run, getuid):
    manager_output = _run(run, ["/bin/launchctl", "managername"])
    manager = None if manager_output is None else manager_output.strip()

    on_console = None
    screen_locked = None
    ioreg_output = _run(run, ["/usr/sbin/ioreg", "-n", "Root", "-d1", "-a"])
    if ioreg_output is not None:
        try:
            if isinstance(ioreg_output, bytes):
                ioreg_output = ioreg_output.decode("latin-1")
            value = plistlib.loads(ioreg_output.encode("latin-1"))
            users = (
                value["IOConsoleUsers"]
                if isinstance(value, dict)
                else value[0]["IOConsoleUsers"]
            )
            uid = getuid()
            user = next(
                item
                for item in users
                if item.get("kCGSSessionUserIDKey") == uid
            )
            on_console = user.get("kCGSSessionOnConsoleKey")
            screen_locked = user.get("CGSSessionScreenIsLocked")
        except Exception:
            on_console = None
            screen_locked = None

    return {
        "manager": manager,
        "on_console": on_console,
        "screen_locked": screen_locked,
    }


def _win32_probes(win):
    values = {}
    for name, method in (
        ("session_id", "process_session_id"),
        ("console_id", "console_session_id"),
        ("input_desktop", "input_desktop_name"),
    ):
        try:
            values[name] = getattr(win, method)()
        except Exception:
            values[name] = None
    return values


def _linux_probes(env, run, getuid, stat):
    try:
        session_id = env.get("XDG_SESSION_ID")
    except Exception:
        session_id = None

    valid_session = (
        isinstance(session_id, str)
        and bool(session_id)
        and session_id.isascii()
        and session_id.isdigit()
    )
    logind = None
    if valid_session:
        output = _run(
            run,
            [
                "/usr/bin/loginctl",
                "show-session",
                session_id,
                "-p",
                "Active",
                "-p",
                "Remote",
                "-p",
                "Type",
            ],
        )
        if output is not None:
            try:
                parsed = {}
                for line in output.splitlines():
                    key, separator, value = line.partition("=")
                    if separator:
                        parsed[key] = value
                if all(key in parsed for key in ("Active", "Remote", "Type")):
                    logind = {
                        "Active": parsed["Active"],
                        "Remote": parsed["Remote"],
                        "Type": parsed["Type"],
                    }
            except Exception:
                logind = None

    try:
        display = env.get("DISPLAY")
    except Exception:
        display = None

    wayland_ok = None
    try:
        wayland_name = env.get("WAYLAND_DISPLAY")
        runtime_dir = env.get("XDG_RUNTIME_DIR")
        if wayland_name is not None and runtime_dir is not None:
            if (
                not wayland_name
                or "/" in wayland_name
                or ".." in wayland_name
            ):
                wayland_ok = False
            else:
                try:
                    is_socket, owner = stat(
                        runtime_dir + "/" + wayland_name
                    )
                    wayland_ok = is_socket is True and owner == getuid()
                except Exception:
                    wayland_ok = False
    except Exception:
        wayland_ok = False

    return {
        "session_id": session_id if valid_session else None,
        "logind": logind,
        "display": display,
        "wayland_ok": wayland_ok,
    }


def collect(
    platform=None,
    run=None,
    env=None,
    getuid=None,
    stat=None,
    win=None,
):
    platform = sys.platform if platform is None else platform
    run = subprocess.run if run is None else run
    env = os.environ if env is None else env
    getuid = getattr(os, "getuid", None) if getuid is None else getuid
    stat = _default_stat if stat is None else stat

    try:
        if platform == "darwin":
            return _darwin_probes(run, getuid)
        if platform == "win32":
            if win is None:
                try:
                    win = _WindowsAPI()
                except Exception:
                    win = None
            if win is None:
                return {
                    "session_id": None,
                    "console_id": None,
                    "input_desktop": None,
                }
            return _win32_probes(win)
        if platform.startswith("linux"):
            return _linux_probes(env, run, getuid, stat)
    except Exception:
        pass

    return {}


def current_state(platform=None, **kwargs):
    platform = sys.platform if platform is None else platform
    probes = collect(platform=platform, **kwargs)
    try:
        return display_state(platform, probes)
    except Exception:
        return "indeterminate"
