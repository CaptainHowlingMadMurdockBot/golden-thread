"""One sealed file per live session, for the phone page.

Rules (the owner's):
- A session's folder is named by a keyed hash (HMAC of the pairing key over
  the session id), never by the session's name or id.
- A file holds the newest EVENTS (100) events of the session's window and at
  most 64 KiB; when it is larger the oldest events are dropped first and the
  file says `truncated`.
- Writing stops when the session closes; its folder is deleted 24 hours
  later; a revoke deletes everything of that phone at once.
- GitHub ("away") is written only while the phone page is looked at.
- Each server ("away" = GitHub, "home" = the owner's own server) has its own
  pace and hourly budget; one failing rests alone and does not stop the other.
- What each server holds is recorded on this machine BEFORE the first write,
  so that nothing written can be forgotten and left behind.
- The key, session ids and content are never logged and never raised.

Python standard library only; nothing of gt is imported.
"""

import hashlib
import hmac
import json
import math
import os
import re
import tempfile

MAX_SESSIONS = 10
EVENTS = 100  # the newest events kept per file
FILE_MAX = 64 * 1024
GAP = 20
IDLE_GAP = 60
PER_PASS = 2
PER_HOUR = {"away": 60, "home": 240}
RETRY = 60
KEEP = 24 * 3600

_SERVERS = ("home", "away")
_HEX16 = re.compile(r"[0-9a-f]{16}")
_HEX32 = re.compile(r"[0-9a-f]{32}")
_FOLDER_LABEL = b"gt-phone-session-folder/1\0"
_MSG_PUT = "phone: session feed"
_MSG_DELETE = "phone: remove session feed"


def _is16(value):
    return isinstance(value, str) and _HEX16.fullmatch(value) is not None


def _is32(value):
    return isinstance(value, str) and _HEX32.fullmatch(value) is not None


def _is_time(value):
    if value is None:
        return True
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(value)


def folder_name(key, sid):
    """The folder of a session: a keyed hash, never the id itself."""
    if not _is16(sid):
        raise ValueError("bad session id")
    if isinstance(key, str):
        key = key.encode("utf-8")
    if not isinstance(key, (bytes, bytearray)):
        raise ValueError("bad key")
    mac = hmac.new(bytes(key), _FOLDER_LABEL + sid.encode("ascii"), hashlib.sha256)
    return mac.hexdigest()[:32]


def file_path(pid, folder):
    """The path of a session's file on a server."""
    if not _is16(pid):
        raise ValueError("bad pairing id")
    if not _is32(folder):
        raise ValueError("bad folder name")
    return "phone/out/%s/%s/feed.json" % (pid, folder)


