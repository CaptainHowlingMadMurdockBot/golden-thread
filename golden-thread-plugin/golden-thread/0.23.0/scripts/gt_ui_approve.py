"""The console's Approve click, typed into the session's iTerm2 terminal."""

from gt_ui_terminal_type import TerminalTypeError, type_into_terminal

CHOICES = {"yes": "1", "always": "2", "no": "3"}


def approve(pid, choice, log_path=None):
    if not isinstance(pid, int) or isinstance(pid, bool) or pid < 1:
        return {"ok": False, "code": "bad_pid"}

    if choice not in CHOICES:
        return {"ok": False, "code": "bad_choice"}

    try:
        type_into_terminal(pid, CHOICES[choice], log_path=log_path)
    except TerminalTypeError as exc:
        return {"ok": False, "code": str(exc)}
    except Exception:
        return {"ok": False, "code": "internal_error"}

    return {"ok": True}
