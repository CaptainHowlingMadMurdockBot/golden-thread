"""gt_farm_shadow_store.py -- one private JSON line per shadow comparison,
and the report over them (design 20.4)."""

import json, os, math, statistics
import gt_farm_shadow_score as score


def _validate_line(line: dict) -> None:
    """Raise ValueError if *line* does not meet the schema."""
    if not isinstance(line, dict):
        raise ValueError("line is not a dict")
    for key in ("class", "engine", "case",
                "farm_seconds", "base_seconds", "farm_usd", "base_usd"):
        if key not in line:
            raise ValueError(f"missing key {key}")

    if not isinstance(line["class"], str) or not line["class"]:
        raise ValueError("class must be non‑empty string")
    if not isinstance(line["engine"], str) or not line["engine"]:
        raise ValueError("engine must be non‑empty string")
    if not isinstance(line["case"], dict):
        raise ValueError("case must be a dict")

    for num_key in ("farm_seconds", "base_seconds", "farm_usd", "base_usd"):
        v = line[num_key]
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise ValueError(f"{num_key} must be a number")
        if not math.isfinite(v) or v < 0:
            raise ValueError(f"{num_key} must be finite and >=0")


def append(path: str, line: dict) -> None:
    """Append a validated JSON line to *path* (creating dirs/files as needed)."""
    _validate_line(line)

    dir_name = os.path.dirname(path) or "."
    os.makedirs(dir_name, mode=0o700, exist_ok=True)

    flags = (
        os.O_WRONLY | os.O_APPEND | os.O_CREAT |
        getattr(os, "O_NOFOLLOW", 0) |
        getattr(os, "O_BINARY", 0)
    )
    fd = os.open(path, flags, 0o600)
    try:
        data = (json.dumps(line, separators=(",", ":")) + "\n").encode("utf-8")
        os.write(fd, data)
    finally:
        os.close(fd)


def read(path: str):
    """Return (valid_lines, bad_count). Missing file yields ([],0)."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = f.readlines()
    except FileNotFoundError:
        return [], 0

    good, bad = [], 0
    for raw_line in raw:
        line = raw_line.rstrip("\n")
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
            if not isinstance(obj, dict):
                raise ValueError
            _validate_line(obj)
        except Exception:
            bad += 1
        else:
            good.append(obj)
    return good, bad


def report(lines):
    """Aggregate *lines* into per‑(class,engine) reports."""
    groups = {}
    for ln in lines:
        key = (ln["class"], ln["engine"])
        groups.setdefault(key, []).append(ln)

    out = []
    for (cls, eng), grp in sorted(groups.items()):
        cases = [ln["case"] for ln in grp]
        try:
            verdict = score.verdict(cls, cases)
        except ValueError as exc:
            verdict = {
                "passes": False,
                "cases": len(cases),
                "needed": None,
                "quality": None,
                "dangerous": None,
                "why": str(exc),
            }

        farm_sec = statistics.mean([ln["farm_seconds"] for ln in grp])
        base_sec = statistics.mean([ln["base_seconds"] for ln in grp])
        saved_usd = sum(ln["base_usd"] - ln["farm_usd"] for ln in grp)

        unsettled = sum(1 for ln in grp if ln.get("settled") is False)
        if unsettled:                 # a disagreement nobody settled may be a dangerous miss: the pair cannot pass
            verdict = dict(verdict, passes=False,
                           why="%d unsettled disagreement(s) between the farm and the baseline." % unsettled)

        out.append({
            "class": cls,
            "engine": eng,
            "passes": verdict["passes"],
            "cases": len(grp),
            "needed": verdict["needed"],
            "quality": verdict["quality"],
            "dangerous": verdict["dangerous"],
            "why": verdict["why"],
            "farm_seconds": farm_sec,
            "base_seconds": base_sec,
            "saved_usd": saved_usd,
        })
    return out
