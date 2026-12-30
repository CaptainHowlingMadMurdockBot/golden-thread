"""The workflow wizard's one data call for the console page: `describe` reads {text, answers} as JSON on stdin and
prints one JSON object: the draft, its questions and hints (gt_workflow_describe.wizard). Read only: it writes no
file, runs nothing, and a description is data. The page's route (gt_ui.py) checks the request first; this checks it
again, so it holds on its own."""
import hashlib
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import gt_workflow_describe as D                       # noqa: E402

MAX_IN = 65536


def _table():
    try:
        d = json.loads((HERE.parent / "templates" / "hints" / "describe-hints.json").read_text(encoding="utf-8"))
        return d["hints"] if isinstance(d, dict) and isinstance(d.get("hints"), list) else []
    except (OSError, ValueError):
        return []


def _catalog():
    try:
        import gt_workflow_catalog as C
        return C.load_catalog()
    except Exception:                                   # noqa: BLE001 -- no catalog: lines wait for the person
        return None


def describe(req):
    if isinstance(req, dict) and set(req) == {"doc"} and isinstance(req["doc"], dict):
        # a saved draft reopened: its steps become description lines and answers again (unparse), then the usual path
        text, answers = D.unparse(req["doc"])
        req = {"text": text, "answers": answers}
    if not isinstance(req, dict) or set(req) - {"text", "answers", "answer"} or not isinstance(req.get("text"), str):
        return {"ok": False, "status": 400, "error": "this takes {text, answers} and, to answer a question, {answer}"}
    pick = req.get("answer")
    if pick is not None and not (isinstance(pick, dict) and set(pick) == {"id", "value"}
                                 and isinstance(pick["id"], str) and isinstance(pick["value"], str)):
        return {"ok": False, "status": 400, "error": "answer is {id, value}, both text"}
    answers = req.get("answers", {})
    if not isinstance(answers, dict) or len(answers) > D.MAX_ANSWERS:
        return {"ok": False, "status": 400, "error": "answers is an object of at most %d entries" % D.MAX_ANSWERS}
    # the answers to this module's own questions (a waiting step that reads like a read-only gt script) are kept
    # apart: the describe engine never sees them, and they are put back into the answers the page holds
    mine = {k: v for k, v in answers.items() if isinstance(k, str) and k.startswith(_ASK) and isinstance(v, str)}
    answers = {k: v for k, v in answers.items() if not (isinstance(k, str) and k.startswith(_ASK))}
    if pick is not None and pick["id"].startswith(_ASK):
        mine[pick["id"]] = pick["value"]
        pick = None
    text, cat = req["text"], _catalog()
    try:
        if pick is not None:                              # the server rewrites the text; the page never does
            text, answers = D.answer(text, answers, pick["id"], pick["value"], cat)
        out = D.wizard(text, answers, cat, _table())
        held, must = D.held_steps(text, cat)
    except D.DescribeError as exc:
        return {"ok": False, "status": 400, "error": str(exc)}
    out["ok"] = True
    mine = _offer(out, mine, held, must)
    merged = dict(answers)
    merged.update(mine)
    out["text"], out["answers"] = text, merged
    _name(out.get("doc"), text)
    out["save"] = _save_facts(out["doc"])
    return out


# ---- a waiting step that reads like a read-only gt script: ASK, never decide ------------------------------------
# A line the describe engine left waiting for the person is compared with what each read-only script of the run
# allow-list (gt_workflow.RUN_SCRIPTS) says it does. The evidence is the words of the script's own "what": two or
# more must be in the line. The script's NAME is never evidence (it only breaks a tie), so "call the doctor to book
# an appointment" matches nothing. A match changes nothing by itself: the wizard asks, and only the person's answer
# (the script's name) turns the step into a run step; "wait" keeps it theirs, with its message.
_ASK = "run-step:"
_WAIT = "wait"
_NO_ARG_SUBS = ("list",)                # of a script that needs a first argument, only one that needs nothing more
_STOP = frozenset(("the", "and", "with", "for", "from", "that", "this", "its", "one", "all", "any", "here", "what",
                   "which", "are", "may", "not", "out", "why", "were", "left", "read", "only", "other", "way", "how",
                   "into", "your", "you", "own", "has", "have", "then", "than"))


def _words(text):
    out = set()
    for w in re.findall(r"[a-z]+", str(text).lower()):
        if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        if len(w) >= 3 and w not in _STOP:
            out.add(w)
    return out


