"""Choose the channel for unlocking a TOTP session."""


def channel_for(mode, prompt, display):
    """Return the channel, reason, and message for the given settings."""
    terminal_mode = type(mode) is str and mode == "terminal"
    tty_prompt = type(prompt) is str and prompt == "tty"
    known_displays = {"ok", "failed", "headless", "indeterminate"}
    if type(display) is str and display in known_displays:
        display_state = display
    else:
        display_state = "indeterminate"

    if tty_prompt:
        if not terminal_mode:
            return {
                "channel": "deny",
                "reason": "settings_conflict",
                "message": (
                    "Change totp.prompt and totp.confirm_mode to resolve "
                    "this settings conflict."
                ),
            }
        return {
            "channel": "terminal",
            "reason": None,
            "message": "Continue in the terminal.",
        }

    if display_state == "ok":
        return {
            "channel": "dialog",
            "reason": None,
            "message": "Continue in the dialog.",
        }

    if display_state == "failed":
        return {
            "channel": "deny",
            "reason": "display_failed",
            "message": "Change totp.display because the display check failed.",
        }

    if display_state == "headless":
        if terminal_mode:
            return {
                "channel": "terminal",
                "reason": None,
                "message": "Continue in the terminal.",
            }
        return {
            "channel": "deny",
            "reason": "no_display",
            "message": "Change totp.display to use a display or choose terminal mode.",
        }

    return {
        "channel": "deny",
        "reason": "display_indeterminate",
        "message": "Change totp.display because it cannot be checked.",
    }
