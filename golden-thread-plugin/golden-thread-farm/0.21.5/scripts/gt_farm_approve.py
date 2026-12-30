#!/usr/bin/env python3
"""gt_farm_approve.py -- the sealed approval terminal for hosted sends (0.23.0, hosted vault answers design rev 4 K3,
K4; unit U7b).

    python3 -I <installed gt_farm_approve.py> approve <pending id>   approve or decline one held hosted request
    python3 -I <installed gt_farm_approve.py> window <hex id>        open an L2 window to one hosted engine

Exactly that command line: no path argument and no option (the unlock authority checks the same shape, the real path
of this file, that a person's terminal started it and, for `approve`, that the id is the pending id it decides). The
environment is closed first (gt_farm_env: every GT_* and other unkept variable is gone). It runs only with a terminal
on stdin and stdout.

approve: the held request (gt_farm_broker.pending_get: PENDING_DIR/<id>.json) is read ONCE. Its engine's host and
model come from the SIGNED farm manifest, never from the record. Its body is shown only through gt_farm_render: each
message's text numbered and escaped, every other field as escaped JSON, when the bytes are exactly the broker's own
serialisation of what is shown; otherwise, and on `r`, the exact bytes themselves. The request id is shown first, with a line saying
to approve only the id the owner's own panel or session reported (a Quick Ask hold has its own id: the same words
asked by someone else are another request). On `a`, one Touch ID / Windows
Hello through the authority's confirm_action farm_send_decide binds the pending id, the engine, the host and model,
the length and the FULL sha256 of the shown bytes, and of their max_output_tokens retry form (computed here from the
same bytes). The session then asks the same question again within the approval's two minutes and the broker sends
those bytes once. A held hosted agent run (gt_farm_agent_ops.descriptor) is shown by agent_view through the same
renderer, and asked as ONE run: its files, bytes of file content, steps and spend cap, with a line saying file contents
are not shown. `d` declines: the record is dropped, nothing is asked of the authority. `q` quits: the request
stays held until it expires.

window: lists the signed manifest's rows; the person names one and may type minutes and a byte budget (Enter keeps
this engine's default from the owner's service table, gt_farm_hostgate.engine_approval, else the authority's); one
Touch ID / Windows Hello through confirm_action farm_window_open.

THE CHECK (design 21 decision 2, owner 2026-11-23). Under hosted_gate standard the authority accepts an authenticator
code (TOTP) where no platform factor is usable; the prompts here name the kind of check, and the code is typed at this
terminal (the call carries `tty` and this process answers the authority's question). strict: a platform factor only.

Exit: 0 approved, declined or window opened | 1 refused or quit | 2 usage.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)                 # -I leaves the script's folder off sys.path
import gt_farm_env  # noqa: E402 -- standard library only; first, before any other farm or core module
gt_farm_env.enter(__name__)  # noqa: E402 -- run as the sealed program: every GT_* and unkept variable is gone

import hashlib  # noqa: E402
import json  # noqa: E402
import math  # noqa: E402
import re  # noqa: E402
import subprocess  # noqa: E402
import time  # noqa: E402

import gt_farm_broker as B  # noqa: E402
import gt_farm_corpus_lib as L  # noqa: E402
import gt_farm_render as R  # noqa: E402

SUBCOMMANDS = ("approve", "window")
ID_RE = re.compile(r"\A[0-9a-f]{8,64}\Z")             # the authority's FARM_ARGV_ID
USAGE = ("usage: python3 -I gt_farm_approve.py approve <pending id> | window <hex id>   (8 to 64 lowercase hex; "
         "nothing else)")
PREVIEW_CHARS = 140                                   # escaped characters of the question in the Touch ID sheet
MEDIA_DECLINED = "you chose not to raise the media limit"
MEDIA_LIMIT_MAX = 9999999
_DOLLARS = re.compile(r"\A\$?[1-9][0-9]{0,6}\Z")


class Quit(Exception):
    pass


class Refused(Exception):
    pass


def authority(params):
    """-> the unlock authority's confirm_action answer; Refused with its reason (escaped by the caller). An
    authenticator code (hosted_gate standard, no platform factor usable) is typed at THIS terminal, the sealed
    requester the authority checked (`tty`: the authority asks this process, never a request parameter)."""
    if not L._gi().unlock_enabled():
        raise Refused("this needs gt unlock on, with Touch ID, Windows Hello or (hosted_gate standard) an "
                      "authenticator code enrolled")
    try:
        client = L._core("gt_unlock_client")
        res = client.call("confirm_action", params, answer=client.tty_answer)
    except Exception as e:                                # noqa: BLE001 -- IpcError and anything else: refused
        raise Refused("gt unlock refused: %s" % (getattr(e, "message", "") or str(e) or type(e).__name__))
    if not isinstance(res, dict) or res.get("confirmed") is not True:
        raise Refused("gt unlock did not confirm")
    return res


def check_words():
    """-> the kind of check the approval asks for, in words ("Touch ID", "an authenticator code (TOTP)"), by the
    hosted_gate profile and the enrolled factors (gt_farm_hostgate.approval_factor); "gt unlock" when none qualifies
    (the authority then refuses)."""
    try:
        import gt_farm_hostgate as HG
        return HG.check_name(HG.approval_factor())
    except Exception:                                     # noqa: BLE001 -- words only
        return "gt unlock"


def window_defaults(engine):
    """-> {"minutes": N|None, "budget": N|None}: this engine's window defaults from the owner's service table
    (gt_farm_hostgate.engine_approval: honoured as asked only from an owner-stamped table, else only where smaller than
    the authority's). None: the authority's own default."""
    try:
        import gt_farm_hostgate as HG
        ap = HG.engine_approval(engine)
        return {"minutes": ap.get("minutes"), "budget": ap.get("bytes")}
    except Exception:                                     # noqa: BLE001 -- the authority's defaults
        return {"minutes": None, "budget": None}


def signed_rows():
    try:
        return L.load_current()["manifest"]["rows"]
    except L.CorpusError as e:
        raise Refused(str(e))


def signed_row(engine):
    row = next((r for r in signed_rows() if r.get("name") == engine), None)
    if row is None:
        raise Refused("the engine %s is not in the signed farm manifest" % engine)
    return row


def canonical(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def readable(body):
    """-> the display lines of `body` field by field, or None when that view could hide anything: the bytes are not
    one strict JSON object (a duplicate key, NaN), not exactly the broker's serialisation of the parsed object, or a
    message is not exactly {role, content: text}."""
    try:
        obj = B.parse_line(body)
        if not isinstance(obj, dict) or canonical(obj) != body:
            return None
    except (B.BrokerError, ValueError, UnicodeError):
        return None
    msgs = obj.get("messages")
    if not (isinstance(msgs, list) and all(isinstance(m, dict) and set(m) == {"role", "content"}
                                           and isinstance(m["role"], str) and isinstance(m["content"], str)
                                           for m in msgs)):
        return None
    out = []
    for k, v in obj.items():
        if k == "messages":
            for i, m in enumerate(v, 1):
                out.append("-- message %d, role %s:" % (i, R.name(m["role"])))
                out += R.render(m["content"].encode("utf-8", "surrogatepass"))
        else:
            out.append("-- field %s:" % R.name(k))
            out += R.render(json.dumps(v, ensure_ascii=False).encode("utf-8", "surrogatepass"))
    return out


def preview(body):
    """-> a short line for the Touch ID sheet: the last user message's text (lines joined with ' | '), cut so that
    its escaped form fits PREVIEW_CHARS. The terminal showed the whole body; the sheet binds its sha256."""
    try:
        obj = B.parse_line(body)
        text = obj.get("input")
        if text is None:
            text = [m["content"] for m in obj["messages"] if m.get("role") == "user"][-1]
        if not isinstance(text, str):
            return "the body shown in the approval terminal"
    except (B.BrokerError, KeyError, IndexError, TypeError, AttributeError, ValueError):
        return "the body shown in the approval terminal"
    return _fit(" | ".join(ln.strip() for ln in text.splitlines() if ln.strip()) or "(empty)")


def _fit(text):
    """-> `text` cut so that its escaped form fits PREVIEW_CHARS."""
    while len(R.name(text)) > PREVIEW_CHARS:
        text = text[:-4] + "~"
    return text


def run_terms(desc):
    """-> "F files, B bytes of file content, up to S steps and $C" for a held agent run: counted from the file rows
    the run holds (never a totals field), with the step and spend caps of its limits."""
    files = desc["files"]
    lim = desc["caps"].get("limits") or {}
    steps, usd = lim.get("max_steps"), lim.get("usd_cap")
    num = (int, float)
    return "%d file%s, %d bytes of file content, up to %s and %s" % (
        len(files), "" if len(files) == 1 else "s", sum(f["size"] for f in files),
        "%d steps" % steps if isinstance(steps, num) and not isinstance(steps, bool) else "the default step limit",
        "$%.2f" % usd if isinstance(usd, num) and not isinstance(usd, bool) else "no run spend cap of its own")


def agent_view(desc, width=None):
    """-> the display lines of a held agent run's descriptor (gt_farm_agent_ops.descriptor), every value a session or
    model could shape through gt_farm_render like readable(): each labelled line by R.row (a label written here, the
    value escaped, wrapped at the terminal width behind the renderer's gutter, so neither a line break nor the
    terminal's own wrap starts a row with a value), message text behind the renderer's numbered gutter (R.render)."""
    def js(v):
        return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, sort_keys=True)

    out = []

    def line(*parts):
        out.extend(R.row(*parts, width=width))
    run, eng = desc["run"], desc["engine"]
    line("-- commands the model runs can see which files exist under your home folder, their sizes and dates, and this Mac's host name;")
    line(" those answers go to the provider. File contents there cannot be read.")
    line("-- engine (the run's descriptor): host ", eng["host"], ", model ", eng["model"])
    line("-- test command: ", run["test_command"])
    for word in ("allow", "deny"):                       # one glob a line: a glob holding ", " cannot pass as two
        line("-- %s globs: %d" % (word, len(run[word])))
        for g in run[word]:
            line("   glob ", g)
    caps = desc["caps"]
    for k, v in sorted(caps.items()):
        if k == "limits" and isinstance(v, dict):
            for lk, lv in sorted(v.items()):
                line("-- limit ", lk, " = ", js(lv))
        else:
            line("-- cap ", k, " = ", js(v))
    line("-- folders: %d" % len(desc["dirs"]))
    for d in desc["dirs"]:
        line("   folder ", d)
    line("-- files: %d (path, bytes, sha256 prefix, executable; the contents are NOT shown)" % len(desc["files"]))
    for f in desc["files"]:
        line("   file ", f["path"], ", %d bytes, sha256 " % f["size"], f["sha256"][:16],
             ", exec %s" % ("yes" if f["exec"] else "no"))
    for i, m in enumerate(desc["messages"], 1):
        line("-- message %d, role " % i, m["role"], ":")
        out.extend(R.render(m["content"].encode("utf-8", "surrogatepass"), width=width))
    for k in sorted(set(desc) - {"engine", "run", "caps", "dirs", "files", "messages"}):
        line("-- field ", k, ":")
        out.extend(R.render(json.dumps(desc[k], ensure_ascii=False, sort_keys=True).encode("utf-8", "surrogatepass"),
                            width=width))
    return out


def video_line(body, row):
    """-> `VIDEO: N s at RES, at most $X.XX` for a held video request, else None (design-media B4). The seconds and
    the resolution are worked out from the bound bytes alone (gt_farm_media.units over the body: never the held
    record); the price is the unit price row's (gt_farm_send.media_price_row, usd_per_unit a second) for the signed
    row's provider and the body's model, times the seconds. No finite price above zero: `price unknown`. Shown in
    the window only: the Touch ID sheet does not carry it."""
    try:
        import gt_farm_media as M
        obj = B.parse_line(body)
        unit, seconds = M.units(obj)
    except Exception:                                     # noqa: BLE001 -- not a media body: no line
        return None
    if not (isinstance(unit, str) and unit.startswith("video-second-")
            and isinstance(seconds, int) and not isinstance(seconds, bool)):
        return None
    head = "VIDEO: %d s at %s" % (seconds, R.name(unit[len("video-second-"):]))
    try:
        import gt_farm_send as FS
        model = obj.get("model")
        price = FS.media_price_row(row.get("provider"), model if isinstance(model, str) else row.get("model"), unit)
        usd = price["usd_per_unit"]
        if not (isinstance(usd, (int, float)) and not isinstance(usd, bool) and 0 < usd < float("inf")):
            usd = None
    except Exception:                                     # noqa: BLE001 -- no price: said, never guessed
        usd = None
    if usd is None or not (seconds * usd < float("inf")):
        return head + ", price unknown"
    return head + ", at most $%.2f" % (seconds * usd)


def approve(pid, ask=input, out=print):
    return _run(lambda q: _approve(pid, q, out), ask, out, "Nothing was approved.")


def window(run_id, ask=input, out=print):
    return _run(lambda q: _window(run_id, q, out), ask, out, "No window was opened.")


def _run(fn, ask, out, nothing):
    def q(prompt):
        try:
            a = ask(prompt).strip()
        except EOFError:
            raise Quit()
        if a == "q":
            raise Quit()
        return a
    try:
        return fn(q)
    except Quit:
        out("Quit. " + nothing)
    except (Refused, B.BrokerError) as e:
        out("Refused: %s. %s" % (R.name(getattr(e, "message", None) or str(e)), nothing))
    return 1


def override_banner(pid, rec, body, say):
    """-> (prompt_prefix, sheet_prefix) for an override request (40-hex id, rec has valid override); else ("", "") or Refused.
    Says the banner lines to `say` and checks the id, record, body and engine."""
    if len(pid) != 40:
        return "", ""
    say("*** ENGINE OVERRIDE: this one request only ***")
    ovr = rec.get("override")
    if not isinstance(ovr, dict):
        raise Refused("the held record is not this override request")
    cls = ovr.get("class")
    if not (isinstance(cls, str) and L.TASK_CLASS.match(cls)):
        raise Refused("the held record is not this override request")
    calibrated = ovr.get("calibrated")
    if not isinstance(calibrated, bool):
        raise Refused("the held record is not this override request")
    if B.override_id(cls, rec["engine"], calibrated, body) != pid:
        raise Refused("the held record is not this override request")
    signed_row(rec["engine"])
    sampled = ovr.get("sampled", False)
    if not isinstance(sampled, bool):
        raise Refused("the held record is not this override request")
    dart = ovr.get("dart")
    if sampled:
        say("Class %s. DART picks this class by sampling and has no single pick, so a named engine is always held" % cls)
    elif dart is None:
        say("Class %s. DART had no engine for this class" % cls)
    else:
        row = next((r for r in signed_rows() if r.get("name") == dart), None)
        if not (isinstance(dart, str) and B._NAME.fullmatch(dart) and row is not None):
            dart = "unknown"
        say("Class %s. DART's pick at the time of the request: %s" % (cls, dart))
    cal = "calibrated" if calibrated else "NOT calibrated"
    say("This request names instead: %s   (%s for %s)" % (R.name(rec["engine"]), cal, cls))
    say("Approve only if you asked for this engine. Nothing is saved; the next request goes back to DART.")
    return ("ENGINE OVERRIDE (class %s, %s): " % (cls, cal), "ENGINE OVERRIDE, class %s, %s: " % (cls, cal))


def _stored(name):
    try:
        with open(B.config_path(), encoding="utf-8") as fh:
            value = json.load(fh).get(name)
        number = float(str(value).strip().lstrip("$"))
    except (OSError, ValueError, AttributeError, TypeError, RecursionError):
        return None
    return number if 0 <= number < float("inf") else None


def settings_set(name, value):
    script = os.path.join(L.core_dir() or "", "gt_settings.py")
    if not os.path.isfile(script):
        return False
    try:
        result = subprocess.call([sys.executable, "-B", script, "set", name, str(value)])
    except (OSError, ValueError):
        return False
    return result == 0 and _stored(name) == float(str(value))


def _usd(value, whole=False):
    return "$%d" % value if whole and float(value).is_integer() else "$%.2f" % value


def _media_ask(pid, rec, ask, say, prompt_prefix, sheet_prefix, check, fields, shown):
    media = rec["media_cap"]
    spent = float(media["spent_today"])
    job = float(media["job_max"])
    cap = float(media["cap"])
    need = max(1, int(math.ceil(spent + job)))
    if need > MEDIA_LIMIT_MAX:
        raise Refused("the held record's media amounts are out of range")

    say("This job would pass today's media limit. Spent today %s, this job at most %s, limit %s."
        % (_usd(spent), _usd(job), _usd(cap, True)))

    while True:
        answer = ask(prompt_prefix +
                     "Raise the limit to $%d and go on? (y/n) [y = gt_settings.py set %s %d, with its own "
                     "confirmation, then approve with %s; n = decline; a higher whole number of dollars changes "
                     "the number; q = quit]: " % (need, B.MEDIA_CAP_SETTING, need, check)).lower()
        if answer in ("y", "yes"):
            break
        if answer in ("n", "no"):
            try:
                authority({"action": "farm_send_decide",
                           "fields": dict(fields, decision="decline"),
                           "preview": _fit("DECLINED: " + MEDIA_DECLINED),
                           "message": MEDIA_DECLINED, "tty": True})
            except Refused:
                pass
            B.pending_drop(pid)
            say("Declined: %s. The held request was dropped, nothing was sent and the limit is unchanged."
                % MEDIA_DECLINED)
            return 0
        if _DOLLARS.match(answer):
            value = int(answer.lstrip("$"))
            if value < need:
                say("$%d is not enough for this job: the limit must be at least $%d." % (value, need))
            else:
                need = value

    current = _stored(B.MEDIA_CAP_SETTING)
    if current is not None and current >= need:
        say("The media limit is already %s; it is not changed." % _usd(current, True))
    elif not settings_set(B.MEDIA_CAP_SETTING, str(need)):
        say("The media limit was not changed (gt_settings.py set %s %d did not go through), so nothing was "
            "approved. The request stays held." % (B.MEDIA_CAP_SETTING, need))
        return 1
    else:
        say("The media limit is now $%d." % need)

    result = authority({"action": "farm_send_decide", "fields": fields,
                        "preview": _fit(sheet_prefix + "media limit $%d, then: %s" % (need, shown)),
                        "tty": True})
    left = int(result.get("expires_at") or 0) - int(time.time()) \
        if isinstance(result.get("expires_at"), int) else 0
    say("Approved: the session may send this job once%s; it must ask the same question again."
        % (", within %d s" % left if left > 0 else ""))
    return 0


def _approve(pid, ask, say):
    try:
        rec, body = B.pending_get(pid)
    except B.BrokerError as e:
        raise Refused("no held request %s: %s" % (pid, e.message))
    prompt_prefix, sheet_prefix = override_banner(pid, rec, body, say)
    row = signed_row(rec["engine"])
    host, model = B.host_of(row["base_url"]), row["model"]
    sha = hashlib.sha256(body).hexdigest()
    import gt_farm_agent_ops as OPS
    run = OPS.descriptor(body)      # a hosted agent run's descriptor (None for any chat body); it has messages too,
    view = None if run is not None else readable(body)      # so it is asked first
    alt = None
    if view is not None:            # the retry form (max_output_tokens for max_tokens, no text changed) of these bytes
        import gt_farm_send as FS
        alt = B._swapped_bytes(FS, body)
    say("gt hosted send approval, request %s" % pid)
    say("Approve only the request id that your own Console panel or session reported: an approval answers that "
        "request alone, and the same words can be held under another id by another asker.")
    say("Engine %s: host %s, model %s (from the signed farm manifest)" % (R.name(rec["engine"]), R.name(host),
                                                                       R.name(model)))
    say("Pages it was built from (the held record's list): %s" % (", ".join(R.name(p) for p in rec["pages"])
                                                                  or "(none)"))
    say("%s: %d bytes, sha256 %s" % ("Body" if run is None else "Run descriptor (names and hashes, not file contents)",
                                     len(body), sha))
    vline = video_line(body, row) if run is None else None
    if vline:
        say(vline)
    if run is not None:
        terms = run_terms(run)
        say("This approves ONE hosted agent run: %s. Its files, first messages and caps (the run sends no other "
            "file):" % terms)
        view = agent_view(run) + [
            "File contents are NOT shown in this window: only each file's name, size and hash. The run sends a "
            "file's contents to %s as the model reads it; approve only files you know." % R.name(rec["engine"])]
    elif view is None:
        say("This body is shown as its exact bytes (it is not the broker's plain serialisation):")
        view = R.render(body)
    else:
        say("The body, field by field (exactly these bytes; `r` shows them as sent):")
    for ln in view:
        say(ln)
    check = check_words()
    if B._waits_on_cap(rec):
        fields = {"pending_id": pid, "engine": rec["engine"], "host": host, "model": model,
                  "body_sha256": sha, "nbytes": len(body), "decision": "approve"}
        if alt is not None:
            fields["body_alt_sha256"] = hashlib.sha256(alt).hexdigest()
        return _media_ask(pid, rec, ask, say, prompt_prefix, sheet_prefix, check, fields, preview(body))
    while True:
        if run is not None:
            question = ("Approve ONE hosted agent run on %s: %s? File contents are NOT shown here."
                        % (R.name(rec["engine"]), terms))
        else:
            question = "Approve sending exactly %d bytes to %s once?" % (len(body), R.name(rec["engine"]))
        a = ask(prompt_prefix + "%s [a = approve with %s, d = decline, r = show the exact bytes, q = quit]: " % (question, check))
        if a == "r":
            for ln in R.render(body):
                say(ln)
        elif a == "d":
            B.pending_drop(pid)
            say("Declined: the held request was dropped and nothing was sent.")
            return 0
        elif a == "a":
            break
    fields = {"pending_id": pid, "engine": rec["engine"], "host": host, "model": model, "body_sha256": sha,
              "nbytes": len(body), "decision": "approve"}
    if alt is not None:
        fields["body_alt_sha256"] = hashlib.sha256(alt).hexdigest()
    shown = preview(body) if run is None else _fit("ONE agent run: %s (contents not shown) | task: %s" % (
        terms, " | ".join(ln.strip() for m in run["messages"] if m["role"] == "user"
                          for ln in m["content"].splitlines() if ln.strip()) or "(empty)"))
    if sheet_prefix:
        shown = _fit(sheet_prefix + shown)
    res = authority({"action": "farm_send_decide", "fields": fields, "preview": shown, "tty": True})
    left = int(res.get("expires_at") or 0) - int(time.time()) if isinstance(res.get("expires_at"), int) else 0
    within = ", within %d s" % left if left > 0 else ""
    if run is not None:
        say("Approved: the session may start this ONE agent run once%s (%s); it must ask the same question again."
            % (within, terms))
    else:
        say("Approved: the session may send exactly these bytes once%s; it must ask the same question again."
            % within)
    return 0


def _window(run_id, ask, say):
    rows = signed_rows()
    say("gt hosted send window, run %s. Signed hosted engines:" % run_id)
    for r in rows:
        say("  %s: host %s, model %s" % (R.name(r["name"]), R.name(B.host_of(r["base_url"])), R.name(r["model"])))
    row = signed_row(ask("Engine for the window (its name): "))
    fields = {"engine": row["name"], "host": B.host_of(row["base_url"]), "model": row["model"]}
    own = window_defaults(row["name"])                    # the owner's table, never anything a session passes
    for key, word in (("minutes", "Minutes"), ("budget", "Budget in bytes")):
        d = own.get(key)
        a = ask("%s [Enter = %s]: " % (word, "%d, this engine's default" % d if d else "the default"))
        if a:
            if not re.match(r"\A[1-9][0-9]{0,8}\Z", a):
                raise Refused("%s must be a whole number" % key)
            fields[key] = int(a)
        elif d:
            fields[key] = int(d)
    if ask("Open a window to %s (session-written text goes to it with no per-send approval) with %s? [y/N]: "
           % (R.name(row["name"]), check_words())) != "y":
        raise Quit()
    res = authority({"action": "farm_window_open", "fields": fields, "tty": True})
    say("Window %s open to %s until %s UTC, budget %s bytes." % (
        R.name(res.get("window_id")), R.name(res.get("engine")),
        time.strftime("%Y-%m-%d %H:%M", time.gmtime(res["ends_at"])) if isinstance(res.get("ends_at"), int) else "?",
        R.name(res.get("budget"))))
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 2 or argv[0] not in SUBCOMMANDS or not ID_RE.match(argv[1]):
        print(USAGE, file=sys.stderr)
        return 2
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print("gt_farm_approve.py runs only at a person's own terminal (stdin and stdout a terminal)", file=sys.stderr)
        return 1
    return (approve if argv[0] == "approve" else window)(argv[1])


if __name__ == "__main__":
    sys.exit(main())
