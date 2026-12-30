"""Translate gt workflows to and from Serverless Workflow DSL 1.1.0.

Conditional steps use a switch whose branches contain nested ``do`` lists.
This preserves both branches rather than relying on sibling task names as
jump targets. gt metadata preserves original gt fields for lossless round trips.

Imports are drafts: shell-enabled, remote, and farm-hosted steps are rejected.
No code, files, or network resources referenced by a document are executed.
"""

import copy
import json
import re

_MAX_STRING = 20000
_MAX_TASKS = 512
_MAX_NESTING = 12
_MAX_JSON_DEPTH = 100

_FIELDS = {
    "run": ("script", "args", "shell", "ok_exit", "note_exit", "wait_exit", "timeout", "json"),
    "lotr": ("tier", "connection", "op", "args", "select", "zone"),
    "farm": ("task", "input", "schema", "choose", "confidence_min", "service",
             "pool", "remote", "escalate", "class"),
    "loop": ("over", "repeat", "body", "until", "exhausted", "redesign", "escalation"),
    "claude": ("prompt", "schema", "model", "effort"),
    "agent": ("agent", "prompt", "schema", "model", "effort"),
    "you": ("message", "question", "choices", "stop_choices"),
    "workflow": ("workflow", "inputs"),
    "wait": ("seconds",),
    "if": ("condition", "then", "else"),
    "set": ("op", "from", "path", "sep", "format", "days"),
    "folder": ("action", "path", "text"),
    "form": ("form", "form_sha", "fields", "pages"),
    "change": ("change", "payload"),
    "terminal": ("script", "args"),
    "check": ("page", "test", "target"),
    "judge": ("task", "input", "schema", "choose", "model", "max_model", "effort", "cost_cap_usd",
              "engines", "suggests", "fallback"),
}
_REQUIRED = {
    "lotr": ("tier", "connection", "op"),
    "farm": ("task", "schema"),
    "loop": ("body",),
    "claude": ("prompt",),
    "agent": ("agent", "prompt"),
    "you": ("message",),
    "workflow": ("workflow",),
    "wait": ("seconds",),
    "if": ("condition", "then"),
    "set": ("op",),
    "folder": ("action",),
}
_CALLS = frozenset(("run", "lotr", "farm", "claude", "agent", "folder", "you",
                    "form", "change", "terminal", "check", "judge"))
_FORBIDDEN = frozenset(("approvals", "schedule", "shadow", "pin"))
# keys every step may carry besides its kind's own: id, kind, title, when, and the engine's POLICY_KEYS (design 35);
# a test pins this set and _FIELDS to gt_workflow.STEP_KINDS / POLICY_KEYS so the two cannot drift apart
_COMMON = frozenset(("id", "kind", "title", "when", "on_fail", "stop_when", "security", "from_pass"))
_NAME = r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*"
_REF = re.compile(r"\{\{(inputs\." + _NAME + r"|steps\."
                  + r"[A-Za-z0-9_-]+\.output(?:\." + _NAME + r")?|loop\.[A-Za-z0-9_-]+|run\.[A-Za-z0-9_-]+|vault)\}\}")
_EXPR_REF = re.compile(r"\.(input\." + _NAME + r"|steps\."
                       + r"[A-Za-z0-9_-]+\.output(?:\." + _NAME + r")?|item|index|gt\.loop\.[A-Za-z0-9_-]+|gt\.run\.[A-Za-z0-9_-]+|gt\.vault)")
_TASK_NAME = re.compile(r"^[a-z]+(?:-[a-z]+)*$")


