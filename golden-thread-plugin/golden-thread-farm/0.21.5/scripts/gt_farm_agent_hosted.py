#!/usr/bin/env python3
"""gt_farm_agent_hosted.py -- run a hosted agent over the snapshot gt_farm_agent_snapshot opened (gt-farm 0.21.5,
hosted agent runs phase H2). A broker-side library: no CLI and no network of its own (`post_fn` sends).

    run_snapshot(snapshot, engine, *, post_fn, vault=None, ledger_fn=None, clock_fn=None, sleep_fn=None) -> res

The files are hashed again on the copy the run uses; the first turn is the descriptor's; there is no restore map; the
whole conversation is checked against the never-send list and scrubbed before every send; commands and the acceptance
tests run walled (gt_farm_workspace.run_walled).

write_file replaces a whole file, so it is refused for a file the engine cannot be shown as it is, and for content
that carries a placeholder the engine was given in place of the real text (_Writes)."""

import copy
import hashlib
import json
import os
import re
import stat
import tempfile
import time

import gt_farm_adapters as ADP
import gt_farm_egress as EG
import gt_farm_workspace as W
import gt_farm_agent as A
import gt_farm_agent_ops as OPS
import gt_farm_agent_snapshot as SN
import gt_farm_accept as ACCEPT
import gt_farm_send as FS


class _NeverSend(Exception):
    """Raised when a never‑send rule matches the conversation."""


_PROJECT_PH = re.compile(r"project-\d{2,}")


def _placeholders(text):
    """-> every stand-in the scrub could have put into `text`."""
    fixed = (EG.INTERNAL_PH, EG.PRIVATE_PH, EG.WITHHELD, EG.WITHHELD_ALL, "/home/user", "/work/vault")
    return set(fixed) | {b for _a, b in FS.LOOPBACK} | set(_PROJECT_PH.findall(text))


def _read_text(p):
    if not os.path.isfile(p):
        return ""
    with open(p, "rb") as f:
        return f.read().decode("utf-8", "replace")


class _Writes(A._Tools):
    """The loop's tools, with no write that would put the scrub's stand-ins into the code (review F11). There is no
    restore map: `pristine` is the unpacked snapshot, `shown(text)` what the engine would be given for that text, and
    `given` the stand-ins this run has put into something the engine was sent."""

    def __init__(self, *args, pristine, shown, given):
        super().__init__(*args)
        self.pristine, self.shown, self.given = pristine, shown, given

    def execute(self, name, args):
        if name == "write_file":
            try:
                why = self._damage(args)
            except Exception as e:                       # noqa: BLE001 -- unchecked is not written
                why = "error: the write could not be checked (%s); nothing was written" % type(e).__name__
            if why:
                return why
        return super().execute(name, args)

    def _damage(self, args):
        real, why = W._resolve(self.ws, args.get("path"))
        if why:
            return why
        rel = W._rel(self.ws, real)
        if self.shown(rel) != rel:
            return ("error: %s is not a name that can be written because it stands for text the engine was not "
                    "shown; nothing was written." % self.shown(rel))
        for ph in sorted(self.given):
            if ph in rel:
                return ("error: %s is not a name that can be written because it holds the placeholder %s, which "
                        "stands for text you were not shown; nothing was written." % (rel, ph))
        before = _read_text(os.path.join(self.pristine, *rel.split("/")))
        if self.shown(before) != before:
            return ("error: %s holds text that cannot be shown to you as it is (names, paths, hosts or private words "
                    "are replaced), so rewriting it would damage it. It cannot be changed in this run." % rel)
        content = args.get("content")
        if isinstance(content, str):
            now = _read_text(real)
            for ph in sorted(self.given):
                if content.count(ph) > now.count(ph):
                    return ("error: the content holds the placeholder %s, which stands for text you were not shown; "
                            "writing it would damage %s. Nothing was written." % (ph, rel))
        return ""


