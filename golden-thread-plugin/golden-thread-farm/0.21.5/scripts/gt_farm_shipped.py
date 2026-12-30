import json
import os
import re

TOKEN = r"(?:i?q\d(?:_[a-z0-9]+)*|bf16|f16|f32|mxfp4|fp8|int8|int4)"

def quant_key(q):
    """Lowercased normal form of a quantisation string, "" for None or empty."""
    if not q:
        return ""
    s = q.lower()
    s = re.sub(r"\s*-\s*(small|medium|large)\b", lambda m: "_" + m.group(1)[0], s)
    m = re.search(r"(?<![a-z0-9])" + TOKEN + r"(?![a-z0-9])", s)
    return m.group(0) if m else re.sub(r"[^a-z0-9]", "", s)

def split_model(model_id, quant=None):
    """Return (name, quant) according to the matching rule."""
    if not model_id:
        return ("", "")
    name = model_id.lower().strip()
    # keep only what follows the last '/' or '\\'
    name = re.sub(r'^.*[/\\]', '', name)
    # drop .gguf and :free
    name = re.sub(r'\.gguf$', '', name)
    name = re.sub(r':free$', '', name)
    # look for a trailing quantisation token
    m = re.search(r'[-_.:](' + TOKEN + r')$', name)
    quant = quant_key(quant) or quant_key(m.group(1) if m else None)
    if m:
        name = name[:-len(m.group(0))]
    return (name, quant)

def same_model(a_id, a_quant, b_id, b_quant):
    """True if both models have the same name and compatible quantisation."""
    a_name, a_q = split_model(a_id, a_quant)
    b_name, b_q = split_model(b_id, b_quant)
    if not a_name or not b_name or a_name != b_name:
        return False
    if a_q and b_q and a_q != b_q:
        return False
    return True

FORMAT = 1
LABEL = "these verdicts were measured with gt's synthetic farm probes and checked by script; each is for that model on the date measured; they were not measured on this machine; your own calibration always wins."
PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "templates", "calibration-shipped.json")

VERDICT_ORDER = ("not-suitable", "review-only", "can-take")   # most cautious first
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _int(v):
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def entries():
    """-> the validated entries of the data file at PATH; [] when it is missing or broken (fail closed). Never raises."""
    try:
        import gt_farm_calibration as cal
        import gt_farm_probes as probes
        with open(PATH, encoding="utf-8") as fh:
            doc = json.load(fh)
        if not isinstance(doc, dict) or doc.get("format") != FORMAT or not isinstance(doc.get("models"), list):
            return []
        out = []
        for e in doc["models"]:
            if not isinstance(e, dict):
                continue
            model, kinds, date = e.get("model"), e.get("kinds"), e.get("date")
            if not (isinstance(model, str) and model.strip() and isinstance(kinds, dict)
                    and isinstance(date, str) and DATE_RE.fullmatch(date)):
                continue
            if _int(e.get("probe_set")) != probes.PROBE_SET_VERSION:
                continue
            allowed = set(probes.TASK_CLASSES)
            if _int(e.get("code_test")) == probes.CODE_TEST_VERSION:
                allowed |= set(probes.CODE_CLASSES)
            allowed -= {cal.AGENT_CLASS, cal.SECREVIEW_CLASS}
            kept = {}
            for cls, k in kinds.items():
                if cls in allowed and isinstance(k, dict) and k.get("verdict") in VERDICT_ORDER:
                    kept[cls] = {"verdict": k["verdict"], "agreement": _num(k.get("agreement")), "n": _int(k.get("n"))}
            inj = e.get("injection")
            passed = isinstance(inj, dict) and inj.get("passed") is True
            if not passed:
                cal.cap_for_injection(kept, False)
            if not kept:
                continue
            quant = e.get("quant") if isinstance(e.get("quant"), str) else ""
            out.append({"model": model, "quant": quant, "date": date, "code_test": _int(e.get("code_test")),
                        "injection": {"passed": passed}, "kinds": kept})
        return out
    except Exception:                                        # noqa: BLE001 -- fail closed: no shipped data
        return []