def _check_value(value, depth=0, active=None):
    """Check resource limits and JSON compatibility without recursive cycles."""
    if depth > _MAX_JSON_DEPTH:
        raise ValueError("value exceeds maximum depth 100")
    if active is None:
        active = set()
    if isinstance(value, str):
        if len(value) > _MAX_STRING:
            raise ValueError("string exceeds 20000 characters")
        if any(ord(c) < 32 and c not in "\n\t" or ord(c) == 127 for c in value):
            raise ValueError("string contains a forbidden control character")
    elif value is None or isinstance(value, (bool, int)):
        return
    elif isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            raise ValueError("non-finite number")
    elif isinstance(value, (dict, list)):
        ident = id(value)
        if ident in active:
            raise ValueError("cyclic value")
        active.add(ident)
        if isinstance(value, dict):
            for key, item in value.items():
                if not isinstance(key, str):
                    raise ValueError("object keys must be strings")
                _check_value(key, depth + 1, active)
                _check_value(item, depth + 1, active)
        else:
            for item in value:
                _check_value(item, depth + 1, active)
        active.remove(ident)
    else:
        raise ValueError("value is not JSON-compatible")


def _no_forbidden(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if key in _FORBIDDEN:
                raise ValueError("forbidden key: " + key)
            _no_forbidden(item)
    elif isinstance(value, list):
        for item in value:
            _no_forbidden(item)


def dumps(obj):
    """Serialize a JSON-compatible object, with indentation and insertion order."""
    _check_value(obj)
    return json.dumps(obj, indent=2, sort_keys=False, allow_nan=False)


def loads(text):
    """Parse JSON, rejecting non-finite numbers and values deeper than 100."""
    if not isinstance(text, str):
        raise ValueError("JSON input must be text")

    def reject_constant(value):
        raise ValueError("non-finite number: " + value)

    try:
        obj = json.loads(text, parse_constant=reject_constant)
    except (RecursionError, json.JSONDecodeError) as exc:
        raise ValueError("invalid JSON: " + str(exc)) from exc
    _check_value(obj)
    return obj


_SPECIAL_REFS = {"loop.item": ".item", "loop.n": ".index", "run.id": ".gt.run.id", "run.dir": ".gt.run.dir"}
_SPECIAL_BACK = {v: k for k, v in _SPECIAL_REFS.items()}


def _standard_ref(ref):
    if ref in _SPECIAL_REFS:
        return _SPECIAL_REFS[ref]
    if ref.startswith("inputs."):
        return ".input." + ref[len("inputs."):]
    if ref == "vault" or ref.startswith(("loop.", "run.")):
        return ".gt." + ref                      # gt's own context values (loop pass, run id, vault): one prefix
    return "." + ref


def _gt_ref(ref):
    if ref in _SPECIAL_BACK:
        return _SPECIAL_BACK[ref]
    if ref.startswith(".input."):
        return "inputs." + ref[len(".input."):]
    if ref.startswith(".gt."):
        return ref[len(".gt."):]
    return ref[1:]


def convert_expr(text):
    """Convert references in one string; reject unsupported reference syntax."""
    _check_value(text)
    if not isinstance(text, str):
        raise ValueError("expression must be a string")
    matches = list(_REF.finditer(text))
    residue = _REF.sub("", text)
    if "{{" in residue or "${" in residue:
        raise ValueError("unsupported reference syntax")
    if not matches:
        return text
    if len(matches) == 1 and matches[0].span() == (0, len(text)):
        return "${ " + _standard_ref(matches[0].group(1)) + " }"
    parts = []
    pos = 0
    for match in matches:
        if match.start() > pos:
            parts.append(json.dumps(text[pos:match.start()], ensure_ascii=True))
        parts.append("(" + _standard_ref(match.group(1)) + " | tostring)")
        pos = match.end()
    if pos < len(text):
        parts.append(json.dumps(text[pos:], ensure_ascii=True))
    return "${ " + " + ".join(parts) + " }"


def unconvert_expr(text):
    """Reverse expressions produced by convert_expr, rejecting other syntax."""
    _check_value(text)
    if not isinstance(text, str):
        raise ValueError("expression must be a string")
    if "${" not in text:
        if "{{" in text:
            raise ValueError("unsupported reference syntax")
        return text
    if not (text.startswith("${ ") and text.endswith(" }")):
        raise ValueError("unsupported runtime expression")
    body = text[3:-2]
    match = _EXPR_REF.fullmatch(body)
    if match:
        return "{{" + _gt_ref(body) + "}}"
    decoder = json.JSONDecoder()
    parts = []
    pos = 0
    while pos < len(body):
        if body[pos] == '"':
            try:
                value, end = decoder.raw_decode(body, pos)
            except ValueError as exc:
                raise ValueError("unsupported runtime expression") from exc
            if not isinstance(value, str):
                raise ValueError("unsupported runtime expression")
            parts.append(value)
            pos = end
        elif body[pos] == "(":
            end = body.find(" | tostring)", pos)
            if end < 0:
                raise ValueError("unsupported runtime expression")
            ref = body[pos + 1:end]
            if not _EXPR_REF.fullmatch(ref):
                raise ValueError("unsupported runtime expression")
            parts.append("{{" + _gt_ref(ref) + "}}")
            pos = end + len(" | tostring)")
        else:
            raise ValueError("unsupported runtime expression")
        if pos < len(body):
            if body[pos:pos + 3] != " + ":
                raise ValueError("unsupported runtime expression")
            pos += 3
            if pos == len(body):
                raise ValueError("unsupported runtime expression")
    result = "".join(parts)
    if convert_expr(result) != text:
        raise ValueError("unsupported runtime expression")
    return result


def _transform(value, fn):
    if isinstance(value, str):
        return fn(value)
    if isinstance(value, list):
        return [_transform(item, fn) for item in value]
    if isinstance(value, dict):
        return {key: _transform(item, fn) for key, item in value.items()}
    return value


def _validate_step(step, draft=False):
    if not isinstance(step, dict):
        raise ValueError("step must be an object")
    kind = step.get("kind")
    if kind not in _FIELDS:
        raise ValueError("unknown step kind: " + str(kind))
    ident = step.get("id")
    if not isinstance(ident, str) or not ident:
        raise ValueError("step id must be a nonempty string")
    unknown = set(step) - set(_FIELDS[kind]) - _COMMON
    if unknown:
        raise ValueError("unexpected step keys: " + ", ".join(sorted(unknown)))
    for key in _REQUIRED.get(kind, ()):
        if key not in step:
            raise ValueError("missing required key: " + key)
    if kind == "loop" and not isinstance(step["body"], list):
        raise ValueError("loop body must be a list")
    if kind == "if":
        for key in ("then", "else"):
            if key in step and not isinstance(step[key], list):
                raise ValueError(key + " must be a list")
    if draft:
        if step.get("shell") or step.get("owner_shell") or step.get("remote"):
            raise ValueError("unsafe shell or remote execution")
        if kind == "farm" and (step.get("service") or step.get("pool")):
            raise ValueError("farm-hosted execution is not allowed")


def _input_schema(inputs):
    if not isinstance(inputs, list):
        raise ValueError("inputs must be a list")
    properties = {}
    required = []
    for item in inputs:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            raise ValueError("input must have a string name")
        name = item["name"]
        if name in properties:
            raise ValueError("duplicate input: " + name)
        typ = item.get("type", "string")
        prop = {}
        if typ in ("string", "number", "boolean", "integer", "object", "array"):
            prop["type"] = typ
        elif typ in ("issue-key", "date"):
            prop["type"] = "string"                      # gt's own input types ride as strings, named by x-gt-type
            prop["x-gt-type"] = typ
        elif typ not in ("enum", "choice"):
            raise ValueError("unsupported input type: " + str(typ))
        if "choices" in item:
            prop["enum"] = copy.deepcopy(item["choices"])
        if "default" in item:
            prop["default"] = copy.deepcopy(item["default"])
        properties[name] = prop
        if item.get("required"):
            required.append(name)
    return {"type": "object", "properties": properties, "required": required}


def _never_travel(doc):
    """A copy of `doc` without what never travels (approvals, schedule, and a tile's shadow and pin), as gt's own
    export does; the step lists are walked through body, then, else and redesign."""
    if not isinstance(doc, dict):
        return doc
    out = {k: v for k, v in doc.items() if k not in ("approvals", "schedule")}

    def walk(steps):
        res = []
        for st in steps:
            if not isinstance(st, dict):
                res.append(st)
                continue
            st = {k: v for k, v in st.items() if not (st.get("kind") == "workflow" and k in ("shadow", "pin"))}
            for key in ("body", "then", "else", "redesign"):
                if isinstance(st.get(key), list):
                    st[key] = walk(st[key])
            res.append(st)
        return res
    if isinstance(out.get("steps"), list):
        out["steps"] = walk(out["steps"])
    return out


def to_standard(doc):
    """Export a gt workflow document to a JSON-compatible standard document."""
    _check_value(doc)
    doc = _never_travel(doc)
    _no_forbidden(doc)
    if not isinstance(doc, dict) or doc.get("schema") != 1:
        raise ValueError("gt document must have schema 1")
    if not isinstance(doc.get("name"), str):
        raise ValueError("document name must be a string")
    if not isinstance(doc.get("steps"), list):
        raise ValueError("steps must be a list")
    metadata = {"schema": 1}
    for key in ("personas", "say", "notes", "source", "created"):
        if key in doc:
            metadata[key] = copy.deepcopy(doc[key])
    # Preserve optional document and input fields not represented by JSON Schema.
    metadata["original"] = {k: copy.deepcopy(v) for k, v in doc.items()
                            if k != "steps"}
    descriptor = {"dsl": "1.1.0", "namespace": "gt", "name": doc["name"],
                  "version": "1.0.0"}
    for source, target in (("title", "title"), ("description", "summary")):
        if source in doc:
            descriptor[target] = copy.deepcopy(doc[source])
    tags = doc.get("tags", [])
    if not isinstance(tags, list) or any(not isinstance(t, str) for t in tags):
        raise ValueError("tags must be a list of strings")
    descriptor["tags"] = {tag: "true" for tag in tags}
    descriptor["metadata"] = {"gt": metadata}
    used = set()
    count = [0]

    def tasks(steps, depth):
        if depth > _MAX_NESTING:
            raise ValueError("steps nested over 12 levels")
        result = []
        for step in steps:
            count[0] += 1
            if count[0] > _MAX_TASKS:
                raise ValueError("document exceeds 512 tasks")
            ident = step.get("id", "?") if isinstance(step, dict) else "?"
            try:
                _validate_step(step)
                kind = step["kind"]
                if kind in _CALLS:
                    used.add(kind)
                    task = {"call": "gt." + kind,
                            "with": _transform({k: step[k] for k in _FIELDS[kind]
                                                if k in step}, convert_expr)}
                elif kind == "wait":
                    task = {"wait": _transform({k: step[k] for k in _FIELDS[kind]
                                                if k in step}, convert_expr)}
                elif kind == "set":
                    task = {"set": _transform({k: step[k] for k in _FIELDS[kind]
                                               if k in step}, convert_expr)}
                elif kind == "workflow":
                    wf = {"namespace": "gt", "name": convert_expr(step["workflow"]),
                          "version": "1.0.0"}
                    if "inputs" in step:
                        wf["input"] = _transform(step["inputs"], convert_expr)
                    task = {"run": {"workflow": wf}}
                elif kind == "loop":
                    if "over" in step:
                        iterable = _transform(step["over"], convert_expr)
                    else:
                        repeat = step.get("repeat", 0)
                        if not isinstance(repeat, int) or isinstance(repeat, bool) or not 0 <= repeat <= 512:
                            raise ValueError("repeat must be an integer from 0 to 512")
                        iterable = list(range(repeat))
                    task = {"for": {"each": "item", "in": iterable, "at": "index"},
                            "do": tasks(step["body"], depth + 1)}
                    if "until" in step:
                        task["while"] = {"not": _transform(step["until"], convert_expr)}
                else:
                    task = {"switch": [
                        {"then_branch": {"when": _transform(step["condition"], convert_expr),
                                         "do": tasks(step["then"], depth + 1)}},
                        {"default": {"do": tasks(step.get("else", []), depth + 1)}}
                    ]}
                if "when" in step:
                    task["if"] = _transform(step["when"], convert_expr)
                task["metadata"] = {"gt": {"kind": kind, "id": step["id"],
                                             "title": step.get("title"),
                                             "step": copy.deepcopy(step)}}
                result.append({step["id"]: task})
            except (ValueError, TypeError, KeyError) as exc:
                raise ValueError("step " + str(ident) + ": " + str(exc)) from exc
        return result

    result = {"document": descriptor,
              "input": {"schema": {"format": "json",
                                     "document": _input_schema(doc.get("inputs", []))}},
              "do": tasks(doc["steps"], 1)}
    if used:
        result["use"] = {"functions": {"gt." + k: {"call": "gt." + k}
                                         for k in sorted(used)}}
    return result


def from_standard(obj):
    """Import a standard document as a draft, returning (document, problems)."""
    problems = []

    def fail(message):
        problems.append(str(message))

    try:
        _check_value(obj)
        _no_forbidden(obj)
    except ValueError as exc:
        return None, [str(exc)]
    if not isinstance(obj, dict):
        return None, ["document must be an object"]
    descriptor = obj.get("document")
    if not isinstance(descriptor, dict):
        return None, ["document descriptor must be an object"]
    meta = descriptor.get("metadata", {})
    gt_meta = meta.get("gt") if isinstance(meta, dict) else None
    foreign = not isinstance(gt_meta, dict)
    for key in ("extensions", "schedule", "timeout"):
        if key in obj or key in descriptor:
            fail("workflow: unsupported " + key)
    use = obj.get("use", {})
    if not isinstance(use, dict):
        fail("workflow: use must be an object")
    else:
        for key in ("authentications", "secrets"):
            if key in use:
                fail("workflow: unsupported use." + key)
    if descriptor.get("dsl") != "1.1.0":
        fail("workflow: unsupported DSL version")
    if not isinstance(descriptor.get("name"), str):
        fail("workflow: missing document name")

    count = [0]

    def parse_tasks(items, depth):
        if depth > _MAX_NESTING:
            fail("workflow: tasks nested over 12 levels")
            return []
        if not isinstance(items, list):
            fail("workflow: do must be a list")
            return []
        result = []
        for entry in items:
            count[0] += 1
            if count[0] > _MAX_TASKS:
                fail("workflow: document exceeds 512 tasks")
                break
            if not isinstance(entry, dict) or len(entry) != 1:
                fail("task: expected a single named task")
                continue
            name, task = next(iter(entry.items()))
            if foreign and not _TASK_NAME.fullmatch(name):
                fail("task " + name + ": invalid task name")
            if not isinstance(task, dict):
                fail("task " + name + ": task must be an object")
                continue
            try:
                forbidden = set(task) & {"try", "fork", "listen", "raise", "emit", "extensions"}
                if forbidden:
                    raise ValueError("unsupported " + ", ".join(sorted(forbidden)))
                markers = [k for k in ("set", "wait", "for", "switch", "run", "call")
                           if k in task]
                if len(markers) != 1:
                    raise ValueError("expected exactly one supported task type")
                marker = markers[0]
                nested = None
                step = {"id": name}
                if marker == "call":
                    call = task["call"]
                    if not isinstance(call, str) or not call.startswith("gt."):
                        raise ValueError("non-gt call is not allowed")
                    kind = call[3:]
                    if kind not in _CALLS:
                        raise ValueError("unsupported gt call: " + call)
                    args = task.get("with", {})
                    if not isinstance(args, dict):
                        raise ValueError("call with must be an object")
                    step.update({"kind": kind})
                    step.update(_transform(args, unconvert_expr))
                elif marker in ("set", "wait"):
                    value = task[marker]
                    if not isinstance(value, dict):
                        raise ValueError(marker + " must be an object")
                    step["kind"] = marker
                    step.update(_transform(value, unconvert_expr))
                elif marker == "run":
                    run = task["run"]
                    if not isinstance(run, dict) or set(run) != {"workflow"}:
                        raise ValueError("only run.workflow is allowed")
                    wf = run["workflow"]
                    if not isinstance(wf, dict) or "name" not in wf:
                        raise ValueError("run.workflow requires a name")
                    if wf.get("namespace", "gt") != "gt":
                        raise ValueError("workflow namespace must be gt")
                    step.update({"kind": "workflow",
                                 "workflow": _transform(wf["name"], unconvert_expr)})
                    if "input" in wf:
                        step["inputs"] = _transform(wf["input"], unconvert_expr)
                elif marker == "for":
                    spec = task["for"]
                    if not isinstance(spec, dict) or "in" not in spec:
                        raise ValueError("for requires an in value")
                    if set(spec) - {"each", "in", "at"}:
                        raise ValueError("unsupported for fields")
                    step.update({"kind": "loop", "over": _transform(spec["in"], unconvert_expr),
                                 "body": parse_tasks(task.get("do"), depth + 1)})
                    if "while" in task:
                        condition = task["while"]
                        if not isinstance(condition, dict) or set(condition) != {"not"}:
                            raise ValueError("while must be a negated until condition")
                        step["until"] = _transform(condition["not"], unconvert_expr)
                    nested = ("body",)
                else:
                    switch = task["switch"]
                    if not isinstance(switch, list) or len(switch) != 2:
                        raise ValueError("switch must have conditional and default branches")
                    first, second = switch
                    if not isinstance(first, dict) or len(first) != 1 or not isinstance(second, dict):
                        raise ValueError("invalid switch branches")
                    branch = next(iter(first.values()))
                    default = second.get("default")
                    if not isinstance(branch, dict) or "when" not in branch or not isinstance(default, dict):
                        raise ValueError("invalid switch branches")
                    if "do" not in branch or "do" not in default:
                        raise ValueError("switch branches must contain nested do lists")
                    step.update({"kind": "if",
                                 "condition": _transform(branch["when"], unconvert_expr),
                                 "then": parse_tasks(branch["do"], depth + 1),
                                 "else": parse_tasks(default["do"], depth + 1)})
                    nested = ("then", "else")
                if "if" in task:
                    step["when"] = _transform(task["if"], unconvert_expr)
                _validate_step(step, draft=True)
                task_meta = task.get("metadata", {})
                task_gt = task_meta.get("gt", {}) if isinstance(task_meta, dict) else {}
                original = task_gt.get("step") if isinstance(task_gt, dict) else None
                if original is not None:
                    if not isinstance(original, dict):
                        raise ValueError("metadata.gt.step must be an object")
                    original = copy.deepcopy(original)
                    _validate_step(original, draft=True)
                    if original["id"] != name or original["kind"] != step["kind"]:
                        raise ValueError("metadata step does not match task")
                    # Validate original expressions and nested steps, including draft safety.
                    def validate_original(s, level):
                        if level > _MAX_NESTING:
                            raise ValueError("metadata steps nested over 12 levels")
                        _validate_step(s, draft=True)
                        for key, val in s.items():
                            if key not in ("body", "then", "else"):
                                _transform(val, convert_expr)
                        for key in ("body", "then", "else"):
                            if key in s:
                                for child in s[key]:
                                    validate_original(child, level + 1)
                    validate_original(original, depth)
                    if nested:
                        for key in nested:
                            if key in original:
                                original[key] = step[key]
                            elif step[key]:
                                raise ValueError("metadata branch does not match task")
                    step = original
                result.append(step)
            except (ValueError, TypeError, KeyError) as exc:
                fail("task " + name + ": " + str(exc))
        return result

    steps = parse_tasks(obj.get("do"), 1)
    if not foreign and isinstance(gt_meta.get("original"), dict):
        doc = copy.deepcopy(gt_meta["original"])
        doc["steps"] = steps
        if doc.get("schema") != 1:
            fail("workflow: invalid gt schema")
    else:
        tags = descriptor.get("tags", {})
        if not isinstance(tags, dict):
            fail("workflow: tags must be an object")
            tags = {}
        doc = {"schema": 1, "name": descriptor.get("name"),
               "title": descriptor.get("title", ""),
               "description": descriptor.get("summary", ""),
               "personas": [], "tags": list(tags), "say": "", "notes": "",
               "inputs": [], "steps": steps, "source": "", "created": ""}
        if not foreign:
            for key in ("personas", "say", "notes", "source", "created"):
                if key in gt_meta:
                    doc[key] = copy.deepcopy(gt_meta[key])
        try:
            schema = obj.get("input", {}).get("schema", {}).get("document", {})
            if not isinstance(schema, dict):
                raise ValueError("input schema must be an object")
            props = schema.get("properties", {})
            required = schema.get("required", [])
            if not isinstance(props, dict) or not isinstance(required, list):
                raise ValueError("invalid input properties or required list")
            for name, prop in props.items():
                if not isinstance(prop, dict):
                    raise ValueError("input property must be an object")
                item = {"name": name,
                        "type": prop.get("x-gt-type") or prop.get("type", "choice" if "enum" in prop else "string"),
                        "required": name in required}
                if "default" in prop:
                    item["default"] = copy.deepcopy(prop["default"])
                if "enum" in prop:
                    item["choices"] = copy.deepcopy(prop["enum"])
                doc["inputs"].append(item)
        except (ValueError, AttributeError, TypeError) as exc:
            fail("workflow: " + str(exc))
    if problems:
        return None, problems
    return doc, []


def selftest():
    """Exercise three representative, lossless gt round trips."""
    def base(name, steps, inputs=None):
        return {"schema": 1, "name": name, "title": name, "description": "",
                "personas": [], "tags": [], "say": "", "notes": "",
                "inputs": inputs or [], "steps": steps, "source": "", "created": ""}

    docs = [
        base("branches", [
            {"id": "iterate", "kind": "loop", "title": "Loop", "repeat": 2,
             "body": [{"id": "choose", "kind": "if", "title": "Choose",
                       "condition": "{{inputs.flag}}",
                       "then": [{"id": "pause", "kind": "wait", "seconds": 1}],
                       "else": [{"id": "assign", "kind": "set", "op": "copy",
                                 "from": "{{inputs.value}}"}]}]}]),
        base("tile", [{"id": "child", "kind": "workflow", "title": "Child",
                       "workflow": "child-flow",
                       "inputs": {"message": "Hello {{inputs.who}}"}}],
             [{"name": "who", "type": "string", "required": True,
               "default": "world", "prompt": "Who?", "choices": ["world"]}]),
        base("calls", [
            {"id": "lookup", "kind": "lotr", "tier": "test",
             "connection": "local", "op": "read"},
            {"id": "farm", "kind": "farm", "task": "check", "schema": {}},
            {"id": "ask", "kind": "claude", "prompt": "Review"},
            {"id": "confirm", "kind": "you", "message": "Continue?"}]),
    ]
    for doc in docs:
        restored, problems = from_standard(to_standard(doc))
        assert not problems, problems
        assert restored == doc, (restored, doc)
    return True
