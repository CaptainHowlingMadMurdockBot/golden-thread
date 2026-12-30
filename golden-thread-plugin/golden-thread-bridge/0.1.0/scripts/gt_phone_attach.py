"""terminal sessions for the phone; no identifiers leave the Mac; locked folders are absent; the switch is asked on every call."""

import hashlib
import inspect
import os
import time


class SessionError(RuntimeError):
    pass


def _redact(val):
    if isinstance(val, str):
        if "-----BEGIN" in val and "PRIVATE KEY" in val:
            return "[redacted: private key]"
        return val
    elif isinstance(val, dict):
        return {k: _redact(v) for k, v in val.items()}
    elif isinstance(val, list):
        return [_redact(item) for item in val]
    elif isinstance(val, tuple):
        return tuple(_redact(item) for item in val)
    return val


class TerminalSessions:
    def __init__(self, attacher, enabled, clock=time.time):
        self._attacher = attacher
        self._enabled = enabled
        self._clock = clock
        self._sent_timestamps = {}
        self._offsets = {}
        self._events_history = {}
        self._context_pcts = {}

    def _is_enabled(self) -> bool:
        try:
            return self._enabled() is True
        except Exception:
            return False

    def _is_locked(self, cwd: str) -> bool:
        if not cwd:
            return True
        try:
            curr = os.path.realpath(cwd)
        except Exception:
            return True
        while True:
            if os.path.exists(os.path.join(curr, ".gt-locked")):
                return True
            parent = os.path.dirname(curr)
            if parent == curr:
                break
            curr = parent
        return False

    def _find_listed_sessions(self, alias=None):
        if not self._is_enabled():
            return None if alias is not None else []
        raw_sessions = self._rows_listed()
        if not self._is_enabled():
            return None if alias is not None else []
        results = []
        for row in raw_sessions:
            sid = row.get("id")
            cwd = row.get("cwd")
            if not sid or not cwd:
                continue
            if self._is_locked(cwd):
                continue

            session_id = hashlib.sha256(sid.encode("utf-8")).hexdigest()[:16]
            if alias is not None:
                if session_id == alias:
                    return row, session_id
            else:
                results.append((row, session_id))
        return None if alias is not None else results

    def _rows_listed(self):
        """The attacher's rows, without the model reading: only the context lookup of a row needs a transcript."""
        lister = self._attacher.list_sessions
        try:
            quick = "with_model" in inspect.signature(lister).parameters
        except (TypeError, ValueError):
            quick = False
        return (lister(with_model=False) if quick else lister()) or []

    def ids(self):
        """The listed sessions' ids alone: no transcript is read."""
        return {session_id for _row, session_id in self._find_listed_sessions()}

    def history(self, limit=50):
        rows = self._find_listed_sessions()
        result = []
        for row, session_id in rows:
            cwd = row.get("cwd")
            state = row.get("state") or "running"
            model = row.get("model")
            name = row.get("name")
            label = row.get("label")
            if label:
                first_prompt = label
            elif name:
                first_prompt = name
            else:
                first_prompt = os.path.basename(cwd.rstrip("/\\")) or cwd

            item = {
                "session_id": session_id,
                "state": state,
                "model": model,
                "preset": None,
                "started": None,
                "ended": None,
                "first_prompt": first_prompt,
            }
            item["last_prompt"] = self._last_prompt(row.get("id"))
            result.append(item)
            if len(result) >= limit:
                break
        return result

    def list_sessions(self):
        return self.history()

    def _last_prompt(self, sid):
        try:
            return (self._attacher.tail_info(sid) or {}).get("last_prompt")
        except Exception:
            return None

    def real_id(self, alias):
        match = self._find_listed_sessions(alias)
        if not match:
            return None
        row, _ = match
        return row.get("id") or None

    def _row_is_sendable(self, row) -> bool:
        if not isinstance(row, dict):
            return False
        return (
            row.get("sendable") is True
            and row.get("kind") == "interactive"
            and row.get("waiting") is not True
            and row.get("permission_mode") not in ("bypassPermissions", "bypass")
        )

    def sendable(self, alias):
        match = self._find_listed_sessions(alias)
        if not match:
            return False
        row, _ = match
        return self._row_is_sendable(row)

    def send(self, alias, text, source="phone"):
        if not isinstance(text, str):
            raise SessionError("invalid text")
        stripped = text.strip()
        if not stripped:
            raise SessionError("text cannot be blank")
        if stripped.startswith("/") or stripped.startswith("!"):
            raise SessionError("commands cannot be sent from the phone")
        if not self.sendable(alias):
            raise SessionError("that session cannot be sent to")

        now = self._clock()
        timestamps = [t for t in self._sent_timestamps.get(alias, []) if now - t <= 3600]
        if len(timestamps) >= 20:
            raise SessionError("rate limit")

        match = self._find_listed_sessions(alias)
        if not match:
            raise SessionError("that session cannot be sent to")
        row, _ = match
        if not self._row_is_sendable(row):
            raise SessionError("that session cannot be sent to")
        uuid = row.get("id")

        msg = f"From the {source}: {stripped}"
        if not self._is_enabled():
            raise SessionError("that session cannot be sent to")
        try:
            self._attacher.send(uuid, msg)
        except Exception as e:
            raise SessionError(str(e))

        timestamps.append(now)
        self._sent_timestamps[alias] = timestamps
        return {"sent": True}

    def events(self, alias, since=0):
        match = self._find_listed_sessions(alias)
        if not match:
            raise SessionError("no such session on the Mac")
        row, _ = match
        uuid = row.get("id")

        stored_offset = self._offsets.get(alias)
        try:
            r = self._attacher.follow(uuid, offset=stored_offset)
        except Exception as e:
            if isinstance(e, SessionError):
                raise
            raise SessionError(str(e))

        if not isinstance(r, dict):
            raise SessionError("invalid follow response")

        if not self._is_enabled():
            raise SessionError("no such session on the Mac")

        self._offsets[alias] = r.get("offset")
        if "context_pct" in r:
            self._context_pcts[alias] = r.get("context_pct")

        allowed_kinds = {
            "user",
            "assistant_text",
            "thinking",
            "tool_use",
            "tool_result",
            "system",
            "error",
        }

        raw_events = r.get("events") or []
        new_events = []
        for evt in raw_events:
            if evt.get("kind") in allowed_kinds:
                e = dict(evt)
                e["session"] = alias
                if "data" in e:
                    e["data"] = _redact(e["data"])
                new_events.append(e)

        history = self._events_history.get(alias, [])
        history.extend(new_events)
        if len(history) > 500:
            history = history[-500:]
        self._events_history[alias] = history

        filtered = [e for e in history if e.get("seq", 0) > since]
        last_seq = max((e.get("seq", 0) for e in history), default=0)
        state = (
            "waiting_on_terminal_prompt"
            if r.get("waiting") is True
            else (r.get("state") or "running")
        )

        return {
            "events": filtered,
            "last": last_seq,
            "state": state,
        }

    def pending(self, alias):
        return []

    @staticmethod
    def _brief_of(tool, value):
        if isinstance(value, dict):
            keys = ()
            if tool == "Bash":
                keys = ("command",)
            elif tool in ("Read", "Write", "Edit", "MultiEdit", "NotebookEdit", "NotebookRead"):
                keys = ("file_path", "notebook_path", "path")
            picked = None
            for k in keys:
                v = value.get(k)
                if isinstance(v, str) and v.strip():
                    picked = v
                    break
            if picked is None:
                for v in value.values():
                    if isinstance(v, str) and v.strip():
                        picked = v
                        break
            value = picked or ""
        if not isinstance(value, str):
            value = "" if value is None else str(value)
        value = "".join(" " if (ord(c) < 32 or ord(c) == 127) else c for c in value)
        value = " ".join(value.split())
        value = _redact(value)
        if not isinstance(value, str):
            return ""
        return value[:120]

    def asking(self, alias):
        """What a waiting terminal session is asking, read only: {"tool", "brief"} or None. Never answers it."""
        try:
            match = self._find_listed_sessions(alias)
            if not match:
                return None
            row, _ = match
            if row.get("waiting") is not True:
                return None
            real = row.get("id")
            if not real:
                return None
            calls = self._attacher.waiting_tool(real)
            if not self._is_enabled():
                return None
            if not isinstance(calls, list) or not calls or not isinstance(calls[0], dict):
                return None
            call = calls[0]
            tool = str(call.get("name") or "")
            tool = "".join(" " if (ord(c) < 32 or ord(c) == 127) else c for c in tool)
            tool = " ".join(tool.split())
            tool = _redact(tool)
            if not isinstance(tool, str):
                return None
            tool = tool[:40]
            brief = self._brief_of(call.get("name"), call.get("input"))
            return {"tool": tool, "brief": brief}
        except Exception:
            return None

    def stats(self, alias):
        return {"context_pct": self._context_pcts.get(alias)}