def _own_blocks(model_id, quant, vault):
    """True when the user has any own calibration record of this model (same name and version, whatever its
    quantisation), or when one cannot be read (fail closed)."""
    import gt_farm_calibration as cal

    def blocks(rec):
        if not isinstance(rec, dict) or not isinstance(rec.get("model_id"), str) or not rec["model_id"].strip():
            return True                                      # a record whose model cannot be told blocks
        return split_model(rec["model_id"])[0] == split_model(model_id)[0]

    if not vault or not os.path.isdir(vault):
        return True
    d = os.path.join(vault, *cal.VAULT_DIR.split("/"))
    try:
        names = sorted(os.listdir(d))
    except FileNotFoundError:
        names = []
    for n in names:
        if not n.endswith(".md") or n == "index.md":
            continue
        try:
            with open(os.path.join(d, n), encoding="utf-8") as fh:
                rec = cal.parse_record(fh.read())
        except (OSError, UnicodeDecodeError):
            return True
        if rec is None or blocks(rec):
            return True
    p = cal.cache_path()
    if os.path.lexists(p):
        with open(p, encoding="utf-8") as fh:               # unreadable or bad JSON raises: the caller blocks
            doc = json.load(fh)
        if not isinstance(doc, dict) or not isinstance(doc.get("models"), dict):
            return True
        if any(blocks(r) for r in doc["models"].values()):
            return True
    return False


def _cautious(a, b):
    """The more cautious of two kinds: lower verdict, then lower agreement (unknown counts as lowest)."""
    ka = (VERDICT_ORDER.index(a["verdict"]), -1 if a.get("agreement") is None else a["agreement"])
    kb = (VERDICT_ORDER.index(b["verdict"]), -1 if b.get("agreement") is None else b["agreement"])
    return a if ka <= kb else b


def lookup(model_id, quant, vault):
    """-> what the shipped data says about this model, or None: no entry matches, the user has any own record of the
    model (or one cannot be read), or anything fails."""
    try:
        import gt_farm_calibration as cal
        import gt_farm_probes as probes
        if not model_id or _own_blocks(model_id, quant, vault):
            return None
        found = [e for e in entries() if same_model(e["model"], e["quant"], model_id, quant)]
        if not found:
            return None
        kinds = {}
        for e in found:
            for cls, k in e["kinds"].items():
                kinds[cls] = dict(_cautious(kinds[cls], k) if cls in kinds else k)
        passed = all(e["injection"]["passed"] for e in found)
        if not passed:
            cal.cap_for_injection(kinds, False)
        date = min(e["date"] for e in found)
        confirmed = bool(split_model(model_id, quant)[1]) and all(split_model(e["model"], e["quant"])[1] for e in found)
        why = ("Shipped with gt, not measured on this machine (measured %s with gt's probes; matched on model name and "
               "version, %s" % (date, "same quantisation)" if confirmed else "quantisation unconfirmed)"))
        return {"kinds": kinds, "date": date, "injection": {"passed": passed},
                "code_test": {"version": probes.CODE_TEST_VERSION}, "quant_confirmed": confirmed, "why": why}
    except Exception:                                        # noqa: BLE001 -- fail closed: no shipped data
        return None


def automatic(info, task_class, vault):
    """-> an automatic_ok-shaped answer from shipped data (shipped True, never mode take), or None."""
    try:
        import gt_farm_calibration as cal
        import gt_farm_probes as probes
        if task_class in (cal.AGENT_CLASS, cal.SECREVIEW_CLASS):
            return None
        info = info or {}
        found = lookup(info.get("model_id"), info.get("quant"), vault)
        k = cal.kind_of(found, task_class) if found else None
        if not k:
            return None
        v = k.get("verdict")
        label = probes.LABELS.get(task_class, task_class)
        if v in ("can-take", "review-only"):
            return {"ok": True, "mode": "check", "audit_rate": 1.0, "verdict": v, "shipped": True, "date": found["date"],
                    "why": "%s; %s for %s: Claude must check every result" % (found["why"], v, label)}
        return {"ok": False, "mode": None, "audit_rate": None, "verdict": v, "shipped": True, "date": found["date"],
                "why": "%s; %s for %s" % (found["why"], v, label)}
    except Exception:                                        # noqa: BLE001 -- fail closed: no shipped data
        return None
