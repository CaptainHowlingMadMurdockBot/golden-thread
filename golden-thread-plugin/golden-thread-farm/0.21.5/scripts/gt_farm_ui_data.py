#!/usr/bin/env python3
"""gt_farm_ui_data.py -- the data of gt_ui's Farming page (gt-farm, gt 0.23.0).

    gt_farm_ui_data.py [--change-settings JSON] [--wizard]
                                  # prints ONE JSON object; gt_ui runs it for GET /api/page/farm

The page is gt-farm's own (templates/ui/pages/farm.json and farm.html); gt_ui runs this script with a clean
environment, HOME pinned and a 30 s limit, and cleans what it prints again before it leaves the server.

WHAT IT READS, AND ONLY READS. The settings (vault-config.json), the service table, the last engines check
(engines-check.json: what `gt_farm_send.py engines status` reads), the Hugging Face scan cache, the calibration
records (vault and cache), the farm ladder table, the savings ledger, the reset marker gt-usage keeps (through gt_usage.window, read only) and the first-party host list (for the "Add an
engine" wizard's block; whether that wizard is wired comes from --wizard, passed by gt_ui). It contacts no engine,
opens no socket, starts no process and writes no file: the reachability shown is the last check's, with its age, and
the page says how to check again. The whole gather runs under BUDGET_S; past it the page gets a plain "took too long".

WHAT NEVER LEAVES. No key: a key file is never opened, its path is never printed (an engine says only whether
it uses a key file or the secret store), no base URL is printed, and every string goes through the credential
scanner (gt core's gt_secret_shapes, else a small fallback) before it is printed.

WHAT EACH FIGURE CLAIMS. The savings figures carry the farm ledger's own word for them: a count gt made itself
(packets, failed attempts) is `self-verified`; a token total is `self-verified` only when every line was
`measured` from the engine's usage field, else `unverified`; money (avoided at the reference rates, or spent at
the price table's rate) and the net after Claude's overhead (an estimate from sizes) are `unverified`.
"""
import contextlib
import io
import json
import os
import re
import sys
import threading
import time
if os.path.dirname(os.path.abspath(__file__)) not in sys.path:   # a library load by path finds gt_farm_env
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gt_farm_env  # noqa: E402 -- standard library only; first, before any other farm, core or gateway module
gt_farm_env.enter(__name__)  # a farm program closes its environment here (design 28 move 8); imported: no-op

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
VERSION = os.path.basename(os.path.dirname(HERE))

BUDGET_S = 10.0
LAST_JOBS_S = 2.0
DAYS = 7                                # the default window (0.23.0); a reset in gt-usage moves its start
STALE_MIN = 30.0
FIRST_VALUES = ("off", "suggest", "yes")
SETTING_KEYS = ("farm_first", "farm_ladder", "pipeline_engine")
SETTING_WORDS = {
    "farm_first": {
        "label": "Use my own engines first",
        "values": {"off": "Never: gt does not offer or use your engines.",
                   "suggest": "Suggest: gt shows what your engines could take and the command; nothing starts by itself.",
                   "yes": "Yes: gt hands routine work to your tested engines without asking; Claude is the fallback."}},
    "farm_ladder": {
        "label": "Try the cheapest engine first, then climb",
        "values": {"off": "Off: the ladder does not run.",
                   "on": "On: work starts on your cheapest engine and moves up only when its check fails."}},
    "pipeline_engine": {
        "label": "Let a local engine do note-filing steps",
        "values": {"off": "Off: Claude does every note-filing step.",
                   "on": "On: a big local engine may do the simpler note-filing steps."}},
}
VERDICT_WORDS = {"can-take": "can take it", "review-only": "only with Claude checking every result",
                 "not-suitable": "not suitable", "unscored": "not scored"}
GAP_WORDS = {
    "services": "No engine is set up yet: gt has no list of your engines (the service table).",
    "farm_ladder": "The ladder is off, so work is not tried on your engines first.",
    "pipeline_engine": "Note-filing steps do not use a local engine (optional).",
    "ladder_table": "Your vault has no ladder table, so most work starts above your own engines.",
    "calibration": "No engine has been tested yet, and an untested engine gets no automatic work.",
}

_FALLBACK = (re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_-]{16,}"), re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),
             re.compile(r"\bAKIA[0-9A-Z]{16}\b"), re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/-]{16,}"),
             re.compile(r"(?i)\b(?:api[_-]?key|token|secret|password)\s*[=:]\s*\S{8,}"),
             re.compile(r"\b[A-Za-z0-9_-]{40,}\b"))
HIDDEN = "[hidden: this looked like a credential]"
_URL_PARTS = (re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/\s@\"'<>]+@"), re.compile(r"(?i)\?[^\s#\"'<>]*"))


def _scanner():
    try:
        import gt_farm_calibration as cal
        mod = cal.core_module("gt_secret_shapes")
        return mod.secret_findings if mod is not None else None
    except Exception:                                   # noqa: BLE001 -- the fallback stands
        return None


_FINDINGS = None


def scrub(s, cap=600):
    """A string safe to print: capped, URL credentials and queries gone, credential-shaped text replaced."""
    global _FINDINGS
    s = str(s if s is not None else "")[:cap]
    s = _URL_PARTS[0].sub(r"\1[hidden]@", s)
    if "://" in s:
        s = _URL_PARTS[1].sub("?[hidden]", s)
    if _FINDINGS is None:
        _FINDINGS = _scanner() or False
    if _FINDINGS and _FINDINGS(s):
        return HIDDEN
    if any(rx.search(s) for rx in _FALLBACK):
        return HIDDEN
    return s