def _accepts_source(func):
    try:
        sig = inspect.signature(func)
        if "source" in sig.parameters:
            param = sig.parameters["source"]
            return param.kind in (
                inspect.Parameter.POSITIONAL_ONLY,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                inspect.Parameter.KEYWORD_ONLY,
            )
    except (ValueError, TypeError):
        pass
    return False


class Composite:
    def __init__(self, console, terminals):
        self._console = console
        self._terminals = terminals

    def _term_ids(self):
        ids = getattr(self._terminals, "ids", None)
        if callable(ids):
            return set(ids())
        return {r["session_id"] for r in (self._terminals.history() or []) if isinstance(r, dict) and "session_id" in r}

    def _console_ids(self, wanted):
        """Which of `wanted` the console holds. A console session is a live one or a log file named for it, so no log
        is read; a console without a log folder is asked for its history."""
        console_ids = set()
        sessions = getattr(self._console, "sessions", None)
        if sessions is not None:
            if hasattr(sessions, "keys"):
                console_ids.update(sessions.keys())
            else:
                try:
                    console_ids.update(sessions)
                except TypeError:
                    pass

        folder = getattr(self._console, "dir", None)
        if isinstance(folder, str):
            console_ids.update(i for i in wanted if os.path.isfile(os.path.join(folder, i + ".jsonl")))
        elif hasattr(self._console, "history") and callable(self._console.history):
            try:
                chist = self._console.history(1000) or []
                for r in chist:
                    if isinstance(r, dict) and "session_id" in r:
                        console_ids.add(r["session_id"])
            except Exception:
                pass

        return set(wanted) & console_ids

    def _get_colliding_ids(self):
        term_rows = self._terminals.history() or []
        term_ids = {r["session_id"] for r in term_rows if isinstance(r, dict) and "session_id" in r}
        return term_rows, self._console_ids(term_ids)

    def _classify(self, sid):
        if sid not in self._term_ids():
            return "console"
        if self._console_ids({sid}):
            raise SessionError(f"session id collision: {sid}")
        return "terminal"

    def history(self, limit=50):
        term_rows, colliding = self._get_colliding_ids()
        filtered_term = [r for r in term_rows if isinstance(r, dict) and r.get("session_id") not in colliding]
        console_rows = self._console.history(limit) or []
        return (filtered_term + console_rows)[:limit]

    def list_sessions(self):
        term_rows, colliding = self._get_colliding_ids()
        filtered_term = [r for r in term_rows if isinstance(r, dict) and r.get("session_id") not in colliding]
        console_rows = self._console.list_sessions() or []
        return filtered_term + console_rows

    def events(self, sid, since=0):
        kind = self._classify(sid)
        if kind == "terminal":
            return self._terminals.events(sid, since=since)
        return self._console.events(sid, since=since)

    def send(self, sid, text, source=None):
        kind = self._classify(sid)
        if kind == "terminal":
            return self._terminals.send(sid, text, source=source or "phone")
        if source is not None and _accepts_source(self._console.send):
            return self._console.send(sid, text, source=source)
        return self._console.send(sid, text)

    def set_label(self, sid, label, fresh=False):
        kind = self._classify(sid)
        if kind != "terminal":
            return self._console.set_label(sid, label, fresh=fresh)
        real = self._terminals.real_id(sid)
        if not real:
            raise SessionError("no such session on the Mac")
        try:
            return self._console.set_label(real, label, fresh=fresh)
        except Exception as e:
            raise SessionError(str(e).replace(real, sid)) from None

    def real_id(self, sid):
        """Claude's own id of a terminal session, for the Mac's use only (finding its title): never sent on."""
        return self._terminals.real_id(sid) if self._classify(sid) == "terminal" else None

    def pending(self, sid):
        kind = self._classify(sid)
        if kind == "terminal":
            return self._terminals.pending(sid)
        return self._console.pending(sid)

    def stats(self, sid):
        kind = self._classify(sid)
        if kind == "terminal":
            return self._terminals.stats(sid)
        return self._console.stats(sid)

    def mode_state(self, sid):
        kind = self._classify(sid)
        if kind == "terminal":
            return {
                "mode": "terminal",
                "sendable": self._terminals.sendable(sid),
                "pending": False,
                "expires_at": None,
                "minutes": None,
            }
        return self._console.mode_state(sid)

    def asking(self, sid):
        """What a terminal session is waiting on (read only), None for a console session or on any error."""
        try:
            if self._classify(sid) != "terminal":
                return None
            return self._terminals.asking(sid)
        except Exception:
            return None

    def window_state(self, sid):
        kind = self._classify(sid)
        if kind == "terminal":
            return {"open": False}
        return self._console.window_state(sid)

    def remote_ok(self, sid):
        kind = self._classify(sid)
        if kind == "terminal":
            return True
        return self._console.remote_ok(sid)

    def decide(self, sid, *a, **kw):
        kind = self._classify(sid)
        if kind == "terminal":
            raise SessionError("not available for a terminal session")
        return self._console.decide(sid, *a, **kw)

    def stop(self, sid, *a, **kw):
        kind = self._classify(sid)
        if kind == "terminal":
            raise SessionError("not available for a terminal session")
        return self._console.stop(sid, *a, **kw)

    def interrupt(self, sid, *a, **kw):
        kind = self._classify(sid)
        if kind == "terminal":
            raise SessionError("not available for a terminal session")
        return self._console.interrupt(sid, *a, **kw)

    def set_model(self, sid, *a, **kw):
        if self._classify(sid) == "terminal":
            raise SessionError("not available for a terminal session")
        return self._console.set_model(sid, *a, **kw)

    def request_facts(self, sid, *a, **kw):
        if self._classify(sid) == "terminal":
            raise SessionError("not available for a terminal session")
        return self._console.request_facts(sid, *a, **kw)

    def set_mode(self, sid, *a, **kw):
        if self._classify(sid) == "terminal":
            raise SessionError("not available for a terminal session")
        return self._console.set_mode(sid, *a, **kw)

    def resume_info(self, sid, *a, **kw):
        if self._classify(sid) == "terminal":
            raise SessionError("not available for a terminal session")
        return self._console.resume_info(sid, *a, **kw)

    def exact_card(self, sid, *a, **kw):
        if self._classify(sid) == "terminal":
            raise SessionError("not available for a terminal session")
        return self._console.exact_card(sid, *a, **kw)

    def reveal_card(self, sid, *a, **kw):
        if self._classify(sid) == "terminal":
            raise SessionError("not available for a terminal session")
        return self._console.reveal_card(sid, *a, **kw)

    def picture_thumb(self, sid, *a, **kw):
        if self._classify(sid) == "terminal":
            raise SessionError("not available for a terminal session")
        return self._console.picture_thumb(sid, *a, **kw)

    def __getattr__(self, name):
        if name in (
            "lock",
            "sessions",
            "project_dir",
            "phone_start",
            "phone_start_options",
            "phone_engine",
            "phone_new_folder",
            "_protected",
            "_protected_reason",
        ):
            return getattr(self._console, name)
        raise AttributeError(name)