def _file_hash(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for blk in iter(lambda: f.read(8192), b""):
            h.update(blk)
    return h.hexdigest()


def _check_workspace(root, desc_files):
    """Return empty string if ok, else a short reason."""
    found = set()
    for dp, dns, fns in os.walk(root, followlinks=False):
        for d in dns:
            rel = os.path.relpath(os.path.join(dp, d), root).replace(os.sep, "/")
            st = os.lstat(os.path.join(dp, d))
            if not stat.S_ISDIR(st.st_mode):
                return f"non‑directory {rel}"
            if stat.S_ISLNK(st.st_mode):
                return f"link {rel}"
        for f in fns:
            p = os.path.join(dp, f)
            rel = os.path.relpath(p, root).replace(os.sep, "/")
            st = os.lstat(p)
            if not stat.S_ISREG(st.st_mode):
                return f"non‑regular {rel}"
            if stat.S_ISLNK(st.st_mode):
                return f"link {rel}"
            found.add(rel)
            d = desc_files.get(rel)
            if d is None:
                return f"unexpected {rel}"
            if st.st_size != d["size"]:
                return f"size {rel}"
            if _file_hash(p) != d["sha256"]:
                return f"hash {rel}"
            exec_bit = bool(st.st_mode & (stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH))
            if exec_bit != d["exec"]:
                return f"exec {rel}"
    if set(desc_files) != found:
        return "file‑set mismatch"
    return ""


def _json_strings(obj):
    """Collect all string leaf values from a JSON‑decoded object."""
    if isinstance(obj, str):
        return [obj]
    if isinstance(obj, (list, tuple)):
        out = []
        for i in obj:
            out.extend(_json_strings(i))
        return out
    if isinstance(obj, dict):
        out = []
        for k, v in obj.items():                  # a key can carry a term too, JSON-escaped (GPT review)
            out.extend(_json_strings(k))
            out.extend(_json_strings(v))
        return out
    return []


def run_snapshot(snapshot, engine, *, post_fn, vault=None, ledger_fn=None,
                 clock_fn=None, sleep_fn=None):
    """Run a hosted agent on a previously opened snapshot."""
    desc = snapshot["descriptor"]
    lim = A._limits(desc["caps"]["limits"])
    clock = clock_fn or time.monotonic
    sleep = sleep_fn or time.sleep
    started = clock()
    res = {"status": "failed", "why": "", "patch": "", "steps": 0,
           "tokens": {"in": 0, "out": 0, "reasoning": 0},
           "usd": 0.0, "seconds": 0.0, "changed_files": [], "events": [], "infra": False}

    def ev(name, **kw):
        d = {"event": name}
        d.update(kw)
        res["events"].append(d)

    def done(status, why, infra=False):
        res["status"], res["why"], res["infra"] = status, why, bool(infra)
        res["seconds"] = round(clock() - started, 2)
        res["usd"] = round(res["usd"], 6)
        return res

    # ---------------------------------------------------------------- refusals
    if SN.platform_refusal():
        return done("refused", "platform refusal")
    if SN.descriptor_sha256(desc) != snapshot["sha256"]:
        return done("refused", "descriptor hash mismatch")
    if EG.url_host(engine["base_url"]) != desc["engine"]["host"]:
        return done("refused", "engine host mismatch")
    if engine.get("model") != desc["engine"]["model"]:
        return done("refused", "engine model mismatch")
    if W.wall_refusal():
        return done("refused", "wall refusal")

    # ----------------------------------------------------------- workspace copy
    try:
        tmp = tempfile.mkdtemp(prefix="copy-", dir=snapshot["run_dir"])
    except OSError:
        return done("refused", "the run folder is not usable")
    ws = os.path.join(tmp, "work")
    try:
        try:
            W.make_workspace(snapshot["workspace"], ws)
        except W.WorkspaceError:
            return done("refused", "make workspace error")

        desc_files = {f["path"]: f for f in desc["files"]}

        why = _check_workspace(snapshot["workspace"], desc_files)
        if why:
            return done("refused", f"source {why}")
        why = _check_workspace(ws, desc_files)
        if why:
            return done("refused", f"copy {why}")

        # ----------------------------------------------------------- run loop
        messages = copy.deepcopy(desc["messages"])
        test_cmd = desc["run"]["test_command"]
        allow = desc["run"]["allow"]
        deny = desc["run"]["deny"]
        hosted = dict(engine, local=False)

        def walled(ws_path, args, timeout=30.0, max_out=20000, **_):
            cmd = args.get("command")
            if not isinstance(cmd, str) or not cmd.strip():
                return "error: a command is required"
            r = W.run_walled(ws_path, cmd, timeout=timeout, max_out=max_out)
            if "refused" in r:
                return "error: refused: " + r["refused"]
            rc = r.get("rc", 0)
            out = r.get("out", "")
            err = r.get("err", "")
            txt = f"exit {rc}{' (timed out after %ss)'%timeout if r.get('timed_out') else ''}\n{out}"
            if err:
                txt += "\n[stderr]\n" + err
            return txt

        given = set()                                    # stand-ins the engine has been sent (_Writes)

        def clean(text):
            out, notes = EG.scrub_tool_result(text, hosted, ws)
            given.update(ph for ph in _placeholders(out) if out.count(ph) > str(text or "").count(ph))
            return out, notes

        for message in desc["messages"]:
            text = message.get("content") or ""
            given.update(ph for ph in _placeholders(text) if ph in text)

        # Check that the test command runs the sentinel test before any paid turn
        try:
            ok, why = ACCEPT.check_task_command(None, test_cmd, tree=ws, runner=walled, timeout=int(lim["test_timeout"]))
            if not ok:
                return done("refused", why)
        except Exception as e:
            return done("refused", "the test command could not be checked (%s)" % type(e).__name__, infra=True)

        def gate(msgs):
            # ----- never‑send check -------------------------------------------------
            txts = []
            for m in msgs:
                content = m.get("content")
                if content is not None and not isinstance(content, str):
                    raise _NeverSend("a message holds content that cannot be checked")
                if isinstance(content, str):
                    txts.append(content)
                if isinstance(m.get("reasoning_content"), str):
                    txts.append(m["reasoning_content"])
                for tc in m.get("tool_calls", []):
                    txts.extend(_json_strings(tc.get("extra_content")))   # the engine's opaque signature, replayed
                    fn = tc.get("function", {})
                    name = fn.get("name")
                    if isinstance(name, str):
                        txts.append(name)
                    args = fn.get("arguments")
                    if isinstance(args, str):
                        txts.append(args)
                        try:
                            parsed = json.loads(args)
                            txts.extend(_json_strings(parsed))
                        except Exception:
                            pass
            joined = "\n".join(txts)
            try:
                reason = FS.never_send_refusal(joined)
            except Exception as e:
                reason = str(e) or "the check failed"      # never read an empty error as a pass
            if reason:
                raise _NeverSend(reason)

            # ----- normal cleaning --------------------------------------------------
            out = copy.deepcopy(msgs)
            for i, m in enumerate(out):
                if i < 2:
                    continue
                if isinstance(m.get("content"), str):
                    m["content"], _ = clean(m["content"])
                if isinstance(m.get("reasoning_content"), str):
                    m["reasoning_content"], _ = clean(m["reasoning_content"])
                for tc in m.get("tool_calls", []):
                    fn = tc.get("function", {})
                    args = fn.get("arguments")
                    if isinstance(args, str):
                        fn["arguments"], _ = clean(args)
                    name = fn.get("name")
                    if name not in A.TOOL_NAMES:
                        fn["name"] = "unknown"
            return out

        tools = _Writes(ws, engine, test_cmd, tuple(deny), lim, walled, pristine=snapshot["workspace"],
                        shown=lambda t: EG.scrub_tool_result(t, hosted, ws)[0], given=given)
        adapter = ADP.get(engine.get("api"))

        try:
            stop_why, stop_infra, final_text = A.drive(
                res, messages, tools, engine, lim, post_fn,
                adapter=adapter,
                cap=A._usd_cap(lim),
                window=A._context_window(hosted, lim, vault, reply_tokens=int(lim["max_tokens"])),
                clock=clock, started=started, sleep=sleep,
                ev=ev, scrub=clean, gate=gate)
        except _NeverSend:
            stop_why = ("the never-send list matched the conversation (or could not be checked): "
                        "nothing more was sent")
            stop_infra = False
            final_text = ""
        except OPS.Refused as e:                             # a turn the broker refused (a cap, a timeout, a gate):
            if e.code == "stopped":                          # the work so far is kept, as for a never-send stop; a
                raise                                        # caller's stop ends the run at once, nothing kept
            stop_why = "a turn was refused (%s): %s" % (e.code, str(e.message)[:300])
            stop_infra = e.code != "spend_cap_reached"      # the run's own cap is the run's doing, as drive's stop
            final_text = ""

        try:
            res["patch"] = W.take_patch(ws)
            res["changed_files"] = W.changed_files(ws)
        except Exception:  # pragma: no cover
            pass

        if stop_why:
            ev("stopped")
            return done("failed", stop_why, infra=stop_infra)

        ev("final", chars=len(final_text))

        # ----------------------------------------------------------- acceptance
        try:
            ev_res = ACCEPT.evaluate(
                ws,
                test_command=test_cmd,
                allow=tuple(allow),
                deny=tuple(deny),
                read_only_tests=(),
                timeout=int(lim["test_timeout"]),
                runner=walled,
            )
        except Exception as e:                               # noqa: BLE001 -- no verdict is not acceptance
            return done("failed", "the acceptance check could not run (%s)" % type(e).__name__, infra=True)
        if ev_res.get("patch"):
            res["patch"] = ev_res["patch"]
        if ev_res.get("changed_files") is not None:
            res["changed_files"] = list(ev_res["changed_files"])
        ev("evaluated", ok=bool(ev_res.get("ok")), tests_ran=ev_res.get("tests_ran"),
           tests_failed=ev_res.get("tests_failed"),
           out_of_scope=len(ev_res.get("out_of_scope") or []))
        if ev_res.get("ok"):
            return done("accepted", ev_res.get("why") or "tests pass and the change stays in scope")
        return done("rejected", ev_res.get("why") or "the acceptance check did not pass",
                    infra=ev_res.get("sentinel_shown") is False)
    finally:
        W.rmtree(tmp)
        if not res["seconds"]:
            res["seconds"] = round(clock() - started, 2)
        if not (res["status"] == "refused" and res["steps"] == 0):
            A._write_ledger(engine, res, ledger_fn)