def _readers(W):
    """-> [(script, args, what, the words of what, the name's word)]: the allow-listed scripts a step may run with
    no argument of the person's, and whose effect (for that first argument) is "read". No effect counts as change."""
    out = []
    for script, spec in sorted(W.RUN_SCRIPTS.items()):
        if not (isinstance(script, str) and isinstance(spec, dict) and isinstance(spec.get("what"), str)):
            continue
        subs, args = spec.get("subs") or (), []
        if subs:
            ready = [s for s in _NO_ARG_SUBS if s in subs]
            if not ready:
                continue
            args = [ready[0]]
        eff = spec.get("effect")
        if isinstance(eff, dict):
            eff = eff.get(args[0], eff.get("*")) if args else eff.get("*")
        if eff != "read":
            continue
        nick = script[3:-3] if script.startswith("gt_") and script.endswith(".py") else script
        out.append((script, args, spec["what"], _words(spec["what"]), nick))
    return out


def _candidate(line, readers):
    """-> (script, args, what) of the ONE script whose description shares the most words with `line` (two at
    least; the script's name never counts toward the two), else None. A tie is nobody's."""
    have = _words(line)
    best, tie = None, False
    for script, args, what, key, nick in readers:
        hit = (have & key) - {nick}
        if len(hit) < 2:
            continue
        score = (len(hit), nick in have)
        if best is None or score > best[0]:
            best, tie = (score, script, args, what), False
        elif score == best[0]:
            tie = True
    return None if best is None or tie else best[1:]


def _offer(out, mine, held=(), must=""):
    """Apply the person's answers to this module's questions and ask the open ones. -> the answers still in use.
    `held`: the ids of the steps whose line is held for the person; `must`: the always-wait text. A held step, or one
    the always-wait text names, is never offered a script, and no stored answer turns it into a run. An answer is
    stored under the step's id and a hash of the step's words, so it stays with the words it was given for."""
    live = {}
    try:
        import gt_workflow as W
        readers = _readers(W)
    except Exception:                                    # noqa: BLE001 -- no engine: every line stays as it is
        return live
    doc = out.get("doc")
    steps = doc.get("steps") if isinstance(doc, dict) else None
    if not isinstance(steps, list):
        return live
    asks = []
    for i, st in enumerate(steps):
        if not (isinstance(st, dict) and st.get("kind") == "you" and isinstance(st.get("id"), str)
                and not any(k in st for k in ("choices", "stop_choices"))):
            continue
        line = st.get("message") if isinstance(st.get("message"), str) else st.get("title")
        if not isinstance(line, str):
            continue
        found = _candidate(line, readers)
        if found is None:
            continue
        script, args, what = found
        if st["id"] in held or D._held(line) or line.startswith(D._CMD_PREFIX) or D._named(line, script, must):
            continue                                     # a held line is the person's: never offered, never run
        key = "%s%s:%s" % (_ASK, st["id"], hashlib.sha256(line.encode("utf-8", "surrogatepass")).hexdigest()[:16])
        said = mine.get(key)
        if said == script:                               # the answer names this very script: bound to it
            live[key] = said
            new = {k: st[k] for k in ("id", "title", "when") if k in st}
            new["kind"], new["script"] = "run", script
            if args:
                new["args"] = list(args)
            steps[i] = new
            if isinstance(out.get("by"), dict):
                out["by"][st["id"]] = "script"
        elif said == _WAIT:
            live[key] = said
        else:
            asks.append({"id": key,
                         "ask": "'%s' reads like the read-only gt script %s (%s). Run that script here, or keep "
                                "the step waiting for you?" % (str(st.get("title") or line)[:80], script, what),
                         "choices": [{"value": script, "label": "run %s" % script},
                                     {"value": _WAIT, "label": "it is mine: wait for me"}],
                         "default": script})
    if asks:
        out["questions"] = list(out.get("questions") or []) + asks
    return live


def _name(doc, text):
    """A draft with no usable name gets one from its own first words (changed only when the name cannot be saved)."""
    try:
        import gt_workflow as W
        if not isinstance(doc, dict) or W.name_problem(doc.get("name"), set()) is None:
            return
        starters = set(W.load_starters())
        words = re.findall(r"[a-z0-9]+", text.lower())
        while words and not words[0][0].isalpha():
            words.pop(0)
        for n in ("-".join(words[:6])[:60].rstrip("-"), "my-workflow"):
            if W.name_problem(n, starters) is None:
                doc["name"] = n
                return
    except Exception:                                    # noqa: BLE001 -- the draft keeps the name it had
        pass


