"""Read-only checks of MCP server registration against installed plugins and refused registrations."""

import json
import os

PASS = 'PASS'
FAIL = 'FAIL'
NC = 'NOT-CHECKED'

_AUDIT_PATH = '~/.claude/golden-thread/unlock/audit.jsonl'
_PLUGINS_PATH = '~/.claude/plugins/installed_plugins.json'
_SCRIPTS = {'vault': 'gt_vault_mcp.py', 'lotr': 'lotr_mcp.py'}


def _register_records(audit_path=None):
    """Yield register_shim records, oldest first, from the audit tail."""
    with open(os.path.expanduser(audit_path or _AUDIT_PATH), 'rb') as audit:
        audit.seek(0, os.SEEK_END)
        start = max(0, audit.tell() - 262144)
        if start:
            audit.seek(start - 1)
            previous = audit.read(1)
        else:
            previous = b'\n'
        audit.seek(start)
        tail = audit.read(262144)
    if start and previous != b'\n':
        _, separator, tail = tail.partition(b'\n')
        if not separator:
            tail = b''

    for line in tail.splitlines():
        try:
            record = json.loads(line)
        except (ValueError, UnicodeError):
            continue
        if (isinstance(record, dict)
                and record.get('event') == 'register_shim'
                and type(record.get('subject')) is int):
            yield record


def discover_servers(audit_path=None, alive=None, script_of=None):
    """Find live matching servers in the tail of the unlock audit."""
    try:
        if alive is None or script_of is None:
            import gt_ipc
            if alive is None:
                alive = gt_ipc.pid_alive
            if script_of is None:
                script_of = gt_ipc.main_script

        latest = {}
        for record in _register_records(audit_path):
            role = record.get('role')
            if role in _SCRIPTS:
                latest[record['subject']] = role

        found = []
        for pid, role in latest.items():
            if alive(pid):
                script = script_of(pid)
                if script and os.path.basename(script) == _SCRIPTS[role]:
                    found.append((pid, script))
        return found
    except Exception:
        return []


def _plugin_dirs(name, plugins_file):
    """Return the trusted real paths, or an empty list on failure."""
    try:
        try:
            from gt_unlockd import installed_plugin_dirs
        except ImportError:
            path = os.path.expanduser(plugins_file or _PLUGINS_PATH)
            with open(path, 'r', encoding='utf-8') as source:
                plugins = json.load(source)['plugins']
            dirs = [
                entry['installPath']
                for key, entries in plugins.items()
                if key.startswith(name + '@')
                for entry in entries
            ]
        else:
            dirs = installed_plugin_dirs(name, plugins_file)
        return [os.path.realpath(os.path.expanduser(path)) for path in dirs]
    except Exception:
        return []


def check_registration(r, plugins_file=None, procs=None):
    """Add vault and LOTR registration rows to a doctor's report."""
    checks = (('vault', 'gt', 'vault'), ('lotr', 'gt-lotr', 'LOTR'))
    try:
        servers = discover_servers() if procs is None else (
            procs() if callable(procs) else procs
        )
        servers = list(servers)
        for pid, script in servers:
            os.path.basename(script)
            os.path.realpath(script)
    except Exception:
        for role, _, _ in checks:
            r.add('mcp-registration-' + role, NC,
                  'Could not inspect running MCP servers.')
        return

    try:
        newest = {record['subject']: record for record in _register_records()}
    except Exception:
        newest = {}

    for role, plugin, label in checks:
        script_name = _SCRIPTS[role]
        running = [(pid, script) for pid, script in servers
                   if os.path.basename(script) == script_name]
        row = 'mcp-registration-' + role
        if not running:
            r.add(row, NC, 'no {} MCP server is running in a session, so '
                  'nothing to compare'.format(label))
            continue

        trusted = _plugin_dirs(plugin, plugins_file)
        expected = {os.path.realpath(os.path.join(folder, 'scripts', script_name))
                    for folder in trusted}
        bad = [(pid, script) for pid, script in running
               if os.path.realpath(script) not in expected]
        if not bad:
            stale = [
                pid for pid, _ in running
                if newest.get(pid, {}).get('verdict') == 'deny'
                and newest[pid].get('reason') == 'not_the_installed_shim'
            ]
            if stale:
                why = (
                    '{} MCP server path matches the trusted folder, but this '
                    'server registered before the fix, so its writes are '
                    'refused: restart needed. Process IDs: {}. LOTR registers '
                    'only at startup, so restart the session or its MCP '
                    'servers.'
                ).format(label, ', '.join(str(pid) for pid in stale))
                r.add(row, FAIL, why)
                continue
            folders = sorted({os.path.dirname(os.path.dirname(
                os.path.realpath(script))) for _, script in running})
            r.add(row, PASS, '{} MCP server runs from the trusted folder: {}.'
                  .format(label, ', '.join(folders)))
            continue

        folders = sorted({os.path.dirname(os.path.dirname(
            os.path.realpath(script))) for _, script in bad})
        if trusted:
            authority = 'The unlock authority trusts: {}.'.format(
                ', '.join(trusted))
        else:
            authority = 'No trusted folder is recorded for the unlock authority.'
        refused = "gt's vault writes" if role == 'vault' else 'LOTR writes'
        why = (
            '{} MCP server runs from: {}. {} Because these folders differ, '
            '{} are refused. Bad process IDs: {}. Re-point the {} plugin '
            'install path to the folder it runs from (or reinstall from it) '
            'and restart the session or its MCP servers.'
        ).format(label, ', '.join(folders), authority, refused,
                 ', '.join(str(pid) for pid, _ in bad), plugin)
        r.add(row, FAIL, why)
