NO_PROJECT = "No Project"


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _valid_rows(rows):
    valid = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        if not _is_int(row.get('pid')) or not _is_int(row.get('ppid')):
            continue
        valid.append(row)
    return valid


def _is_session_root(row, rows_by_pid):
    if row.get('name') != 'claude':
        return False
    seen = set()
    current = row
    while True:
        if current['pid'] in seen:
            return True
        seen.add(current['pid'])
        parent = rows_by_pid.get(current['ppid'])
        if parent is None:
            return True
        if parent.get('name') == 'claude':
            return False
        current = parent


def _build_children(rows, pid, placed_pids):
    children = []
    for row in rows:
        if row['ppid'] != pid:
            continue
        if row['pid'] in placed_pids or row['pid'] == pid:
            continue
        placed_pids.add(row['pid'])
        children.append({
            'pid': row['pid'],
            'ppid': row['ppid'],
            'name': row['name'],
            'children': _build_children(rows, row['pid'], placed_pids),
        })
    children.sort(key=lambda c: c['pid'])
    return children


def group_processes(rows, project_for):
    if not isinstance(rows, list):
        return []

    valid = _valid_rows(rows)
    rows_by_pid = {}
    for row in valid:
        rows_by_pid.setdefault(row['pid'], row)

    groups = []
    by_project = {}
    placed_pids = set()

    for row in valid:
        if not _is_session_root(row, rows_by_pid):
            continue
        if row['pid'] in placed_pids:
            continue
        placed_pids.add(row['pid'])
        session = {
            'pid': row['pid'],
            'name': row['name'],
            'cwd': row.get('cwd'),
            'children': _build_children(valid, row['pid'], placed_pids),
        }
        project = row.get('project')                    # what the session registered wins; the folder is the fallback
        if not isinstance(project, str) or not project.strip():
            try:
                project = project_for(session['cwd'])
            except Exception:
                project = None
        if not isinstance(project, str) or not project.strip():
            project = NO_PROJECT
        else:
            project = project.strip()
        by_project.setdefault(project, []).append(session)

    for project, sessions in by_project.items():
        sessions.sort(key=lambda s: s['pid'])
        groups.append({'project': project, 'sessions': sessions})

    groups.sort(key=lambda g: (g['project'] == NO_PROJECT, g['project']))
    return groups
