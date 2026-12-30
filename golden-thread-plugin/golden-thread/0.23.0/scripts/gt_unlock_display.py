import re


_LOCAL_DISPLAY = re.compile(r"^:[0-9]+(\.[0-9]+)?$")


def _bool_or_none(value):
    return value is None or type(value) is bool


def _str_or_none(value):
    return value is None or type(value) is str


def _int_or_none(value):
    return value is None or (type(value) is int)


def display_state(platform, probes):
    if not isinstance(probes, dict):
        return "indeterminate"

    if platform == "darwin":
        on_console = probes.get("on_console")
        screen_locked = probes.get("screen_locked")
        manager = probes.get("manager")

        if not _bool_or_none(on_console):
            return "indeterminate"
        if not _bool_or_none(screen_locked):
            return "indeterminate"
        if not _str_or_none(manager):
            return "indeterminate"
        if manager in ("Background", "System"):
            return "headless"
        if on_console is None or manager is None:
            return "indeterminate"
        if manager != "Aqua" or on_console is not True or screen_locked is True:
            return "failed"
        return "ok"

    if platform == "win32":
        session_id = probes.get("session_id")
        console_id = probes.get("console_id")
        input_desktop = probes.get("input_desktop")

        if not _int_or_none(session_id) or not _int_or_none(console_id):
            return "indeterminate"
        if not _str_or_none(input_desktop):
            return "indeterminate"
        if session_id == 0:
            return "headless"
        if session_id is None or console_id is None or input_desktop is None:
            return "indeterminate"
        if session_id != console_id or input_desktop != "Default":
            return "failed"
        return "ok"

    if isinstance(platform, str) and platform.startswith("linux"):
        logind = probes.get("logind")
        display = probes.get("display")
        wayland_ok = probes.get("wayland_ok")

        if not isinstance(logind, dict):
            return "indeterminate"
        if not _str_or_none(display) or not _bool_or_none(wayland_ok):
            return "indeterminate"

        active = logind.get("Active")
        remote = logind.get("Remote")
        session_type = logind.get("Type")
        if (
            type(active) is not str
            or type(remote) is not str
            or type(session_type) is not str
        ):
            return "indeterminate"

        if session_type in ("tty", "unspecified") and display is None:
            return "headless"
        if active != "yes" or remote != "no":
            return "failed"
        if session_type == "x11":
            if display is None or _LOCAL_DISPLAY.fullmatch(display) is None:
                return "failed"
            return "ok"
        if session_type == "wayland":
            if wayland_ok is True:
                return "ok"
            if wayland_ok is False:
                return "failed"
            return "indeterminate"
        return "indeterminate"

    return "indeterminate"
