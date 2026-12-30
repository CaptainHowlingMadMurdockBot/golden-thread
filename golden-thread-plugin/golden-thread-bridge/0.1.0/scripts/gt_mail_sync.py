"""gt_mail_sync: session mail between machines, as sealed files on a server.

It opens no connection itself: transports, keys, the local mailbox and the clock are passed in.
"""
import json
import os
import sys
import time
from datetime import datetime, timezone

try:
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None

try:
    import gt_bridge_core as ab
except ImportError:
    _here = os.path.dirname(os.path.abspath(__file__))
    if _here not in sys.path:
        sys.path.insert(0, _here)
    import gt_bridge_core as ab

FORMAT = "gt-session-mail/1"
KEEP_S = 7 * 86400
SEEN_S = 9 * 86400
REST_S = 900
MAX_TEXT = 15000
MAX_FILES = 50
MAX_BYTES = 128 * 1024

_FUTURE_S = 86400
_DOC_KEYS = {"format", "id", "from", "to", "session", "sender", "created", "text"}


class MailError(Exception):
    pass


class _Down(Exception):
    pass


def _is_endpoint(value):
    return isinstance(value, str) and ab.ENDPOINT_RE.match(value) is not None


def _is_label(value):
    return isinstance(value, str) and 1 <= len(value) <= 64 and value.isprintable()


def _is_text(value):
    return (isinstance(value, str) and 1 <= len(value) <= MAX_TEXT
            and ab.BAD_BODY.search(value) is None)