_NOT_YET = ("it is not enabled yet", " is a write that is not approved", " writes a file that is not approved")


def _save_facts(doc):
    """What the save screen needs, worked out by the engine on the draft (the page only shows it): can it run with
    nobody there (leaving out only "not switched on yet" and "write not approved", which the person fixes with
    `enable` and `approve`), why not, whether every step waits for the person, and the writes they may approve, each
    worded by the same code `approve` uses."""
    try:
        import gt_workflow as W
        ok, why = W.schedulable(doc)
        why = [w for w in why if not any(k in w for k in _NOT_YET)]
        steps = [st for st in doc.get("steps", []) if isinstance(st, dict)]
        approve = [{"id": st["id"], "words": W.write_words(st)} for st in steps
                   if st.get("kind") == "lotr" and st.get("tier") == "write"]
        every = bool(steps) and all(st.get("kind") in ("you", "claude", "agent") for st in steps)
    except Exception:                                    # noqa: BLE001 -- the page then offers no schedule
        why, approve, every = ["it could not be checked for a schedule"], [], False
    return {"schedulable": not why, "why": [str(w)[:300] for w in why[:5]], "approve": approve, "all_wait": every}


def _read_file(path):
    try:
        return Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise D.DescribeError("%s could not be read as text" % path)


def _summary(res):
    out = ["%d step%s drafted from your words (made by a script, no AI):" % (len(res["doc"]["steps"]) if res["lines"] else 0,
                                                                            "" if len(res["doc"]["steps"]) == 1 else "s")]
    for i, st in enumerate(res["doc"]["steps"] if res["lines"] else [], 1):
        out.append("  %d. %s (%s)" % (i, st.get("title", ""), res["by"].get(st.get("id"), "you")))
    for h in res["hints"]:
        out.append("  hint: " + h["text"])
    for q in res["questions"]:
        out.append("  question %s: %s  [%s]  default: %s" % (q["id"], q["ask"], ", ".join(c["value"] for c in q["choices"]), q["default"]))
    return "\n".join(out)


def terminal(argv):
    """wizard --text-file F [--answers-file F] [--out OUT]; answer --text-file F --id ID --value V [--answers-file F]
    [--out OUT]. Reads files, prints the draft in words, and writes only --out (the full answer as JSON)."""
    import argparse
    ap = argparse.ArgumentParser(prog="gt_workflow_wizard.py", add_help=True)
    ap.add_argument("verb", choices=["wizard", "answer"])
    ap.add_argument("--text-file", required=True)
    ap.add_argument("--answers-file")
    ap.add_argument("--id")
    ap.add_argument("--value")
    ap.add_argument("--out")
    a = ap.parse_args(argv[1:])
    try:
        req = {"text": _read_file(a.text_file), "answers": json.loads(_read_file(a.answers_file)) if a.answers_file else {}}
        if a.verb == "answer":
            if a.id is None or a.value is None:
                raise D.DescribeError("answer needs --id and --value")
            req["answer"] = {"id": a.id, "value": a.value}
    except (D.DescribeError, ValueError) as exc:
        sys.stderr.write("%s\n" % exc)
        return 2
    res = describe(req)
    if not res.get("ok"):
        sys.stderr.write("%s\n" % res.get("error", "the description could not be read"))
        return 2
    print(_summary(res))
    if a.verb == "answer":
        print("\n--- the text after the answer ---\n" + res["text"])
    if a.out:
        with open(Path(a.out), "w", encoding="utf-8", newline="\n") as out_file:
            out_file.write(json.dumps(res, indent=1, ensure_ascii=True) + "\n")
    return 0


def main(argv):
    if len(argv) > 1 and argv[1] in ("wizard", "answer"):
        return terminal(argv)
    if argv[1:] != ["describe"]:
        print(json.dumps({"ok": False, "status": 400, "error": "the verb is describe (or wizard, answer at a terminal)"}))
        return 2
    raw = sys.stdin.buffer.read(MAX_IN + 1)
    try:
        req = json.loads(raw.decode("utf-8")) if len(raw) <= MAX_IN else None
    except (ValueError, UnicodeDecodeError):
        req = None
    print(json.dumps(describe(req) if req is not None else {"ok": False, "status": 400, "error": "the request is not JSON, or too big"},
                     ensure_ascii=True))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
