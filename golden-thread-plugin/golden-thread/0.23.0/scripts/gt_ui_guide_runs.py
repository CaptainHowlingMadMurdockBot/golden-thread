"""The console's guide sessions (design D10 3.4): holds each walk, answers the page with the current step.

A walk is gt_form.GuideRun (compute only). A change step is prepared by the gate with `via` bound into its hash; the
page applies it through the ordinary apply route, and the next step is reached only from the gate's own record of that
apply. Nothing the page sends can say that a change happened.
"""

from __future__ import annotations

import re
import secrets
import threading
import time

import gt_form
import gt_ui_guide_drafts as drafts
import gt_ui_guides

RUN_MAX = 8
RUN_TTL = 30 * 60
KEYS = {"start": ({"name"}, {"draft"}), "next": ({"run"}, {"answers"}),
        "back": ({"run"}, set()), "cancel": ({"run"}, set())}


class GuideRuns:
    def __init__(self, gate, home, clock=time.monotonic, read=None):
        self.gate, self.home, self.clock, self.read = gate, home, clock, read
        self.lock = threading.Lock()            # one request moves a walk at a time
        self.runs = {}                          # id -> {"key", "walk", "at", "sha"}

    def handle(self, verb, token, obj, roots):
        """-> (HTTP status, answer)."""
        need, may = KEYS[verb]
        if not isinstance(obj, dict) or not need <= set(obj) <= need | may:
            return 400, {"error": "%s takes %s" % (verb, ", ".join(sorted(need | may)))}
        with self.lock:
            now = self.clock()
            self.runs = {k: v for k, v in self.runs.items() if now - v["at"] <= RUN_TTL}
            if verb == "start":
                return self._start(token, obj["name"], roots, obj.get("draft"))
            rid = obj["run"]
            held = self.runs.get(rid) if isinstance(rid, str) else None
            if held is None or held["key"] != self.gate.key(token):
                return 404, {"error": "this guide is no longer open; start it again"}
            held["at"] = now
            if verb == "cancel":
                del self.runs[rid]
                return 200, {"ok": True, "cancelled": True}
            if verb == "back":
                if not held["walk"].back():
                    return 409, {"error": "there is no earlier step to go back to"}
                held["sha"] = None
                return self._show(token, rid)
            return self._next(token, rid, obj.get("answers"))

    def _start(self, token, name, roots, draft=None):
        doc = gt_ui_guides.load_guide(roots, name)
        if doc is None:
            return 404, {"error": "no such guide"}
        try:
            walk = gt_form.GuideRun(doc)
        except ValueError as exc:
            return 409, {"error": str(exc)}
        if draft is not None:
            held = drafts.load(self.home, draft)
            if held is None or held["guide"] != name:
                return 404, {"error": "that saved guide is gone; start it again"}
            if held["guide_sha"] != walk.sha:
                drafts.delete(self.home, draft)
                return 409, {"error": "this guide changed; start again"}
            self._replay(walk, held["answers"])
        while len(self.runs) >= RUN_MAX:
            del self.runs[min(self.runs, key=lambda k: self.runs[k]["at"])]
        rid = secrets.token_urlsafe(16)
        self.runs[rid] = {"key": self.gate.key(token), "walk": walk, "at": self.clock(), "sha": None,
                          "draft": draft, "applied": False}
        return self._show(token, rid)

    def _next(self, token, rid, answers):
        held = self.runs[rid]
        walk = held["walk"]
        st = walk.step()
        if st is None:
            return self._show(token, rid)
        if walk.definition() is not None:
            res = walk.submit(answers if answers is not None else {})
            if res["problems"]:
                return 200, {"ok": False, "run": rid, "problems": res["problems"]}
            self._keep(held)
            return self._show(token, rid)
        if answers is not None:
            return 400, {"error": "this step does not take answers"}
        if st.get("kind") == "check":
            return self._check(token, rid, st)
        if st.get("kind") == "change" and held["sha"]:
            done = self.gate.result_of(token, held["sha"])
            if done and done[0] == 200 and done[1].get("ok") is True and done[1].get("applied") is True:
                walk.record(st["id"], True, {"applied": True})
                held["sha"] = None
                held["applied"] = True          # resuming would offer the same change again
                self._forget(held)
        return self._show(token, rid)           # not applied: the same step, prepared again

    def _check(self, token, rid, st):
        """The server runs the page's read-only test itself: the walk moves on only on its own passing answer."""
        walk = self.runs[rid]["walk"]
        cur = walk.current()
        status, ans = self.gate.wizard_test(cur["page"], cur["test"], cur.get("target"))
        ans = ans if isinstance(ans, dict) else {}
        passed = status == 200 and ans.get("ok") is True
        words = ans.get("message") or ans.get("error") or ("It passed." if passed else "It did not pass.")
        if passed:
            walk.record(st["id"], True, {"ok": True})
        code, out = self._show(token, rid)
        if code == 200:
            out["checked"] = {"passed": passed, "words": str(words)[:500]}
        return code, out

    def _show(self, token, rid):
        held = self.runs[rid]
        walk = held["walk"]
        try:
            cur = walk.current()
        except gt_form.TaintError as exc:
            return 409, {"error": str(exc)}
        out = {"ok": True, "run": rid, "name": walk.doc["name"], "title": walk.doc.get("title", ""),
               "kind": cur["kind"]}
        if cur["kind"] == "done":
            self._forget(held)
            return 200, out
        out["id"] = cur["id"]
        if cur["kind"] == "form":
            st = walk.step()
            step = {"id": st["id"], "kind": "form", "fields": cur["definition"]["fields"]}
            if "pages" in cur["definition"]:
                step["pages"] = cur["definition"]["pages"]
            out["step"] = gt_ui_guides.form_view(walk.doc, step, self._known(walk), home=self.home, read=self.read)
        elif cur["kind"] == "change":
            st_code, prepared = self.gate.prepare(token, cur["change"], cur["payload"], via=cur["via"])
            if st_code == 423:
                return 423, None
            held["sha"] = prepared.get("sha256") if st_code == 200 and isinstance(prepared, dict) else None
            out.update(change=cur["change"], prepared=prepared, prepare_status=st_code)
        elif cur["kind"] == "terminal":
            # run from the guide is not built yet: the command is shown to copy, and the guide ends here
            self._forget(held)
            out.update(command=cur["command"], why=cur["why"], copy_only=True, closing=self._closing(walk))
        else:
            out.update(page=cur.get("page"), test=cur.get("test"))
        return 200, out

    @staticmethod
    def _closing(walk):
        """The info texts after the current step whose `when`s (step, page, field) hold. Nothing there is ever
        asked or run, so a `when` that needs an answer or a later result sees none."""
        texts = []
        for st in walk.steps[walk.pos + 1:]:
            if st.get("kind") != "form":
                continue
            try:
                if st.get("when") is not None and not gt_form.eval_when(st["when"], walk._ctx()):
                    continue
            except gt_form.RefError:
                continue
            texts += [f.get("text", "") for f, shown in gt_form._visible_fields(st, dict)
                      if shown and f.get("type") == "info"]
        return texts

    # -- drafts (design 4.1): the form answers only, one per guide; never a change, never a secret ------------------
    @staticmethod
    def _replay(walk, answers):
        while walk.definition() is not None and isinstance(answers.get(walk.step()["id"]), dict):
            if walk.submit(answers[walk.step()["id"]])["problems"]:
                return

    def _keep(self, held):
        """Save what was answered so far. A draft that cannot be saved never stops the walk."""
        walk = held["walk"]
        st = walk.step()
        if st is None or held["applied"]:
            return
        answers = {sid: done["given"] for sid, done in walk.done.items() if isinstance(done.get("given"), dict)}
        secret = [f.get("id") for s in walk.steps for f in s.get("fields", []) if f.get("type") == "secret"]
        name = walk.doc["name"]
        if held["draft"] is None:
            for old in drafts.listing(self.home):
                if old["guide"] == name:
                    drafts.delete(self.home, old["id"])
        res = drafts.save(self.home, name, walk.sha, st["id"], answers, gt_form.looks_secret,
                          draft_id=held["draft"], secret_fields=secret)
        if res.get("ok"):
            held["draft"] = res["id"]

    def _forget(self, held):
        if held["draft"] is not None:
            drafts.delete(self.home, held["draft"])
            held["draft"] = None

    @staticmethod
    def _known(walk):
        known = {}
        for done in walk.done.values():
            if isinstance(done.get("output"), dict):
                known.update(done["output"])
        return known