def _is_num(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _id_ts(item_id):
    dt = ab.id_time(item_id)
    return dt.timestamp() if dt is not None else 0.0


def _file_id(name):
    if not isinstance(name, str) or not name.endswith(".enc"):
        return None
    item_id = name[:-4]
    if ab.ID_RE.match(item_id) is None or ab.id_time(item_id) is None:
        return None
    return item_id


def _mail_key(pair):
    if isinstance(pair, str):
        pair = pair.encode()
    return ab._hkdf(pair, FORMAT)


def _as_bytes(data):
    if isinstance(data, str):
        return data.encode("utf-8")
    return data


class MailSync:
    def __init__(self, me, keys, servers, box, state_dir, clock=time.time):
        if not _is_endpoint(me):
            raise MailError("bad endpoint name")
        self.me = me
        self.keys = keys
        self.servers = list(servers)
        self.box = box
        self.state_dir = state_dir
        self.clock = clock
        self._state = {"v": 1, "seen": {}, "rest": {}}
        self._make_dir(self.state_dir)

    # ------------------------------------------------------------ files and state

    @staticmethod
    def _make_dir(path):
        os.makedirs(path, mode=0o700, exist_ok=True)
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass

    @staticmethod
    def _write_file(path, data):
        tmp = "%s.tmp-%s" % (path, os.urandom(4).hex())
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        try:
            try:
                view = memoryview(data)
                while view:
                    n = os.write(fd, view)
                    view = view[n:]
                try:
                    os.fsync(fd)
                except OSError:
                    pass
            finally:
                os.close(fd)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def _state_path(self):
        return os.path.join(self.state_dir, "state.json")

    def _load(self):
        state = {"v": 1, "seen": {}, "rest": {}}
        try:
            with open(self._state_path(), "rb") as f:
                raw = json.loads(f.read().decode("utf-8"))
            if isinstance(raw, dict):
                for key in ("seen", "rest"):
                    table = raw.get(key)
                    if isinstance(table, dict):
                        state[key] = {k: v for k, v in table.items()
                                      if isinstance(k, str) and _is_num(v)}
        except (OSError, ValueError, UnicodeDecodeError):
            pass
        self._state = state

    def _save(self):
        self._make_dir(self.state_dir)
        data = json.dumps(self._state, separators=(",", ":")).encode("utf-8")
        self._write_file(self._state_path(), data)

    def _prune(self):
        changed = False
        now = self.clock()
        seen = self._state["seen"]
        for item_id in [i for i, t in seen.items() if now - t > SEEN_S]:
            del seen[item_id]
            changed = True
        rest = self._state["rest"]
        for label in [l for l, t in rest.items() if t <= now]:
            del rest[label]
            changed = True
        return changed

    def _resting(self, label):
        return self._state["rest"].get(label, 0) > self.clock()

    def _failed(self, label, exc):
        if getattr(exc, "rate", False):
            self._state["rest"][label] = self.clock() + REST_S
            try:
                self._save()
            except OSError:
                pass

    # ------------------------------------------------------------ send

    def send(self, to, session, sender, text):
        if not _is_endpoint(to) or to == self.me:
            raise MailError("bad recipient")
        if not _is_label(session) or not _is_label(sender):
            raise MailError("bad session or sender name")
        if not _is_text(text):
            raise MailError("bad text")
        try:
            pair = self.keys.send_key(to)
        except (SystemExit, Exception):
            raise MailError("no key for this recipient") from None
        if not pair:
            raise MailError("no key for this recipient")
        try:
            key = _mail_key(pair)
        except Exception:
            raise MailError("unusable key") from None
        now = self.clock()
        item_id = ab.new_id(datetime.fromtimestamp(now, timezone.utc))
        doc = {"format": FORMAT, "id": item_id, "from": self.me, "to": to,
               "session": session, "sender": sender, "created": int(now), "text": text}
        try:
            sealed = ab.seal(doc, key)
        except ValueError:
            raise MailError("message too large") from None
        except Exception:
            raise MailError("could not seal the message") from None
        folder = os.path.join(self.state_dir, "outbox", to)
        self._make_dir(self.state_dir)
        self._make_dir(os.path.join(self.state_dir, "outbox"))
        self._make_dir(folder)
        self._write_file(os.path.join(folder, item_id + ".enc"), sealed.encode("ascii"))
        return item_id

    # ------------------------------------------------------------ flush

    def _outbox_files(self):
        base = os.path.join(self.state_dir, "outbox")
        found = []
        try:
            targets = sorted(os.listdir(base))
        except OSError:
            return []
        for to in targets:
            folder = os.path.join(base, to)
            if not _is_endpoint(to) or not os.path.isdir(folder):
                continue
            try:
                names = os.listdir(folder)
            except OSError:
                continue
            for name in names:
                item_id = _file_id(name)
                if item_id is None:
                    continue
                found.append((_id_ts(item_id), item_id, to, os.path.join(folder, name)))
        found.sort(key=lambda f: (f[0], f[1], f[2]))
        return [(i, to, p) for _ts, i, to, p in found]

    @staticmethod
    def _is_conflict(result=None, exc=None):
        if exc is not None:
            if getattr(exc, "conflict", False):
                return True
            text = ("%s %s" % (type(exc).__name__, exc)).lower()
            return "conflict" in text
        return isinstance(result, str) and result.lower() == "conflict"

    def _same_there(self, transport, path, data):
        try:
            got = transport.get(path)
        except Exception:
            return False
        if not got:
            return False
        return _as_bytes(got[0]) == data

    def _put_one(self, to, item_id, data):
        path = "mail/%s/%s.enc" % (to, item_id)
        for label, transport in self.servers:
            if self._resting(label):
                continue
            try:
                result = transport.put(path, data, None, "mail")
            except Exception as exc:
                if self._is_conflict(exc=exc) and self._same_there(transport, path, data):
                    return True
                self._failed(label, exc)
                continue
            if self._is_conflict(result=result):
                if self._same_there(transport, path, data):
                    return True
                continue
            return True
        return False

    def flush(self):
        self._load()
        sent = 0
        waiting = 0
        for item_id, to, local in self._outbox_files():
            ts = _id_ts(item_id)
            if self.clock() - ts > KEEP_S:
                try:
                    os.unlink(local)
                except OSError:
                    pass
                continue
            try:
                with open(local, "rb") as f:
                    data = f.read()
            except OSError:
                continue
            if self._put_one(to, item_id, data):
                try:
                    os.unlink(local)
                except OSError:
                    pass
                sent += 1
            else:
                waiting += 1
        return {"sent": sent, "waiting": waiting}

    # ------------------------------------------------------------ receive

    def _open_keys(self):
        """[(endpoint, mail key)]: every sender's current key, then the old keys, newest first."""
        out = []

        def add(table):
            if not isinstance(table, dict):
                return
            for endpoint in sorted(table, key=str):
                if not _is_endpoint(endpoint) or not table[endpoint]:
                    continue
                try:
                    out.append((endpoint, _mail_key(table[endpoint])))
                except Exception:
                    continue

        try:
            add(self.keys.recv_keys())
        except (SystemExit, Exception):
            pass
        try:
            old = self.keys.old_keys()
        except (SystemExit, Exception):
            old = None
        if isinstance(old, dict):
            def order(epoch):
                try:
                    return -int(epoch)
                except (TypeError, ValueError):
                    return 0
            for epoch in sorted(old, key=order):
                add(old[epoch])
        return out

    def _open(self, data, keys):
        if isinstance(data, bytes):
            try:
                token = data.decode("ascii")
            except UnicodeDecodeError:
                return None
        elif isinstance(data, str):
            token = data
        else:
            return None
        if not token.strip():
            return None
        now = self.clock()
        for endpoint, key in keys:
            try:
                plain, _age = ab.open_token(token, key, now)
            except Exception:
                continue
            return endpoint, plain
        return None

    def _valid_doc(self, plain, item_id, endpoint):
        try:
            doc = json.loads(plain.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None
        if not isinstance(doc, dict) or set(doc) != _DOC_KEYS:
            return None
        if doc["format"] != FORMAT or doc["id"] != item_id:
            return None
        if doc["to"] != self.me or not _is_endpoint(doc["from"]) or doc["from"] != endpoint:
            return None
        if not _is_label(doc["session"]) or not _is_label(doc["sender"]):
            return None
        if not isinstance(doc["created"], int) or isinstance(doc["created"], bool):
            return None
        if not _is_text(doc["text"]):
            return None
        return doc

    def _delete(self, label, transport, path, sha):
        try:
            transport.delete(path, sha, "mail")
        except Exception as exc:
            self._failed(label, exc)

    def _take(self, label, transport, item_id, name, sha, size, keys):
        """Handle one file. Returns "shown", "left", "dropped" or None. Raises _Down."""
        path = "mail/%s/%s" % (self.me, name)
        seen = self._state["seen"]
        if item_id in seen:
            self._delete(label, transport, path, sha)
            return None
        now = self.clock()
        ts = _id_ts(item_id)
        if now - ts > KEEP_S:
            self._delete(label, transport, path, sha)
            return "dropped"
        if ts - now > _FUTURE_S:
            return "left"
        if _is_num(size) and size > MAX_BYTES:
            return "left"
        try:
            got = transport.get(path)
        except Exception as exc:
            self._failed(label, exc)
            raise _Down() from None
        if not got:
            return None
        data = got[0]
        if len(got) > 1 and got[1] is not None:
            sha = got[1]
        if data is None:
            return None
        if len(data) > MAX_BYTES:
            return "left"
        opened = self._open(data, keys)
        if opened is None:
            return "left"
        endpoint, plain = opened
        doc = self._valid_doc(plain, item_id, endpoint)
        if doc is None:
            self._delete(label, transport, path, sha)
            return "dropped"
        seen[item_id] = now
        self._save()
        try:
            self.box.deliver(doc["from"], doc["session"], doc["sender"], doc["text"])
        except Exception:
            seen.pop(item_id, None)
            self._save()
            return "left"
        self._delete(label, transport, path, sha)
        return "shown"

    def receive(self):
        self._load()
        counts = {"shown": 0, "left": 0, "dropped": 0}
        keys = None
        folder = "mail/%s" % self.me
        for label, transport in self.servers:
            if self._resting(label):
                continue
            try:
                entries = transport.list_dir(folder)
            except Exception as exc:
                self._failed(label, exc)
                continue
            files = []
            for entry in entries or []:
                try:
                    name, sha, size = entry[0], entry[1], entry[2]
                except (TypeError, IndexError, KeyError):
                    continue
                if not isinstance(name, str):
                    continue
                name = name.rsplit("/", 1)[-1]
                item_id = _file_id(name)
                if item_id is None:
                    continue
                files.append((name, item_id, sha, size))
            files.sort(key=lambda f: f[0])
            counts["left"] += max(0, len(files) - MAX_FILES)
            for name, item_id, sha, size in files[:MAX_FILES]:
                if self._resting(label):
                    break
                if keys is None:
                    keys = self._open_keys()
                try:
                    result = self._take(label, transport, item_id, name, sha, size, keys)
                except _Down:
                    break
                if result is not None:
                    counts[result] += 1
        if self._prune():
            self._save()
        return counts

    # ------------------------------------------------------------ sync

    def sync(self):
        if fcntl is None:
            raise MailError("no file locking on this system")
        self._make_dir(self.state_dir)
        fd = os.open(os.path.join(self.state_dir, "lock"), os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return {"busy": True}
            try:
                result = dict(self.flush())
                result.update(self.receive())
                return result
            finally:
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
        finally:
            os.close(fd)