class SessionFiles:
    def __init__(self, path, clock, error):
        self._path = path
        self._clock = clock
        self._error = error
        self._pairs = self._load()
        self._mem = {}  # (pid, sid, server) -> dict
        self._writes = {name: [] for name in PER_HOUR}
        self._rest = {name: 0 for name in PER_HOUR}

    # ---- the record -------------------------------------------------

    def _load(self):
        try:
            with open(self._path, "rb") as handle:
                data = json.loads(handle.read().decode("utf-8"))
            if not isinstance(data, dict):
                return {}
            version = data.get("v")
            if isinstance(version, bool) or version != 1:
                return {}
            raw = data.get("pairs")
            if not isinstance(raw, dict):
                return {}
            pairs = {}
            for pid, folders in raw.items():
                if not _is16(pid) or not isinstance(folders, dict):
                    continue
                clean = {}
                for folder, entry in folders.items():
                    if not _is32(folder) or not isinstance(entry, dict):
                        continue
                    sid = entry.get("sid")
                    closed = entry.get("closed")
                    home = entry.get("home")
                    away = entry.get("away")
                    if not _is16(sid):
                        continue
                    if not (_is_time(closed) and _is_time(home) and _is_time(away)):
                        continue
                    clean[folder] = {
                        "sid": sid,
                        "closed": closed,
                        "home": home,
                        "away": away,
                    }
                if clean:
                    pairs[pid] = clean
            return pairs
        except Exception:
            return {}

    def _save(self):
        """Atomic save; True on success, False on failure. Never raises."""
        tmp = None
        try:
            parent = os.path.dirname(os.path.abspath(self._path))
            if not os.path.isdir(parent):
                os.makedirs(parent, mode=0o700, exist_ok=True)
            data = json.dumps({"v": 1, "pairs": self._pairs}).encode("utf-8")
            fd, tmp = tempfile.mkstemp(prefix=".gt-session-files-", dir=parent)
            try:
                try:
                    os.fchmod(fd, 0o600)
                except (AttributeError, OSError):
                    pass
                view = memoryview(data)
                while view:
                    done = os.write(fd, view)
                    view = view[done:]
                try:
                    os.fsync(fd)
                except OSError:
                    pass
            finally:
                os.close(fd)
            os.replace(tmp, self._path)
            return True
        except Exception:
            if tmp is not None:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
            return False

    def keep_record(self):
        """Write the record as this object knows it, over one another process saved meanwhile."""
        return self._save()

    def pairs(self):
        return list(self._pairs)

    # ---- live and closed --------------------------------------------

    def note_live(self, pid, live):
        folders = self._pairs.get(pid)
        if not folders:
            return
        now = self._clock()
        alive = set(s for s in (live or ()) if isinstance(s, str))
        changed = False
        for entry in folders.values():
            if entry["sid"] in alive:
                if entry["closed"] is not None:
                    entry["closed"] = None
                    changed = True
            elif entry["closed"] is None:
                entry["closed"] = now
                changed = True
        if changed:
            self._save()

    # ---- what to write now ------------------------------------------

    def _recent_writes(self, server, now):
        kept = [w for w in self._writes[server] if now - w < 3600]
        self._writes[server] = kept
        return len(kept)

    def due(self, pid, server, order, shown):
        if server not in PER_HOUR:
            return []
        if server == "away" and not shown:
            return []
        now = self._clock()
        if now < self._rest[server]:
            return []
        if self._recent_writes(server, now) >= PER_HOUR[server]:
            return []
        gap = GAP if shown else IDLE_GAP
        fresh = []
        waiting = []
        seen = set()
        for place, sid in enumerate(list(order or ())[:MAX_SESSIONS]):
            if not _is16(sid) or sid in seen:
                continue
            seen.add(sid)
            mem = self._mem.get((pid, sid, server))
            tried = mem.get("tried") if mem else None
            if tried is None:
                fresh.append(sid)
            elif now - tried >= gap:
                waiting.append((tried, place, sid))
        waiting.sort()
        room = PER_HOUR[server] - self._recent_writes(server, now)
        return (fresh + [item[2] for item in waiting])[:min(PER_PASS, room)]

    # ---- writing ----------------------------------------------------

    def write(self, t, pid, key, server, sid, doc, seal):
        try:
            return self._write(t, pid, key, server, sid, doc, seal)
        except Exception:
            return "failed"

    def _write(self, t, pid, key, server, sid, doc, seal):
        if server not in PER_HOUR or not isinstance(doc, dict):
            return "failed"
        now = self._clock()
        try:
            folder = folder_name(key, sid)
            path = file_path(pid, folder)
        except Exception:
            return "failed"

        # A closed session is not written any more.
        known = (self._pairs.get(pid) or {}).get(folder)
        if known is not None and known.get("closed") is not None:
            return "failed"

        mem = self._mem.setdefault((pid, sid, server), {})
        mem["tried"] = now

        try:
            copy = dict(doc)
            events = doc.get("events")
            events = [] if events is None else list(events)
            # Keep the newest EVENTS events; the size limit below does the rest.
            cut = len(events) > EVENTS
            if cut:
                events = events[-EVENTS:]
            copy["events"] = []
            copy["truncated"] = True if cut else bool(doc.get("truncated"))
            sizes = [len(json.dumps(e).encode("utf-8")) for e in events]
            count = len(sizes)
            total = (len(json.dumps(copy).encode("utf-8")) + sum(sizes)
                     + 2 * max(count - 1, 0))
            first = 0
            if total > FILE_MAX and count:
                copy["truncated"] = True
                total = (len(json.dumps(copy).encode("utf-8")) + sum(sizes)
                         + 2 * max(count - 1, 0))
                while first < count:
                    total -= sizes[first]
                    first += 1
                    if first < count:
                        total -= 2
                    if total <= FILE_MAX:
                        break
            copy["events"] = events[first:]
            data = json.dumps(copy).encode("utf-8")
            if len(data) > FILE_MAX:
                return "failed"
            bare = dict(copy)
            bare.pop("at", None)
            digest = hashlib.sha256(
                json.dumps(bare, sort_keys=True).encode("utf-8")).hexdigest()
        except Exception:
            return "failed"

        if mem.get("digest") is not None and mem.get("digest") == digest:
            return "same"

        # The hourly budget holds for write() as well as for due().
        if self._recent_writes(server, now) >= PER_HOUR[server]:
            return "failed"

        # The record first: nothing is put that the record does not know of.
        folders = self._pairs.get(pid)
        had_pid = folders is not None
        if folders is None:
            folders = self._pairs[pid] = {}
        entry = folders.get(folder)
        had_entry = entry is not None
        before = dict(entry) if had_entry else None
        if entry is None:
            entry = folders[folder] = {
                "sid": sid, "closed": None, "home": None, "away": None}
        entry["sid"] = sid
        entry[server] = now
        if not self._save():
            if had_entry:
                folders[folder] = before
            else:
                folders.pop(folder, None)
                if not had_pid and not folders:
                    self._pairs.pop(pid, None)
            return "failed"

        try:
            sealed = seal(key, "m2p", pid, path, data)
            try:
                sha = t.put(path, sealed, mem.get("sha"), _MSG_PUT)
            except self._error as exc:
                if getattr(exc, "rate", False):
                    raise
                got = t.get(path)
                held = got[1] if got is not None else None
                sha = t.put(path, sealed, held, _MSG_PUT)
        except Exception:
            self._rest[server] = now + RETRY
            return "failed"

        mem["digest"] = digest
        mem["sha"] = sha
        mem["at"] = int(now)
        mem["newest"] = copy.get("newest")
        mem["path"] = path
        self._writes[server].append(now)
        return "written"

    def index(self, pid, server):
        out = {}
        for (p, sid, s), mem in self._mem.items():
            if p != pid or s != server or mem.get("digest") is None:
                continue
            out[sid] = {
                "path": mem.get("path"),
                "at": mem.get("at"),
                "newest": mem.get("newest"),
            }
        return out

    # ---- deleting ---------------------------------------------------

    def _purge(self, parts, pid, now, wanted, heed_rest):
        folders = self._pairs.get(pid)
        if folders is None:
            return 0
        transports = {}
        for part in parts or ():
            try:
                name, transport = part
            except Exception:
                continue
            if name in _SERVERS:
                transports[name] = transport
        stopped = set()
        deleted = 0
        changed = False
        for folder in list(folders):
            entry = folders[folder]
            due = [s for s in _SERVERS
                   if entry[s] is not None and wanted(entry, s)]
            for s in due:
                if s not in transports or s in stopped:
                    continue
                if heed_rest and now < self._rest[s]:
                    continue
                t = transports[s]
                try:
                    path = file_path(pid, folder)
                    got = t.get(path)
                    if got is not None:
                        t.delete(path, got[1], _MSG_DELETE)
                        deleted += 1
                except Exception:
                    stopped.add(s)
                    self._rest[s] = now + RETRY
                    continue
                entry[s] = None
                self._mem.pop((pid, entry["sid"], s), None)
                changed = True
            if due and all(entry[s] is None for s in _SERVERS):
                del folders[folder]
                changed = True
        if not folders:
            self._pairs.pop(pid, None)
            changed = True
        if changed:
            self._save()
        return deleted

    def sweep(self, parts, pid, server, allowed):
        folders = self._pairs.get(pid)
        if not folders:
            return 0
        now = self._clock()
        verdict = {}

        def wanted(entry, s):
            sid = entry["sid"]
            if sid not in verdict:
                verdict[sid] = bool(allowed(sid))
            if not verdict[sid]:
                return True
            closed = entry["closed"]
            if closed is not None and now - closed >= KEEP:
                return True
            return s != server and now - entry[s] >= KEEP

        return self._purge(parts, pid, now, wanted, True)

    def drop(self, parts, pid):
        if pid not in self._pairs:
            return 0
        now = self._clock()
        return self._purge(parts, pid, now, lambda entry, s: True, False)
