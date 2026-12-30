import sys
import os
import time
import json

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gt_farm_jobrecord

def sanitize(val):
    if val is None:
        return "None"
    if isinstance(val, (dict, list, bool, int, float)):
        s = json.dumps(val)
    else:
        s = str(val)
    
    res = []
    for c in s:
        if c.isprintable():
            res.append(c)
        else:
            if ord(c) < 256:
                res.append(f"\\x{ord(c):02x}")
            else:
                res.append(f"\\u{ord(c):04x}")
    return "".join(res)

def safe_print(*args):
    text = " ".join(str(a) for a in args)
    encoding = sys.stdout.encoding or 'ascii'
    try:
        print(text)
    except UnicodeEncodeError:
        print(text.encode('ascii', 'backslashreplace').decode('ascii'))

def do_list(job_dir):
    try:
        records = gt_farm_jobrecord.listing(job_dir)
    except gt_farm_jobrecord.RecordError:
        return 0
        
    for record in records:
        status = record.get("outcome") if record.get("state") == "finished" else "not finished"
        job_id = record.get("id")
        project = record.get("project") or "no project"
        engine = record.get("engine")
        route = record.get("route")
        outcome = record.get("outcome")
        reason = record.get("reason")
        out_reason = f"{outcome}/{reason}" if reason else str(outcome)
        
        safe_print(f"{sanitize(status)} {sanitize(job_id)} {sanitize(project)} {sanitize(engine)} {sanitize(route)} {sanitize(out_reason)}")
    return 0

def do_show(job_dir, job_id):
    try:
        record = gt_farm_jobrecord.read(job_dir, job_id)
    except gt_farm_jobrecord.RecordError:
        return 1
        
    for k, v in record.items():
        safe_print(f"{sanitize(k)}: {sanitize(v)}")
    return 0

def do_failures(job_dir, since_str):
    try:
        records = gt_farm_jobrecord.listing(job_dir)
    except gt_farm_jobrecord.RecordError:
        records = []
        
    if since_str.endswith('d'):
        try:
            delta = float(since_str[:-1]) * 86400
        except ValueError:
            return 1
    elif since_str.endswith('h'):
        try:
            delta = float(since_str[:-1]) * 3600
        except ValueError:
            return 1
    else:
        try:
            delta = float(since_str)
        except ValueError:
            return 1
            
    cutoff = time.time() - delta
    
    groups = {}
    for record in records:
        if record.get("state") != "finished":
            continue
        if record.get("outcome") == "done":
            continue
        ended = record.get("ended")
        if not isinstance(ended, (int, float)) or ended < cutoff:
            continue
            
        key = (record.get("reason"), record.get("engine"), record.get("route"))
        groups[key] = groups.get(key, 0) + 1
        
    REASON_HELP = {
        "engine_down": "Meaning: Engine unreachable. Next step: Check engine status.",
        "engine_refused": "Meaning: Engine rejected request. Next step: Check engine logs.",
        "engine_config": "Meaning: Engine misconfigured. Next step: Verify engine settings.",
        "spend_cap_reached": "Meaning: Spend cap reached. Next step: Increase limit.",
        "response_too_large": "Meaning: Response too large. Next step: Adjust max tokens.",
        "reply_withheld": "Meaning: Reply withheld by safety. Next step: Review prompt.",
        "broker_refused": "Meaning: Broker refused job. Next step: Check broker config."
    }
    
    for (reason, engine, route), count in sorted(groups.items(), key=lambda x: x[1], reverse=True):
        help_text = REASON_HELP.get(reason)
        if help_text:
            reason_str = f"{sanitize(reason)} ({help_text})"
        else:
            reason_str = sanitize(reason)
            
        safe_print(f"{count} {reason_str} {sanitize(engine)} {sanitize(route)}")
    return 0

def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]
    
    job_dir = os.path.expanduser("~/.claude/golden-thread/farm/jobs")
    
    parsed_args = []
    i = 0
    while i < len(argv):
        if argv[i] == "--dir":
            if i + 1 < len(argv):
                job_dir = argv[i+1]
                i += 2
            else:
                return 1
        else:
            parsed_args.append(argv[i])
            i += 1
            
    if not parsed_args:
        return 1
        
    cmd = parsed_args[0]
    if cmd == "list":
        return do_list(job_dir)
    elif cmd == "show":
        if len(parsed_args) < 2:
            return 1
        job_id = parsed_args[1]
        return do_show(job_dir, job_id)
    elif cmd == "failures":
        since_str = "7d"
        i = 1
        while i < len(parsed_args):
            if parsed_args[i] == "--since":
                if i + 1 < len(parsed_args):
                    since_str = parsed_args[i+1]
                    i += 2
                else:
                    return 1
            else:
                i += 1
        return do_failures(job_dir, since_str)
    else:
        return 1

if __name__ == "__main__":
    sys.exit(main())
