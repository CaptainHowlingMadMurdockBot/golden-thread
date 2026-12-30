"""Plan and apply repairs to trusted gt MCP plugin installation paths.

A session started before an install keeps its MCP servers running from the old folder, so a running server is not
proof of where trust belongs: when a directory marketplace registers a folder for a plugin, only that folder is ever
proposed. Stale servers are named for the user to stop; this tool never stops, signals or starts a process."""

import errno
import json
import os
import stat
import sys
import time
import uuid


_SERVERS = (
    ("vault", "gt", "gt_vault_mcp.py"),
    ("lotr", "gt-lotr", "lotr_mcp.py"),
)


def _plugins_path(plugins_file):
    if plugins_file is None:
        plugins_file = "~/.claude/plugins/installed_plugins.json"
    return os.path.expanduser(os.fspath(plugins_file))


def _read_json(path):
    with open(path, "r", encoding="utf-8") as stream:
        return json.load(stream)


def _matches(document, plugin):
    """(key, value) of every installed_plugins key for plugin, from any marketplace."""
    if not isinstance(document, dict):
        return
    plugins = document.get("plugins", {})
    if not isinstance(plugins, dict):
        return
    for key, value in plugins.items():
        if isinstance(key, str) and key.split("@", 1)[0] == plugin:
            yield key, value


def _entries(document, plugin):
    for _, value in _matches(document, plugin):
        entries = value if isinstance(value, list) else [value]
        for entry in entries:
            if isinstance(entry, dict):
                yield entry


def _trusted(document, plugin):
    paths = (entry.get("installPath") for entry in _entries(document, plugin))
    return [os.path.realpath(path) for path in paths if isinstance(path, str) and path]


def _canonical(path):
    return os.path.normcase(os.path.realpath(path))


def _marketplace_folders(root, plugin):
    """The folders the marketplace at root lists for plugin. Raises when any of them cannot be relied on."""
    if not isinstance(root, str) or not os.path.isabs(root):
        raise ValueError("no install location")
    listing = _read_json(os.path.join(root, ".claude-plugin", "marketplace.json"))
    sources = [entry.get("source") for entry in listing["plugins"]
               if isinstance(entry, dict) and entry.get("name") == plugin]
    if not sources:
        raise ValueError("plugin not listed")
    real_root = _canonical(root)
    folders = []
    for source in sources:
        if not isinstance(source, str) or not source:
            raise ValueError("no source folder")
        folder = _canonical(os.path.join(root, source))
        if os.path.commonpath([real_root, folder]) != real_root:
            raise ValueError("source leaves the marketplace folder")
        folders.append(folder)
    return folders


def _registered(path, document, plugin):
    """(refused, folder) from the known_marketplaces.json beside the plugins file at path.

    folder is the one folder directory marketplaces register for plugin, or None when nothing registers one.
    refused means there is a registration that cannot be relied on, so nothing may be proposed."""
    known_path = os.path.join(os.path.dirname(os.path.abspath(path)), "known_marketplaces.json")
    try:
        known = _read_json(known_path)
    except FileNotFoundError:
        return os.path.islink(known_path), None
    except Exception:
        return True, None
    folders = set()
    try:
        if not isinstance(known, dict):
            raise ValueError("not an object")
        for key, _ in _matches(document, plugin):
            market = key.partition("@")[2]
            if market not in known:
                continue
            kind = known[market]["source"]["source"]
            if not isinstance(kind, str):
                raise ValueError("no source kind")
            if kind == "directory":
                folders.update(_marketplace_folders(known[market]["installLocation"], plugin))
    except Exception:
        return True, None
    if len(folders) > 1:
        return True, None
    return False, folders.pop() if folders else None


def _processes(procs):
    try:
        if procs is None:
            import gt_mcp_registration
            procs = gt_mcp_registration.discover_servers()
        elif callable(procs):
            procs = procs()
        return list(procs)
    except Exception:
        return []


def _servers(processes, script):
    """(pid, script_path, running_dir, its comparison form, its resolved path) per process running script."""
    for process in processes:
        try:
            pid, script_path = process
            script_path = os.fspath(script_path)
            if os.path.basename(script_path) != script:
                continue
            running_dir = os.path.dirname(os.path.dirname(os.path.abspath(script_path)))
            resolved = os.path.realpath(running_dir)
        except (TypeError, ValueError, OSError):
            continue
        yield pid, script_path, running_dir, os.path.normcase(resolved), resolved


