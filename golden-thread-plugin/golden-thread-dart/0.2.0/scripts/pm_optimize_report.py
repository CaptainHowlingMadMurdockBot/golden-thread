"""Post-mortem: the optimization report as text (what dart_optimize.py prints and saves as report.md).

`render(data)` is a pure function of the snapshot data: the input line, the funnel (every stage, zeros included),
the ranked findings in the order given, and what the alert step decided. No line is wider than WIDTH."""

import textwrap

WIDTH = 100
NAMES_SHOWN = 3


def _percent(part, whole):
    return "%d%%" % round(100.0 * part / whole) if whole else "0%"


def _classes(by_class):
    if not by_class:
        return "-"
    return ", ".join("%s %d" % (name, count) for name, count in sorted(by_class.items(), key=lambda kv: (-kv[1], kv[0])))


def _wrap(text, indent):
    return textwrap.wrap(text, WIDTH, initial_indent=indent, subsequent_indent=indent, break_long_words=True,
                         break_on_hyphens=False) or [indent.rstrip()]


def _window(name, counts):
    return "%s: %d rows, %d rounds, %d answered, %d passed, $%.2f" % (
        name, counts.get("rows", 0), counts.get("rounds", 0), counts.get("answered", 0), counts.get("passed", 0),
        counts.get("usd", 0) or 0)


def _value(metric, value):
    if metric == "share" and isinstance(value, (int, float)):
        return "%.1f%%" % (100.0 * value)
    return "%s" % (value,)


def _finding(finding):
    lines = ["%s %s: %d rounds, $%.2f, %s tokens" % (finding.get("id", "-"), finding.get("rule", ""),
                                                      finding.get("rounds", 0), finding.get("usd", 0) or 0,
                                                      "{:,}".format(finding.get("tokens", 0) or 0))]
    lines += _wrap(finding.get("suggestion", ""), "   ")
    evidence = ", ".join("%s %s" % (e.get("metric"), _value(e.get("metric"), e.get("value")))
                         for e in finding.get("evidence") or [])
    if evidence:
        lines += _wrap("evidence: " + evidence, "   ")
    names = finding.get("names") or []
    if len(names) > NAMES_SHOWN:
        lines += _wrap("%d names, the first: %s (all of them are in optimize.json)"
                       % (len(names), ", ".join(names[:NAMES_SHOWN])), "   ")
    elif names:
        lines += _wrap("names: " + ", ".join(names), "   ")
    return lines


def _alerts(alerts):
    if alerts is None:
        return ["Alerts: off (no --alert). Nothing was sent and no alert was recorded."]
    n_points = round(100 * alerts.get("growth", 0.05))
    header_text = "Alerts planned (one for each finding; again only when its share is %d points above its lowest since). alerts.json holds what was recorded:" % n_points
    lines = _wrap(header_text, "")
    if alerts.get("skipped"):
        lines += _wrap("None sent: " + alerts["skipped"] + ".", "  ")
    for item in alerts.get("items") or []:
        told = "alert" if item.get("action") == "alert" else "no alert"
        lines += _wrap("%s %s: %s (%s)" % (item.get("id", "-"), item.get("subject", ""), told, item.get("why", "")), "  ")
        if item.get("action") == "alert" and item.get("message"):
            lines += _wrap(item["message"], "     ")
    if not alerts.get("items") and not alerts.get("skipped"):
        lines.append("  No finding, so no alert.")
    sending = any(item.get("action") == "alert" for item in alerts.get("items") or [])
    if sending and not alerts.get("phone"):
        lines.append("  No phone can receive these alerts:")
        lines += _wrap(alerts.get("phone_why") or "the reason is not known", "     ")
        lines += _wrap("They are recorded here%s." % (" and shown in the gt console on this Mac"
                                                      if alerts.get("console") else " only"), "  ")
    elif sending:
        lines += _wrap("A paired phone has alerts on: it is told through gt's notifications (gt sends the phone "
                       "fixed words only; the sentences above show in the gt console).", "  ")
    return lines


def render(data):
    inputs, counts = data.get("inputs") or {}, data.get("counts") or {}
    funnel = data.get("funnel") or []
    total = sum(s.get("rows", 0) for s in funnel)
    kept = sum(s.get("rows", 0) for s in funnel if s.get("stage") == "kept")
    unknown = sum(s.get("rows", 0) for s in funnel if s.get("stage") == "unknown")
    lines_count = inputs.get("lines", 0)
    now_rows = (counts.get("now") or {}).get("rows", 0)
    before_rows = (counts.get("before") or {}).get("rows", 0)
    unreadable = inputs.get("unreadable", 0)
    no_time = inputs.get("no_time", 0)
    outside = max(0, lines_count - now_rows - before_rows - unreadable - no_time)
    coverage_text = "Coverage: %d lines read; %d rows in this window, %d in the one before, %d outside both, %d unreadable, %d without a time." % (
        lines_count, now_rows, before_rows, outside, unreadable, no_time)
    coverage_lines = _wrap(coverage_text, "")
    first_line = "DART post-mortem to %s (%s days): %d submissions, %d unreadable lines, %d with no time" % (
        inputs.get("until", "?"), inputs.get("days", "?"), now_rows,
        unreadable, no_time)
    lines = [first_line] + coverage_lines + [_window("now", counts.get("now") or {}), _window("before", counts.get("before") or {}), "",
             "How far the submissions got:"]
    width = max([len(s.get("stage", "")) for s in funnel] or [0])
    for s in funnel:
        head = "  %-*s %5d  " % (width, s.get("stage", ""), s.get("rows", 0))
        body = textwrap.wrap(_classes(s.get("by_class")), WIDTH - len(head)) or ["-"]
        lines.append(head + body[0])
        lines += [" " * len(head) + more for more in body[1:]]
    not_kept = total - kept - unknown
    lines.append("%d of %d submissions (%s) were not kept." % (not_kept, total, _percent(not_kept, total)))
    if unknown:
        lines.append("%d more have an unknown outcome." % unknown)
    before = [s.get("rows", 0) for s in data.get("funnel_before") or []]
    if before:
        lines.append("before: %s = %d" % (" / ".join("%d" % n for n in before), sum(before)))
    landing = data.get("landing")
    if isinstance(landing, str) and landing:
        lines += _wrap(landing, "")
    lines.append("")
    findings = data.get("findings") or []
    if findings:
        lines.append("Findings, most rounds first:")
        for finding in findings:
            lines += _finding(finding)
        lines.append("Covered: %d of the %d rounds that did not pass." % (data.get("covered", 0), data.get("not_passed", 0)))
        lines += _wrap("`rounds` is what the rule matched: an upper bound on what a fix could touch, "
                       "not a predicted saving.", "")
    else:
        lines.append("No finding crossed its threshold in this window.")
    lines.append("")
    lines += _alerts(data.get("alerts"))
    return "\n".join(lines) + "\n"
