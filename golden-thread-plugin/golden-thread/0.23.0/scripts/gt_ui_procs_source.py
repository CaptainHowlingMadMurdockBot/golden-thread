import json, os, subprocess

def gather_rows(run=subprocess.run, sessions_dir=None):
    try:
        res = run(["ps", "-A", "-o", "pid=,ppid=,uid=,comm="], capture_output=True, text=True, timeout=10)
        if res.returncode != 0:
            return []
        rows = []
        my_uid = str(os.getuid())
        for line in res.stdout.splitlines():
            parts = line.split()
            if len(parts) < 4:
                continue
            try:
                pid = int(parts[0])
                ppid = int(parts[1])
                uid = parts[2]
            except ValueError:
                continue
            if uid != my_uid:
                continue
            name_full = " ".join(parts[3:])
            name = os.path.basename(name_full)
            rows.append({"pid": pid, "ppid": ppid, "name": name, "cwd": None, "project": None})
        
        claude_pids = sorted([r["pid"] for r in rows if r["name"] == "claude"])
        if claude_pids:
            try:
                lsof_res = run(["lsof", "-a", "-d", "cwd", "-Fn", "-p", ",".join(str(p) for p in claude_pids)],
                               capture_output=True, text=True, timeout=10)
                if lsof_res.returncode == 0:
                    cur_pid = None
                    for lline in lsof_res.stdout.splitlines():
                        if not lline:
                            continue
                        if lline.startswith('p'):
                            try:
                                cur_pid = int(lline[1:])
                            except ValueError:
                                cur_pid = None
                        elif lline.startswith('n') and cur_pid is not None:
                            cwd_path = lline[1:]
                            for r in rows:
                                if r["pid"] == cur_pid:
                                    r["cwd"] = cwd_path
                                    break
            except Exception:
                pass

        if sessions_dir is None:
            try:
                with open(os.path.expanduser("~/.claude/vault-config.json"), "r") as f:
                    cfg = json.load(f)
                vault_path = cfg.get("vault_path")
                if vault_path:
                    sessions_dir = os.path.join(vault_path, "Projects", "golden-thread", "sessions")
            except Exception:
                sessions_dir = None

        if sessions_dir and os.path.isdir(sessions_dir):
            md_files = sorted([f for f in os.listdir(sessions_dir) if f.endswith(".md")])
            pid_map = {}
            for fname in md_files:
                fpath = os.path.join(sessions_dir, fname)
                try:
                    with open(fpath, "r") as f:
                        content = f.read()
                    if not content.startswith("---"):
                        continue
                    lines = content.splitlines()
                    if len(lines) < 2:
                        continue
                    end_fm = -1
                    for i in range(1, len(lines)):
                        if lines[i] == "---":
                            end_fm = i
                            break
                    if end_fm == -1:
                        continue
                    entry = {}
                    for i in range(1, end_fm):
                        if ":" in lines[i]:
                            k, v = lines[i].split(":", 1)
                            entry[k.strip()] = v.strip()
                    if entry.get("status") == "active" and "pid" in entry and "project" in entry:
                        try:
                            p_val = int(entry["pid"])
                            proj_val = entry["project"]
                            if proj_val:
                                pid_map[p_val] = proj_val
                        except ValueError:
                            pass
                except Exception:
                    continue
            for r in rows:
                if r["pid"] in pid_map:
                    r["project"] = pid_map[r["pid"]]
        return rows
    except Exception:
        return []