def _load(plugins_file):
    path = _plugins_path(plugins_file)
    try:
        return path, _read_json(path)
    except (OSError, ValueError):
        return path, {}


def plan(plugins_file=None, procs=None):
    path, document = _load(plugins_file)
    return _plan(path, document, _processes(procs))


def _plan(path, document, processes):
    result = []
    for server_id, plugin, script in _SERVERS:
        refused, registered = _registered(path, document, plugin)
        if refused:
            continue
        servers = list(_servers(processes, script))
        # With nothing registered, servers that disagree give no way to tell which folder is current.
        if registered is None and len({server[3] for server in servers}) != 1:
            continue

        trusted = _trusted(document, plugin)
        expected = {
            os.path.realpath(os.path.join(directory, "scripts", script))
            for directory in trusted
        }
        trusted_folders = {os.path.normcase(directory) for directory in trusted}
        # The resolved folder is what gets proposed: an alias could be repointed after apply wrote it.
        for _, script_path, _, folder, running_dir in servers:
            if registered is not None and folder != registered:
                continue
            try:
                if folder in trusted_folders or os.path.realpath(script_path) in expected:
                    continue
                if not os.path.isfile(os.path.join(running_dir, "scripts", script)):
                    continue
            except (ValueError, OSError):
                continue
            trusted_dir = trusted[0] if trusted else ""
            result.append({
                "id": server_id,
                "plugin": plugin,
                "script": script,
                "running_dir": running_dir,
                "trusted_dir": trusted_dir,
                "text": (
                    "Change the trusted folder from {!r} to {!r} so the unlock "
                    "authority trusts the running server's folder."
                ).format(trusted_dir, running_dir),
            })
            break
    return result


def _printable(value):
    if not isinstance(value, str):
        return ""
    return "".join(char if char.isprintable() else "?" for char in value)


def _read_record(path):
    """The object in the record at path, or None when path is not itself a regular file (a link is never
    followed). Raises when a regular record cannot be read."""
    try:
        named = os.lstat(path)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(named.st_mode):
        return None
    # Nonblocking, so a FIFO swapped in after the check cannot hang the open.
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError as error:
        if error.errno == errno.ELOOP:
            return None
        raise
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(named, opened):
            return None
        with os.fdopen(fd, "r", encoding="utf-8", closefd=False) as stream:
            data = json.load(stream)
    finally:
        os.close(fd)
    if not isinstance(data, dict):
        raise ValueError("not an object")
    return data


def _holder(pid, ancestry, sessions_dir):
    """(holder_pid, session name, session id) of whatever started the server pid."""
    try:
        if ancestry is None:
            from gt_ipc import ancestry
        above = [info["pid"] for info in ancestry(pid)][1:]
    except Exception:
        return None, "", ""
    for parent in above:
        if type(parent) is not int:
            continue
        try:
            data = _read_record(os.path.join(sessions_dir, "%d.json" % parent))
        except Exception:
            return parent, "", ""
        if data is not None:
            return parent, _printable(data.get("name")), _printable(data.get("sessionId"))
    return (above[0] if above else None), "", ""


def stale_servers(plugins_file=None, procs=None, ancestry=None, sessions_dir=None):
    """Running servers that are not from the current install, with who holds each. Reads only."""
    path, document = _load(plugins_file)
    processes = _processes(procs)
    if sessions_dir is None:
        sessions_dir = "~/.claude/sessions"
    sessions_dir = os.path.expanduser(os.fspath(sessions_dir))
    result = []
    for server_id, plugin, script in _SERVERS:
        _, registered = _registered(path, document, plugin)
        trusted = {os.path.normcase(directory) for directory in _trusted(document, plugin)}
        servers = list(_servers(processes, script))
        split = len({server[3] for server in servers}) > 1
        for pid, _, running_dir, folder, _ in servers:
            if registered is not None:
                stale = folder != registered
            else:
                stale = split and folder not in trusted
            if not stale:
                continue
            holder_pid, session, session_id = _holder(pid, ancestry, sessions_dir)
            result.append({
                "id": server_id,
                "plugin": plugin,
                "pid": pid,
                "running_dir": running_dir,
                "holder_pid": holder_pid,
                "session": session,
                "session_id": session_id,
            })
    return result