# -- /api/form/*: the form engine's read side for the page. Nothing here saves, runs or approves anything. -----------
def form_check(obj):
    """{definition} (an object, or its JSON text) -> the engine's problems with it."""
    if not isinstance(obj, dict) or set(obj) != {"definition"}:
        return 400, {"error": "check takes exactly {\"definition\"}"}
    defn = obj["definition"]
    if isinstance(defn, str):
        defn, problems = gt_form.load_form_text(defn)
        if problems:
            return 200, {"ok": False, "problems": problems}
    _, problems = gt_form.validate_form(defn, origin="you")
    return 200, {"ok": not problems, "problems": problems}


def form_patterns():
    """The names, plus what G.form's live checks need (D10 4.1): the named patterns' table and the token shapes of
    gt_form's own scanner (HIGH_CONFIDENCE only: its other rules weigh placeholders, which stays with the server).
    A pattern JavaScript cannot read is left out; no scanner, no shapes. The server's check is the one used."""
    shapes = []
    try:
        for _, rx in gt_form._shapes().HIGH_CONFIDENCE:
            if "(?" not in rx.pattern.replace("(?:", "").replace("(?=", "").replace("(?!", ""):
                shapes.append({"source": rx.pattern, "flags": "i" if rx.flags & re.I else ""})
    except gt_form.EngineUnavailable:
        shapes = []
    return {"patterns": sorted(gt_form.PATTERNS), "transforms": sorted(gt_form.TRANSFORMS),
            "table": dict(gt_form.PATTERNS), "shapes": shapes}


def form_source(obj, reader, scope):
    """{name[, args]} -> one read of one source from the closed table, rate-limited per session."""
    if not isinstance(obj, dict) or not {"name"} <= set(obj) <= {"name", "args"}:
        return 400, {"error": "source takes {\"name\"[, \"args\"]}"}
    name, args = obj["name"], obj.get("args") or {}
    if not isinstance(name, str) or name not in gt_form.SOURCES or not isinstance(args, dict):
        return 404, {"error": "no such source"}
    why = gt_form.source_args_problem(name, args)
    if why:
        return 400, {"error": str(why)}
    return 200, reader.read(name, args, scope=scope)