def scrub_tree(obj, depth=0):
    if depth > 10:
        return None
    if isinstance(obj, dict):
        return {str(k)[:64]: scrub_tree(v, depth + 1) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [scrub_tree(v, depth + 1) for v in obj]
    if isinstance(obj, str):
        return scrub(obj)
    if obj is None or isinstance(obj, (bool, int, float)):
        return obj
    return scrub(obj)


def _q(path):
    return '"%s"' % path if " " in str(path) else str(path)


def _config():
    try:
        with open(os.path.join(os.path.expanduser("~"), ".claude", "vault-config.json"), encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _core_scripts():
    try:
        import gt_farm_calibration as cal
        return cal.core_scripts()
    except Exception:                                   # noqa: BLE001
        return None


PARAMS = {"change_settings": "", "wizard": False}     # the page parameters gt_ui passes as arguments (main)


def change_route_keys():
    """The settings gt_ui's presence-gated change route takes (gt_ui.CHANGE_SETTINGS), as gt_ui passes them to
    this script in --change-settings. Without that list (an older gt_ui, or the script run by hand) nothing
    is offered through the route: every setting is a command to copy. The server stays the authority: a key it
    does not take is refused there whatever this says."""
    raw = PARAMS.get("change_settings") or ""
    try:
        d = json.loads(raw) if raw else {}
        table = d.get("settings") if isinstance(d, dict) else None
    except ValueError:
        table = None
    if not isinstance(table, dict):
        return []
    return sorted(str(k) for k in table if isinstance(k, str))


def settings_view(cfg, route_keys, settings_tool):
    out = {}
    for key in SETTING_KEYS:
        words = SETTING_WORDS[key]
        values = list(words["values"])
        raw = str(cfg.get(key) or "").strip().lower()
        default = "suggest" if key == "farm_first" else "off"
        value = raw if raw in values else default
        out[key] = {"name": key, "value": value, "set": key in cfg, "label": words["label"], "values": values,
                    "words": dict(words["values"]), "change": "route" if key in route_keys else "command",
                    "command_template": "python3 %s set %s {value}" % (_q(settings_tool), key)}
    return out


def _engines(vault):
    """-> ([engine dict], note). The service table's rows, local and hosted, each from the table only."""
    import gt_farm_send as fs
    path = fs.services_path(None, vault)
    if not path or not os.path.isfile(path):
        return [], "no service table"
    try:
        rows = fs.parse_services(path)
    except SystemExit:
        return [], "the service table could not be read"
    out = []
    for r in rows:
        try:
            e = fs.engine_from_row(r)
        except SystemExit:
            continue
        e["hf_repo"] = (r.get("hf_repo") or "").strip()
        e["hf_override"] = (r.get("hf_override") or "").strip().lower()
        q = (r.get("quality") or "").strip().lower()    # optional column, the owner's word: low | mid | high
        e["quality"] = q if q in ("low", "mid", "high") else ""
        out.append(e)
    return out, ""


def _reach(name, status_rows, local):
    r = status_rows.get(name)
    if r is None:
        return {"state": "not checked", "words": "Not checked from this computer yet." if local else
                "Hosted engines are checked when you ask (Check my engines).", "checked_at": None}
    st = r.get("state") or "unknown"
    words = {"available": "Answering", "unavailable": "Not answering", "refused": "Refused the login",
             "mismatched": "Answering, but with a different model than the table names",
             "stale": "Last check is old (was %s)" % (r.get("last_state") or "unknown")}.get(st, st)
    return {"state": st, "words": words, "checked_at": r.get("checked_at"),
            "down_day": r.get("down_day"), "down_week": r.get("down_week")}


def _scan(e):
    try:
        import gt_farm_hfscan as HF
        v = HF.verdict(e)                               # the same answer the send path and the engines table give
    except Exception:                                   # noqa: BLE001
        return {"state": "unknown", "words": "The scan record could not be read.", "ok": False}
    st = v["state"]
    words = {HF.FIRST_PARTY: "%s: %s's own model on its listed host" % (HF.PROVENANCE_WORDS, v["maker"]),
             "clean": "Hugging Face scan: clean", "issues": "Hugging Face scan found issues",
             "unscanned": "Hugging Face has not scanned it", "not-found": "Not found on Hugging Face",
             "error": "The scan could not be read", "no-repo": "No Hugging Face source named",
             "no-scan": "Not scanned yet"}.get(st, st)
    if v["override"] and e.get("local"):
        words += " (owner override)"
    return {"state": st, "words": words, "ok": v["ok"]}


def _records(vault):
    import gt_farm_calibration as cal
    recs = []
    try:
        recs += [(r, "vault") for r in cal.vault_records(vault)]
    except Exception:                                   # noqa: BLE001
        pass
    try:
        recs += [(r, "cache") for r in cal.cache_load()["models"].values() if isinstance(r, dict)]
    except Exception:                                   # noqa: BLE001
        pass
    return recs


def _shipped_view(name, model, local, vault):
    """-> the console's calibration view from the data shipped with gt, or None. A hosted row asks by its model; a
    local row only by what the engine check found it serving. A shipped can-take shows as review-only."""
    try:
        import gt_farm_shipped
        row_model, quant = model, None
        if local:
            import gt_farm_engines_check as ec
            with open(ec.cache_path(), encoding="utf-8") as fh:
                got = ((json.load(fh).get("engines") or {}).get(name) or {}).get("shipped")
            if not isinstance(got, dict) or not got.get("model"):
                return None
            model, quant = got["model"], got.get("quant")
        if not model:
            return None
        found = gt_farm_shipped.lookup(model, quant, vault)
        if not found:
            return None
        try:
            labels = __import__("gt_farm_probes").LABELS
        except Exception:                               # noqa: BLE001
            labels = {}
        verdicts = []
        for k, v in sorted(found["kinds"].items()):
            verdict = "review-only" if v.get("verdict") == "can-take" else v.get("verdict") or "unscored"
            verdicts.append({"kind": k, "label": labels.get(k, k), "verdict": verdict, "date": found["date"],
                             "words": "%s (shipped with gt, measured %s)" % (VERDICT_WORDS.get(verdict, verdict),
                                                                           found["date"])})
        return {"state": "shipped", "words": found["why"] + ". Every result is checked.", "date": found["date"],
                "machine": None, "model": row_model, "summary": "", "verdicts": verdicts}
    except Exception:                                   # noqa: BLE001 -- today's "none" answer
        return None


def _calibration(name, model, recs, local=False, vault=None):
    import gt_farm_calibration as cal
    mine = [r for r, _w in recs if r.get("engine") == name]
    if not mine:
        found = _shipped_view(name, model, local, vault)
        if found:
            return found
        return {"state": "none", "words": "Not tested yet: it gets no automatic work.", "date": None,
                "machine": None, "model": None, "verdicts": []}
    rec = sorted(mine, key=lambda r: str(r.get("date") or r.get("at") or ""), reverse=True)[0]
    state = "calibrated"
    why = ""
    if int(rec.get("probe_set") or 0) != int(getattr(cal, "PROBE_SET_VERSION", 0) or 0):
        state, why = "stale", "the practice tasks changed since it was tested"
    if model and rec.get("model_id") and str(rec.get("model_id")) != str(model):
        state, why = "other-model", "the record is for %s; the table now names %s" % (rec.get("model_id"), model)
    try:
        labels = __import__("gt_farm_probes").LABELS
    except Exception:                                   # noqa: BLE001
        labels = {}
    kinds = {}                                          # each task's latest result for this model, from every run
    for r in sorted(mine, key=lambda r: str(r.get("date") or r.get("at") or "")):
        if str(r.get("model_id") or "") == str(rec.get("model_id") or ""):
            kinds.update({k: (v, r.get("date")) for k, v in (r.get("kinds") or {}).items()})
    verdicts = [{"kind": k, "label": labels.get(k, k), "verdict": (v or {}).get("verdict") or "unscored", "date": d,
                 "words": "%s (tested %s)" % (VERDICT_WORDS.get((v or {}).get("verdict") or "unscored",
                                                                (v or {}).get("verdict")), d or "on an unknown date")}
                for k, (v, d) in sorted(kinds.items())]
    words = {"calibrated": "Tested on %s" % rec.get("date"),
             "stale": "Tested on %s, but needs testing again (%s)" % (rec.get("date"), why),
             "other-model": "Tested on %s for another model (%s)" % (rec.get("date"), why)}[state]
    return {"state": state, "words": words, "date": rec.get("date"), "machine": rec.get("machine"),
            "model": rec.get("model_id"), "summary": rec.get("summary") or "", "verdicts": verdicts}


def _used(fs, since):
    """-> {engine: (packets, tokens)} from the farm ledger over the page's window; {} when it cannot be read."""
    out = {}
    try:
        with lines_since(fs, since):
            lines = fs.read_farm_lines(62 if since else DAYS)
        for ev in lines:
            if str(ev.get("status") or "").lower() in ("failed", "rejected", "error"):
                continue
            n, t = out.get(str(ev.get("service")), (0, 0))
            out[str(ev.get("service"))] = (n + 1, t + int(ev.get("prompt_tokens") or 0)
                                           + int(ev.get("completion_tokens") or 0))
    except Exception:                                   # noqa: BLE001
        return {}
    return out


def _tone(label, words, graded, passed):
    """-> the badge colour of one rating, as the task verdicts use them: good, warn, info, muted; "" for a plain fact."""
    if label in ("Context", "Used", "Sends at once"):
        return ""
    if label == "Rate limit":
        return "warn" if words.startswith("paused") else ""
    if label == "Audits of real work":
        return "muted" if not graded else "good" if passed == graded else "warn"
    if words == "not tested" or words.startswith("not measured"):
        return "muted"
    if "STALE" in words or words.startswith(("failed", "not-suitable")):
        return "warn"
    if words.startswith(("qualified", "first-pass")) or words == "autonomous":
        return "good"
    return "info"                                       # probation, leads-only, read-only


def _limits(e):
    """-> [(label, words)]: a hosted engine's live limits (sends at once, a 429 pause); [] for a local engine or on
    any failure. Reads the state files only: no engine is contacted and nothing is written."""
    try:
        if e.get("local"):
            return []
        import gt_farm_broker as FB
        import gt_gateway as GW
        import gt_farm_send as fs
        key = "chatgpt-plan" if e.get("api") == FB.PLAN_API else FB.throttle_key(fs, e)
        limit = FB.account_limit(key)
        left = GW.throttle_paused(key)
        if isinstance(left, (int, float)) and not isinstance(left, bool) and left > 0:
            rate = "paused after too many requests, next try in about %d min" % max(1, int((left + 59) // 60))
        else:
            rate = "no pause now"
        return [("Sends at once", "at most %s" % limit), ("Rate limit", rate)]
    except Exception:                                   # noqa: BLE001
        return []


def _ratings(table, vault, notes):
    """-> {engine: [{label, words}]}: every rating gt holds for it, from the same rows the engines table prints."""
    try:
        import gt_farm_send as fs
        import gt_farm_engines_status as ES
        real, seen = fs.read_farm_lines, {}             # rows_for reads the whole ledger once per engine: read it once
        fs.read_farm_lines = lambda days: seen[days] if days in seen else seen.setdefault(days, real(days))
        try:
            rows = {r["name"]: r for r in ES.rows_for(table, vault)}
        finally:
            fs.read_farm_lines = real
    except Exception as exc:                            # noqa: BLE001
        notes.append("The engine ratings could not be read (%s)." % type(exc).__name__)
        return {}
    used = _used(fs, window_view()["since"])
    out = {}
    for e in table:
        r = rows.get(e["name"]) or {}
        trust = e.get("trust") or "read-only"          # the table's word: working out the effective one probes the engine
        n, tokens = used.get(e["name"], (0, 0))
        ctx, graded = r.get("max_context"), r.get("audits_graded") or 0
        pairs = [("Orchestration", r.get("orchestrate")), ("Bug check", r.get("bugcheck")),
                 ("Context", "{:,} tokens".format(ctx) if isinstance(ctx, int) else "not determined")]
        pairs += list(_limits(e))
        pairs += [
                 ("Audits of real work", "%s of %s passed" % (r.get("audits_passed") or 0, graded) if graded else "none"),
                 ("Security review", (r.get("security_review") or {}).get("text")), ("Trust set in the table", trust),
                 ("Used", "%d packets, %s tokens" % (n, "{:,}".format(tokens)) if n else "not used")]
        rows_out = []
        for k, v in pairs:
            words = "not tested" if v in (None, "", "-", "none") and k != "Audits of real work" else str(v)
            rows_out.append({"label": k, "words": words,
                             "tone": _tone(k, words, graded, r.get("audits_passed") or 0)})
        out[e["name"]] = rows_out
    return out


def _stamp_epoch(at):
    """A recorded stamp (epoch seconds, or a UTC stamp in text) -> epoch seconds, or None when it cannot be read."""
    if at is None or isinstance(at, bool):
        return None
    if isinstance(at, (int, float)):
        return float(at)
    import calendar
    text = str(at).strip()
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return float(calendar.timegm(time.strptime(text, fmt)))
        except ValueError:
            continue
    try:
        from datetime import datetime, timezone
        d = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return d.timestamp()
    except (ValueError, OverflowError):
        return None


def _ping(reach, access, now=None):
    """-> {"state", "words", "at"}: what the checks already on record show about one engine. No call is made here.
    "answered" (words carry the local time): a real call succeeded in the last hour (the access state is "ok" and
    its stamp is within the hour). "reachable": only the model list ping succeeded, so the words are
    "reachable, model not tried". Otherwise "not-checked", in words "not checked"."""
    try:
        now = time.time() if now is None else now
        access = access if isinstance(access, dict) else {}
        reach = reach if isinstance(reach, dict) else {}
        if access.get("state") == "ok":
            at = _stamp_epoch(access.get("at"))
            if at is not None and -60 <= now - at <= 3600:
                return {"state": "answered", "at": access.get("at"),
                        "words": "answered at %s" % time.strftime("%H:%M", time.localtime(at))}
        if reach.get("state") == "available":
            return {"state": "reachable", "words": "reachable, model not tried", "at": None}
    except Exception:                                   # noqa: BLE001
        pass
    return {"state": "not-checked", "words": "not checked", "at": None}


def _cost(e):
    """-> {"band": free | flat | metered | unpriced} by DART's own rule and price row (gt_farm_next), so a page and
    the router say the same; a metered engine adds its price row's in_per_mtok and out_per_mtok. None: not read."""
    try:
        import gt_farm_next as N
        price = None if e.get("local") else N.price_of(e)
        out = {"band": N.band_of(e, price)}
        if out["band"] == "metered":
            out.update(in_per_mtok=float(price["in_per_mtok"]), out_per_mtok=float(price["out_per_mtok"]))
        return out
    except Exception:                                   # noqa: BLE001
        return None


def _bugcheck(name, e):
    try:
        import gt_farm_bugcheck as BC
        data = BC.load()
        kw = {"require_all": bool(e.get("local"))} if hasattr(BC, "SCENARIOS") else {}
        state, _n = BC.standing(name, data=data, sg=BC.sig(e), window=BC.window_for(e), **kw)
        return state
    except Exception:                                   # noqa: BLE001
        return "unknown"


def _usage():
    """gt_usage from gt's hooks folder (where the status line runs it), or None when gt-usage is not installed."""
    path = os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "hooks", "gt_usage.py")
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("gt_usage_for_the_farm_page", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod if hasattr(mod, "window") and hasattr(mod, "reset") else None
    except Exception:                                   # noqa: BLE001
        return None


def window_view():
    """-> {"label", "since", "can_reset"}: the window the figures count over, in words (the last 7 days, or since
    the reset gt-usage's marker holds -- the same marker the status bar reads). `since` is a UTC stamp or None."""
    u = _usage()
    if u is None:
        return {"label": "last %d days" % DAYS, "since": None, "can_reset": False}
    try:
        w = u.window()
        return {"label": w["label"], "since": w["since"].strftime(u.ISO) if w["since"] else None, "can_reset": True}
    except Exception:                                   # noqa: BLE001
        return {"label": "last %d days" % DAYS, "since": None, "can_reset": False}


@contextlib.contextmanager
def lines_since(fs, since):
    """For the length of the block, the farm ledger's reader drops every line stamped before `since` (a UTC stamp),
    so cmd_ledger counts only from a reset. Display only: nothing is written and the ledger is untouched."""
    if not since:
        yield
        return
    real = fs.read_farm_lines
    fs.read_farm_lines = lambda days: [e for e in real(days) if str(e.get("ts", "")) >= since]
    try:
        yield
    finally:
        fs.read_farm_lines = real


def savings_view():
    """The farm ledger over the window (the last DAYS days, or since a reset), each figure labelled as the ledger
    reports it."""
    import gt_farm_send as fs
    win = window_view()
    buf = io.StringIO()
    try:
        with lines_since(fs, win["since"]), contextlib.redirect_stdout(buf):
            fs.cmd_ledger(type("A", (), {"days": 62 if win["since"] else DAYS, "json": True})())
        led = json.loads(buf.getvalue().strip().splitlines()[-1])
    except Exception:                                   # noqa: BLE001
        return {"days": DAYS, "packets": 0, "state": "unknown", "figures": [], "window": win,
                "note": "The farm ledger could not be read."}
    spent = 0.0
    hosted_lines = 0
    try:
        with lines_since(fs, win["since"]):
            window_lines = fs.read_farm_lines(62 if win["since"] else DAYS)
        for ev in window_lines:
            if str(ev.get("status") or "").lower() in ("failed", "rejected", "error"):
                continue
            if "usd_spent" in ev:
                hosted_lines += 1
                spent += float(ev.get("usd_spent") or 0)
    except Exception:                                   # noqa: BLE001
        pass
    n = int(led.get("packets") or 0)
    est = int(led.get("estimated") or 0)
    net = led.get("net") or {}
    tok = int(led.get("prompt_tokens") or 0) + int(led.get("completion_tokens") or 0)
    figs = [
        {"id": "packets", "label": "Tasks done by your engines", "value": "%d" % n, "verification": "self-verified",
         "why": "counted by gt in the farm ledger"},
        {"id": "local_share", "label": "Done on your own computers",
         "value": "%d%%" % round(100.0 * float(led.get("local_share") or 0)), "verification": "self-verified",
         "why": "counted by gt in the farm ledger"},
        {"id": "tokens", "label": "Words handled (tokens)", "value": "{:,}".format(tok),
         "verification": "unverified" if est else "self-verified",
         "why": ("%d of %d tasks were estimated (no usage figure from the engine)" % (est, n)) if est else
                "measured from each engine's own usage figure"},
        {"id": "net_tokens", "label": "Claude tokens saved, after gt's own cost",
         "value": "{:,}".format(int(net.get("net_tokens") or 0)), "verification": "unverified",
         "why": "gt's own cost of each send is estimated from its size"},
        {"id": "usd_avoided", "label": "Cost avoided", "value": "$%.2f" % float(led.get("usd_avoided") or 0),
         "verification": "unverified", "why": "a what-if price, from the reference rates in your service table"},
        {"id": "usd_spent", "label": "Spent on hosted engines", "value": "$%.2f" % spent,
         "verification": "unverified", "why": "at the price table's rate, not your provider's bill"},
        {"id": "failed", "label": "Tries that failed", "value": "%d" % int(led.get("failed_attempts") or 0),
         "verification": "self-verified", "why": "counted by gt in the farm ledger"},
    ]
    note = win["label"][:1].upper() + win["label"][1:] + "."
    if not n:
        note = "Nothing has been handed to an engine (%s)." % win["label"]
    if net.get("without_overhead_figure"):
        note += " %d older tasks have no cost figure and are left out of the net." % net["without_overhead_figure"]
    return {"days": DAYS, "packets": n, "state": led.get("state") or "none", "figures": figs, "note": note,
            "hosted_lines": hosted_lines, "window": win,
            "reset_command": ("python3 %s/gt_farm_usage_reset.py" % _q(HERE)) if win["can_reset"] else ""}


def batches_view(path=None):
    """Evidence from gt_farm_batch.py, grouped by class and engine. Read-only; the log carries no authority."""
    path = path or os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "farm", "batch.jsonl")
    rows = {}
    try:
        lines = open(path, encoding="utf-8").read().splitlines()[-2000:]
    except OSError:
        return {"rows": [], "note": "No batch runs yet. gt_farm_batch.py run ... writes the evidence shown here."}
    for ln in lines:
        try:
            r = json.loads(ln)
        except ValueError:
            continue
        k = (str(r.get("class") or "?"), str(r.get("engine") or "none"))
        a = rows.setdefault(k, {"class": k[0], "engine": k[1], "runs": 0, "items": 0, "parsed": 0, "scored": 0,
                                "match": 0, "seconds": 0.0, "tokens": 0})
        a["runs"] += 1
        a["items"] += int(r.get("items") or 0)
        a["parsed"] += int(r.get("parsed") or 0)
        a["scored"] += int(r.get("scored") or 0)
        a["match"] += int(r.get("match") or 0)
        a["seconds"] += float(r.get("seconds") or 0)
        a["tokens"] += int(r.get("prompt_tokens") or 0) + int(r.get("completion_tokens") or 0)
    out = []
    for a in rows.values():
        a["seconds"] = round(a["seconds"], 1)
        a["agreement"] = round(a["match"] / a["scored"], 2) if a["scored"] else None
        out.append(a)
    out.sort(key=lambda a: (a["class"], a["engine"]))
    return {"rows": out, "note": "Counted by gt from the batch log. Agreement shows only where a truth file was given; "
                                 "a result rests on that many cases, and none of this raises a level by itself."}


def _ladder():
    import gt_farm_send as fs
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            fs.main(["ladder-table", "--json"]) if hasattr(fs, "main") else None
        return json.loads(buf.getvalue().strip().splitlines()[-1]).get("classes") or []
    except (Exception, SystemExit):                     # noqa: BLE001
        return []


def next_view(first, engines, gaps, ladder):
    """-> {headline, lines, steps}: what the next farm run would do, in plain words."""
    steps = [{"id": g["gap"], "words": GAP_WORDS.get(g["gap"], g.get("what") or g["gap"]),
              "command": g.get("fix") or ""} for g in gaps]
    if not engines:
        return {"headline": "Nothing yet: there is no engine set up.",
                "lines": ["Start with Set up below: add an engine on this computer or a hosted one."],
                "steps": steps}
    if first == "off":
        return {"headline": "Nothing runs by itself: \"Use my own engines first\" is off.",
                "lines": ["A send you start yourself still works. Turn the setting to Suggest or Yes to use your "
                          "engines."], "steps": steps}
    ready = [e for e in engines if e["usable"]]
    if not ready:
        return {"headline": "Your engines get no automatic work yet.",
                "lines": ["An engine gets work once it answers, its model has a clean Hugging Face scan and it "
                          "has been tested. The steps below say what is missing."], "steps": steps}
    lines = []
    for e in sorted(ready, key=lambda e: (e["where"] != "local", e["name"])):
        takes = [v["label"] for v in e["calibration"]["verdicts"] if v["verdict"] == "can-take"]
        checked = [v["label"] for v in e["calibration"]["verdicts"] if v["verdict"] == "review-only"]
        part = "%s (%s)" % (e["name"], e["where"])
        if takes:
            part += " takes %s" % ", ".join(takes)
        if checked:
            part += "%s with Claude checking: %s" % ("; and" if takes else " takes", ", ".join(checked))
        lines.append(part + ".")
    if ladder:
        lines.append("Each kind of task goes to your own engines first, best value first, and Claude is the last step.")
    best = sorted(ready, key=lambda e: (e["where"] != "local", e["name"]))[0]
    head = ("The next routine task goes to %s first." % best["name"] if first == "yes" else
            "gt will suggest %s for routine work and show the command; nothing starts by itself." % best["name"])
    return {"headline": head, "lines": lines, "steps": steps}


def provider_cards(first):
    """The hosted path's service cards (wizard-ux-spec F1-hosted) from templates/engine-profiles.json `providers`:
    label, the maker's country, host, model list and what the wizard still asks. `first_party` is the maker from
    the first-party list (`first`) for the preset's host, else "": computed here, never stored in a preset. No address
    field, key or key file is carried."""
    try:
        with open(os.path.join(os.path.dirname(HERE), "templates", "engine-profiles.json"), encoding="utf-8") as fh:
            presets = json.load(fh).get("providers") or {}
    except (OSError, ValueError, AttributeError):
        return []
    makers = {f["host"]: f["maker"] for f in first}
    out = []
    for key, p in (presets.items() if isinstance(presets, dict) else ()):
        if not isinstance(p, dict) or not re.fullmatch(r"[a-z][a-z0-9-]{0,31}", str(key)):
            continue
        host = p.get("host") if isinstance(p.get("host"), str) else ""
        out.append({"key": key, "label": str(p.get("label") or key), "examples": str(p.get("examples") or ""),
                    "country": p.get("country") if isinstance(p.get("country"), str) else "",
                    "host": host, "first_party": makers.get(host, "") if host else "",
                    "models": [m for m in p.get("models") or [] if isinstance(m, str)][:20],
                    "needs": [n for n in p.get("needs") or [] if n in ("base_url", "model", "hf_repo")]})
    return out


def wizard_view(vault, services):
    """The "Add an engine" wizard's block (wizard-ux-spec P2): whether gt_ui wires the wizard (--wizard, passed
    only by a gt_ui that runs gt_farm_wizard.py through its change route), where the table is, and the first-party
    list with its source for the hosted branch (a first-party service is never sent to Hugging Face: K7). Files
    only: detection runs through the wizard's own read-only test route, never here."""
    rel = ""
    if vault and services:
        try:
            rv, rp = os.path.realpath(vault), os.path.realpath(services)
            if os.path.commonpath([rv, rp]) == rv:
                rel = os.path.relpath(rp, rv).replace(os.sep, "/")
        except ValueError:
            rel = ""
    first = []
    source = "shipped"
    try:
        import gt_farm_hfscan as HF
        hosts = HF.first_party_hosts()                  # the configured vault's list, else the shipped one
        if HF.vault_first_party_file():
            source = "vault"
        first = [{"host": h, "maker": m} for h, m in sorted(hosts.items(), key=lambda hm: (hm[1].lower(), hm[0]))
                 if m]
    except Exception:                                   # noqa: BLE001
        first = []
    return {"wired": bool(PARAMS.get("wizard")), "table": rel, "table_set": bool(services),
            "first_party": first, "first_party_source": source, "providers": provider_cards(first),
            "override_words":("A model with no Hugging Face page is used only with the owner's override: set "
                               "hf_override to yes on its row yourself, in a text editor or a terminal. This page "
                               "never sets it.")}


def _gaps(vault):
    try:
        import gt_farm_setup as SU
        return SU.gaps(vault)
    except (Exception, SystemExit):                     # noqa: BLE001
        return []


def _recent_records(JR, root, notes, budget=LAST_JOBS_S, clock=time.monotonic):
    started = clock()
    try:
        names = os.listdir(root)
    except FileNotFoundError:
        return []
    if budget <= 0:
        notes.append("Only the newest farm job records were read.")
        return []
    records = []
    for name in sorted(names, reverse=True):
        if clock() - started >= budget:
            notes.append("Only the newest farm job records were read.")
            break
        try:
            record = JR.read(root, name)
        except Exception:                               # noqa: BLE001
            continue
        if not isinstance(record, dict) or record.get("state") != "finished":
            continue
        ended = record.get("ended")
        if (type(ended) not in (int, float) or
                (type(ended) is float and not __import__("math").isfinite(ended))):
            continue
        records.append(record)
    return sorted(records, key=lambda record: record["ended"], reverse=True)


def _last_jobs(notes):
    """-> {engine name: {"last_job": {"at": float, "outcome": str, "dart": bool},
           "last_done_at": float or None}} from the farm job records."""
    root = os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "farm", "jobs")
    try:
        import gt_farm_jobrecord as JR
        records = _recent_records(JR, root, notes)
    except Exception:                                   # noqa: BLE001
        notes.append("The farm job records could not be read.")
        return {}
    out = {}
    for rec in records:
        if rec.get("state") != "finished":
            continue
        ended = rec.get("ended")
        if type(ended) not in (int, float) or (type(ended) is float and not __import__("math").isfinite(ended)):
            continue
        engine = rec.get("engine")
        if not isinstance(engine, str) or not engine:
            continue
        outcome = rec.get("outcome")
        if not isinstance(outcome, str):
            continue
        entry = out.setdefault(engine, {})
        # last_job: newest by ended
        if "last_job" not in entry or ended > entry["last_job"]["at"]:
            entry["last_job"] = {"at": ended, "outcome": outcome,
                                 "dart": bool(rec.get("parent") and isinstance(rec.get("parent"), str))}
        # last_done_at: newest ended with outcome "done"
        if outcome == "done":
            entry["last_done_at"] = max(entry.get("last_done_at", ended), ended)
    # ensure last_done_at is None when no done record
    for engine in out:
        if "last_done_at" not in out[engine]:
            out[engine]["last_done_at"] = None
    return out


def _access(table, notes):
    """-> {name: {"state", "words", "at"}, or None when it could not be read}: whether a build job can reach each
    engine right now, from gt_farm_access (the LOTR routes, the gateway state and the audit log). One call for the whole table; the
    base_url and account it needs are passed on and never kept in the page's own rows."""
    base = os.path.join(os.path.expanduser("~"), ".claude", "golden-thread")
    try:
        import gt_farm_access as AC
        import gt_farm_send as fs
        rows = [{"name": e.get("name"), "base_url": e.get("base_url"), "local": bool(e.get("local")),
                 "account": e.get("account"), "service": fs.breaker_key(e)} for e in table]
        states = AC.states(rows, base)
    except (Exception, SystemExit):                     # noqa: BLE001
        notes.append("The engine access state could not be read.")
        return {str(e.get("name")): None for e in table}
    out = {}
    for e in table:
        name = str(e.get("name"))
        got = states.get(name) if isinstance(states, dict) else None
        out[name] = ({"state": got.get("state"), "words": got.get("words"), "at": got.get("at")}
                     if isinstance(got, dict) else None)
    return out


def _lotr_route(e, acc):
    """-> the access entry the page shows for engine row `e`, given `acc`, its entry from _access. A row that sends
    through LOTR needs its connection in LOTR's own registry (gt_farm_hfscan.lotr_entry, what the send reads: no
    registry, an unreadable one or no such connection are all None). A hosted row needs the route window's list, so
    an access state that could not be read (`acc` is None) is no route either; and since the window wrote only its
    list, the registry must still hold the connection it uses, for this row's address, as the send checks for each
    job (gt_farm_lotr_serve.connection_now). Otherwise `acc` stands with its own words: a closed window, a refused
    login and an engine not tried recently each say what they are."""
    unread = {"state": "unknown", "words": "access could not be read", "at": None}
    try:
        import gt_farm_hfscan as HF
        lotr = HF.is_lotr(e)
    except Exception:                                   # noqa: BLE001 -- unreadable: no route
        lotr = e.get("transport") == "lotr"
    if e.get("local"):
        return acc or unread
    if acc is None:
        return {"state": "down", "words": "no LOTR route is confirmed: access could not be read", "at": None}

    try:
        import gt_farm_access as AC
        import gt_farm_lotr_serve as SV
        connection = SV.connection_now(e)
        same = connection is not None and AC.window_uses(
            os.path.join(os.path.expanduser("~"), ".claude", "golden-thread"), e.get("name"),
            SV.connection_mark(connection))
    except (Exception, SystemExit):                     # noqa: BLE001 -- unreadable: no route
        connection = same = None

    if connection is None:
        return {"state": "down", "words": "no LOTR route: LOTR's list has no one usable connection for this engine's "
                                          "address (none, two that share it, or the ChatGPT plan setting is off)",
                "at": None}
    if not same:
        return {"state": "down", "words": "no LOTR route: the route window uses another connection for this engine",
                "at": None}
    return acc


def collect():
    """-> the page's data. Files only; never raises for a missing part (each part says what it could not read)."""
    notes = []
    cfg = _config()
    core = _core_scripts()
    settings_tool = os.path.join(core, "gt_settings.py") if core else "~/.claude/golden-thread/hooks/gt_settings.py"
    route_keys = change_route_keys()
    settings = settings_view(cfg, route_keys, settings_tool)
    first = settings["farm_first"]["value"]
    import gt_farm_send as fs
    vault = fs.vault_path(None)
    try:
        table, why = _engines(vault)
    except Exception as exc:                            # noqa: BLE001
        table, why = [], "the service table could not be read (%s)" % type(exc).__name__
    if why and why != "no service table":
        notes.append(why)
    try:
        import gt_farm_engines_check as EC
        status_rows = {r["name"]: r for r in EC.status(STALE_MIN)}
    except Exception:                                   # noqa: BLE001
        status_rows = {}
        notes.append("The last engines check could not be read.")
    recs = _records(vault)
    ratings = _ratings(table, vault, notes)
    access = _access(table, notes)
    last_jobs = _last_jobs(notes)
    engines = []
    for e in table:
        local = bool(e.get("local"))
        cal_view = _calibration(e["name"], e.get("model"), recs, local=local, vault=vault)
        reach = _reach(e["name"], status_rows, local)
        scan = _scan(e)
        bug = _bugcheck(e["name"], e)
        # routine work needs all four: a test on record for this model, a clean scan, an answer at the last check,
        # and a build job that can reach it (the access state is not "down"; see _lotr_route and gt_farm_access)
        acc = _lotr_route(e, access.get(str(e["name"])))
        usable = (cal_view["state"] in ("calibrated", "shipped") and scan["ok"] and reach["state"] == "available"
                  and acc.get("state") != "down")
        key = "none"
        if e.get("key_file"):
            key = "key file"
        elif e.get("transport") == getattr(fs, "LOTR_TRANSPORT", "lotr"):
            key = "secret store"
        lj = last_jobs.get(e["name"], {})
        engines.append({"name": e["name"], "where": "local" if local else "hosted", "model": e.get("model") or "",
                        "provider": e.get("provider") or "", "trust": e.get("trust"),
                        "transport": e.get("transport"), "reach": reach, "scan": scan, "calibration": cal_view,
                        "bugcheck": bug, "usable": bool(usable), "key": key, "ratings": ratings.get(e["name"], []),
                        "status": _ping(reach, acc),
                        "cost": _cost(e), "quality": e.get("quality") or "",
                        "access": acc,
                        "last_job": lj.get("last_job"), "last_done_at": lj.get("last_done_at")})
    gaps = _gaps(vault)
    ladder = _ladder()
    farm = _q(HERE)
    commands = {
        "add_local": "python3 %s/gt_farm_engine.py install {name} --model /path/to/model.gguf --port {port}" % farm,
        "add_hosted": ("python3 %s/gt_farm_hosted_setup.py --vault %s --services %s --name {name} --model {model} "
                       "--dry-run" % (farm, _q(vault or "VAULT"), _q(fs.services_path(None, vault) or "SERVICES.md"))),
        "scan": "python3 %s/gt_farm_hfscan.py {name} --vault %s --refresh" % (farm, _q(vault or "VAULT")),
        "check": "python3 %s/gt_farm_send.py engines status --refresh" % farm,
        "calibrate": "python3 %s/gt_farm_calibrate.py {name} --dry-run" % farm,
        "setup_check": "python3 %s/gt_farm_send.py setup --check" % farm,
    }
    out = {
        "proposable": proposable(settings, engines, commands),
        "page": "farm", "version": VERSION, "generated": time.strftime("%Y-%m-%d %H:%M:%S"), "state": "ok",
        "settings": settings, "claude_requests": cfg.get("ui_claude_requests", "on") == "on",
        "change_route_keys": route_keys,
        "engines": engines,
        "calibration": {"engines_calibrated": sum(1 for e in engines if e["calibration"]["state"] == "calibrated"),
                        "records": len(recs)},
        "savings": savings_view(),
        "batches": batches_view(),
        "next": next_view(first, engines, gaps, ladder),
        "wizard": wizard_view(vault, fs.services_path(None, vault)),
        "setup": {
            "commands": commands,
            "hf_rule": ("The model must come from Hugging Face (huggingface.co), and its page there must show a "
                        "clean security scan. gt checks the scan and does not use a model without one."),
            "secret_store": ("A hosted engine needs a key. This page never asks for it and never shows it: the "
                             "setup command asks for it at its own hidden prompt in your terminal and keeps it in "
                             "the LOTR secret store under the name llm-key-NAME."),
            "farm_scripts": HERE},
        "notes": notes,
    }
    return scrub_tree(out)


# What the page's "Ask Claude to do this" may send (gt_ui saves only a request the page was shown). The page
# fills {name}, {port} and {model} from what the person typed; gt_ui checks each against its own shapes.
ASK_WORDS = {
    "check": "check whether my farm engines are answering",
    "calibrate": "test (calibrate) the farm engine {name}",
    "add-local": "add a local farm engine named {name} on port {port} (model from Hugging Face with a clean scan)",
    "add-other": ("add a farm engine named {name} on another computer I own (model from Hugging Face with a clean "
                  "scan)"),
    "add-hosted": ("add a hosted farm engine named {name} for model {model}; the key goes into the secret store as "
                   "llm-key-{name} at its own prompt, never through this page"),
    "pick-model": "help me pick a model from Hugging Face with a clean security scan for my farm",
}


def proposable(settings, engines, commands):
    """-> [{"kind": "farm-setup", "payload": {goal, summary, command}, "fields"?}] in the page's own words."""
    def one(goal, summary, command, fields=None):
        e = {"kind": "farm-setup", "payload": {"goal": goal, "summary": summary, "command": command}}
        if fields:
            e["fields"] = fields
        return e
    out = []
    for key, s in sorted(settings.items()):
        for v in s["values"]:
            out.append(one("setting", "set %s to %s" % (key, v), s["command_template"].replace("{value}", v)))
    out.append(one("check", ASK_WORDS["check"], commands["check"]))
    for e in engines:
        out.append(one("calibrate", ASK_WORDS["calibrate"].replace("{name}", e["name"]),
                       commands["calibrate"].replace("{name}", e["name"])))
    out.append(one("add-local", ASK_WORDS["add-local"], commands["add_local"], {"name": "name", "port": "port"}))
    out.append(one("add-other", ASK_WORDS["add-other"], commands["add_local"], {"name": "name", "port": "port"}))
    out.append(one("add-hosted", ASK_WORDS["add-hosted"], commands["add_hosted"], {"name": "name", "model": "model"}))
    out.append(one("pick-model", ASK_WORDS["pick-model"], ""))
    return out


def with_budget(fn, seconds=BUDGET_S):
    """Run fn() on a thread; past `seconds` return a plain refusal instead of waiting (the thread is abandoned
    and dies with the process)."""
    box = {}

    def work():
        try:
            box["out"] = fn()
        except BaseException as exc:                    # noqa: BLE001 -- the page gets a reason, not a trace
            box["err"] = type(exc).__name__
    t = threading.Thread(target=work, daemon=True)
    t.start()
    t.join(seconds)
    if t.is_alive():
        return {"page": "farm", "state": "unknown",
                "error": "Reading the farm status took too long (over %g s). Try again in a moment." % seconds}
    if "err" in box:
        return {"page": "farm", "state": "unknown", "error": "The farm status could not be read (%s)." % box["err"]}
    return box["out"]


def main(argv=None):
    """--change-settings JSON (the settings gt_ui's change route takes) and --wizard (gt_ui wires the wizard): page
    parameters, never the environment (design 28 P2a). An unknown argument is ignored, so an older or newer gt_ui
    still gets a page."""
    args = list(sys.argv[1:] if argv is None else argv)
    if "--change-settings" in args:
        i = args.index("--change-settings")
        PARAMS["change_settings"] = args[i + 1] if i + 1 < len(args) else ""
    PARAMS["wizard"] = "--wizard" in args
    out = with_budget(collect)
    sys.stdout.write(json.dumps(out, ensure_ascii=False, sort_keys=True) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    code = main()
    os._exit(code)                                      # a gather cut at the budget never holds the process open