def _write_exclusive(path, data, mode):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), mode)
    try:
        os.fchmod(fd, mode)
        view = memoryview(data)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise OSError("short write")
            view = view[written:]
    except BaseException:
        os.close(fd)
        try:
            os.unlink(path)
        except OSError:
            pass
        raise
    else:
        os.close(fd)


def apply(ids, plugins_file=None, procs=None, backup_dir=None, now=None):
    # One snapshot is read, planned from and rewritten; a file that changed meanwhile is left alone.
    path = _plugins_path(plugins_file)
    with open(path, "rb") as stream:
        original = stream.read()
        mode = stat.S_IMODE(os.fstat(stream.fileno()).st_mode)
    document = json.loads(original)
    items = _plan(path, document, _processes(procs))
    available = {item["id"]: item for item in items}
    if (not isinstance(ids, list) or not ids
            or any(not isinstance(server_id, str) or server_id not in available
                   for server_id in ids)
            or len(set(ids)) != len(ids)):
        raise ValueError("ids must be a non-empty list of distinct planned repair ids")

    chosen = [available[server_id] for server_id in ids]
    for item in chosen:
        for entry in _entries(document, item["plugin"]):
            entry["installPath"] = item["running_dir"]

    # Serialize before creating any files, so invalid data cannot leave a backup.
    encoded = json.dumps(document, indent=2).encode("utf-8")
    directory = os.path.dirname(os.path.abspath(path))
    if backup_dir is None:
        backup_dir = directory
    else:
        backup_dir = os.path.expanduser(os.fspath(backup_dir))
    timestamp = time.strftime(
        "%Y%m%d-%H%M%S", time.localtime(time.time() if now is None else now)
    )
    backup = os.path.join(backup_dir, "installed_plugins.json.bak-" + timestamp)
    _write_exclusive(backup, original, 0o600)

    temporary = os.path.join(directory, ".installed_plugins.json.tmp-" + uuid.uuid4().hex)
    try:
        _write_exclusive(temporary, encoded, mode)
        # Accepted limit: an installer writing between this comparison and the replace is overwritten.
        with open(path, "rb") as stream:
            current = stream.read()
        if current != original:
            os.unlink(backup)
            raise ValueError("installed_plugins.json changed during the repair; nothing was written, run plan again")
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass

    return {
        "changed": [item["plugin"] for item in chosen],
        "backup": backup,
        "next": "Please restart Claude Code or reconnect the MCP servers, then run the doctor to confirm.",
    }


def main(argv=None, plugins_file=None, procs=None):
    if argv is None:
        argv = sys.argv[1:]
    if argv == ["plan"] or argv == ["plan", "--json"]:
        processes = _processes(procs)
        items = plan(plugins_file=plugins_file, procs=processes)
        as_json = len(argv) == 2
        if as_json:
            print(json.dumps(items))
        elif items:
            for item in items:
                print(item["id"], item["text"])
        else:
            print("nothing to repair")
        for row in stale_servers(plugins_file=plugins_file, procs=processes):
            print(
                "stale {} server: pid {} runs from {!r}, held by pid {}, session {!r}, id {!r}; "
                "stop that session yourself, then run plan again.".format(
                    row["id"], row["pid"], row["running_dir"],
                    "unknown" if row["holder_pid"] is None else row["holder_pid"],
                    row["session"], row["session_id"]),
                file=sys.stderr if as_json else sys.stdout,
            )
        return 0
    if len(argv) == 3 and argv[0:2] == ["apply", "--ids"]:
        try:
            result = apply(argv[2].split(","), plugins_file=plugins_file, procs=procs)
        except ValueError as error:
            print(str(error))
            return 1
        print(json.dumps(result))
        return 0
    print("usage: gt_mcp_repair.py plan [--json] | apply --ids vault,lotr")
    return 2


if __name__ == "__main__":
    sys.exit(main())
