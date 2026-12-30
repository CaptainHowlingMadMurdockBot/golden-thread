#!/usr/bin/env python3
"""gt_farm_agent_ops.py -- held hosted agent runs for the broker (gt-farm 0.21.5, phase H3): one approval per run of
the exact descriptor, spend per turn and per run, one run at a time. A library: no CLI, no network, no files; every
outside effect is an injected function. `descriptor` checks the held body's shape; the approval window
(gt_farm_approve.agent_view) shows it through gt_farm_render. Only a live run keeps the broker busy."""
from __future__ import annotations

import hashlib
import json
import threading
import time
from typing import Any, Callable, Dict, Mapping, Optional
from urllib.parse import urlsplit

PATCH_WIRE_MAX = 6 * 1024 * 1024

# ----------------------------------------------------------------------
# Public exception types
# ----------------------------------------------------------------------


class Refused(Exception):
    """Raised for client‑visible rejections."""

    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(message)

    def __str__(self) -> str:  # pragma: no cover – exercised via tests
        return self.message


class NeedsApproval(Exception):
    """Raised when a run is held for later approval."""

    def __init__(self, pending_id: str):
        self.pending_id = pending_id
        super().__init__(pending_id)


# ----------------------------------------------------------------------
# Core class
# ----------------------------------------------------------------------


class AgentRuns:
    """
    Broker‑side manager for a single concurrent run.
    Every outside effect is an injected function. Only a live run keeps the broker busy.
    """

    def __init__(
        self,
        *,
        open_fn: Callable,
        run_fn: Callable,
        post_fn: Callable,
        hold_fn: Callable,
        take_fn: Callable,
        drop_fn: Callable,
        reserve_fn: Callable,
        settle_fn: Callable,
        price_fn: Callable,
        ledger_fn: Callable,
        discard_fn: Callable,
        clock_fn: Callable = time.time,
        ended_fn: Callable = lambda: None,
        check_fn: Callable = lambda snap, engine: None,
    ):
        # injected callables
        self.open_fn = open_fn
        self.run_fn = run_fn
        self.post_fn = post_fn
        self.hold_fn = hold_fn
        self.take_fn = take_fn
        self.drop_fn = drop_fn
        self.reserve_fn = reserve_fn
        self.settle_fn = settle_fn
        self.price_fn = price_fn
        self.ledger_fn = ledger_fn
        self.discard_fn = discard_fn
        self.clock_fn = clock_fn
        self.ended_fn = ended_fn
        self.check_fn = check_fn    # (snapshot, engine) before a run is held or started; raises Refused

        # internal state
        self._lock = threading.Lock()
        self._runs: Dict[str, Dict[str, Any]] = {}  # run_id → record
        self._claimed = False   # one start or run at a time

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _purge(self) -> None:
        """Remove finished runs older than 24 h."""
        now = self.clock_fn()
        with self._lock:
            to_del = [
                rid
                for rid, rec in self._runs.items()
                if rec["finished_at"] is not None and now - rec["finished_at"] > 86400
            ]
            for rid in to_del:
                del self._runs[rid]

    def _busy_locked(self) -> bool:
        """Assumes lock held. Only a live run keeps the broker busy."""
        for rec in self._runs.values():
            if rec["finished_at"] is None:
                return True
        return False

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def start(self, payload: Mapping[str, Any], engine: Mapping[str, Any]) -> Dict[str, str]:
        # ---- payload validation -------------------------------------------------
        if not isinstance(payload, dict):
            raise Refused("bad_request", "payload must be a dict")
        required = {"tar", "task", "test_command"}
        optional = {"allow", "deny"}
        keys = set(payload.keys())
        if not required.issubset(keys) or not keys.issubset(required | optional):
            raise Refused("bad_request", "invalid payload keys")
        for k in required:
            if not isinstance(payload[k], str):
                raise Refused("bad_request", f"{k} must be str")
        for k in ("allow", "deny"):
            if k in payload and not isinstance(payload[k], list):
                raise Refused("bad_request", f"{k} must be list")

        # ---- engine validation --------------------------------------------------
        if not isinstance(engine, dict):
            raise Refused("bad_engine", "engine must be a dict")
        if engine.get("local") or engine.get("api") != "openai-chat":
            raise Refused("bad_engine", "unsupported engine")
        engine_name = engine["name"]
        engine_host = urlsplit(engine["base_url"]).hostname or ""
        engine_model = engine["model"]

        # ---- price row check ----------------------------------------------------
        if self.price_fn(engine, 1000, 1000) is None:
            raise Refused("no_price", "no price row")

        # ---- claim exclusive start ---------------------------------------------
        self._purge()
        with self._lock:
            if self._claimed:
                raise Refused("busy", "another run is active")
            self._claimed = True
        # -----------------------------------------------------------------------

        snap, started = None, False
        try:
            snap = self.open_fn(
                payload["tar"], task=payload["task"], test_command=payload["test_command"],
                allow=payload.get("allow", []), deny=payload.get("deny", []),
                engine_host=engine_host, engine_model=engine_model)
            self.check_fn(snap, engine)
            sha = hashlib.sha256(snap["canonical"]).hexdigest()
            pid = hashlib.sha256(b"agent\0" + engine_name.encode() + b"\0" + snap["canonical"]).hexdigest()[:32]
            with self._lock:
                rec = self._runs.get(pid)
                if rec and not rec.get("fetched", True):
                    return {"id": pid, "status": rec["status"]}
            if self.take_fn(pid, engine_name, sha, engine["base_url"], engine_model) is not True:
                self.hold_fn(pid, engine_name, snap["canonical"])
                raise NeedsApproval(pid)
            self.drop_fn(pid)
            out = self._launch(snap, engine, engine_name, engine_host, engine_model, sha, pid)
            started = True
            return out
        finally:
            if not started:
                if snap is not None:
                    self.discard_fn(snap)
                with self._lock:
                    self._claimed = False

    def _launch(self, snap, engine, engine_name, engine_host, engine_model, sha, run_id):
        stop_evt = threading.Event()
        total = [0.0]  # mutable holder for USD total

        # metered post closure ----------------------------------------------------
        def metered_post(engine_inner: Mapping[str, Any], payload_inner: Mapping[str, Any], timeout: float):
            if stop_evt.is_set():
                raise Refused("stopped", "stopped by the caller")
            # 1. size
            payload_bytes = json.dumps(payload_inner, separators=(",", ":"), ensure_ascii=False).encode()
            nbytes = len(payload_bytes)
            # 2. token estimate
            caps_limits = snap["descriptor"]["caps"]["limits"]
            maxtok = int(
                payload_inner.get("max_tokens")
                or caps_limits.get("max_tokens")
                or 40000
            )
            # 3. price estimate
            est = self.price_fn(engine_inner, nbytes // 4, maxtok)
            if est is None:
                raise Refused("no_price", "no price row")
            # 4. spend cap: a ceiling (the approval says "up to $C"): no turn goes whose estimate, its whole
            # max_tokens, would take the run past it. run_snapshot keeps the patch and steps on this refusal.
            usd_cap = caps_limits.get("usd_cap")
            if usd_cap is not None and total[0] + est > usd_cap:
                raise Refused("spend_cap_reached", "this run reached its spend cap")
            # 5. reserve
            reserve = self.reserve_fn(engine_inner, nbytes, maxtok)
            total[0] += est
            try:
                code, resp = self.post_fn(engine_inner, payload_inner, timeout)
            except Exception:
                try:
                    self.settle_fn(engine_inner, reserve, None)
                finally:
                    raise
            # 6. usage
            usage = resp.get("usage") if isinstance(resp, dict) else None
            choices = resp.get("choices") if isinstance(resp, dict) else None

            def reported(key):
                v = usage.get(key) if isinstance(usage, dict) else None
                return v if type(v) is int and v > 0 else 0
            in_tok = max(reported("prompt_tokens"), nbytes // 4)
            out_tok = max(reported("completion_tokens"), len(json.dumps(choices, ensure_ascii=False)) // 4)
            actual = self.price_fn(engine_inner, in_tok, out_tok)
            if actual is not None:
                total[0] = total[0] - est + actual
            # settle
            self.settle_fn(engine_inner, reserve, actual)
            return code, resp

        # -----------------------------------------------------------------------
        # thread target
        def runner():
            result: Dict[str, Any] = {"status": "failed", "why": "", "patch": "", "steps": 0}
            try:
                result = self.run_fn(snap, engine, post_fn=metered_post)
                if not isinstance(result, dict):
                    result = {"status": "failed", "why": "bad run result", "patch": "", "steps": 0}
            except Refused as exc:                        # a stop, or a refusal outside the loop (run_snapshot keeps
                result = {"status": "failed", "patch": "", "steps": 0,     # a turn's own, with its patch): its code
                          # and bounded message, never run data
                          "why": "a turn was refused (%s): %s" % (exc.code, str(exc.message)[:300])}
            except Exception as exc:                      # the type only: its text may hold run data
                result = {"status": "failed", "why": "the run failed (%s)" % type(exc).__name__, "patch": "",
                          "steps": 0}
            finally:
                if stop_evt.is_set():
                    result = dict(result, status="stopped", why="stopped by the caller", patch="")
                # patch size check
                patch_val = result.get("patch", "")
                if not isinstance(patch_val, str):
                    patch_val = ""
                try:
                    encoded_len = len(json.dumps(patch_val, ensure_ascii=True))
                except Exception:
                    encoded_len = 0
                if encoded_len > PATCH_WIRE_MAX:
                    result = {
                        "status": "failed",
                        "why": "the patch is too large to return (over 6 MB once encoded)",
                        "patch": "",
                        "steps": result.get("steps", 0),
                    }
                # discard snapshot (once)
                try:
                    self.discard_fn(snap)
                except Exception:
                    pass
                # ledger entry
                ledger_line = {
                    "id": run_id,
                    "engine": engine_name,
                    "model": engine_model,
                    "host": engine_host,
                    "descriptor_sha256": sha,
                    "status": result.get("status", "failed"),
                    "steps": result.get("steps", 0),
                    "usd": total[0],
                }
                try:
                    self.ledger_fn(ledger_line)
                except Exception:
                    pass
                # call ended_fn before marking finished, while still holding busy state
                try:
                    self.ended_fn()
                except Exception:
                    pass
                # mark finished
                fin_time = self.clock_fn()
                with self._lock:
                    rec = self._runs.get(run_id)
                    if rec:
                        rec.update(
                            status=result.get("status", "failed"),
                            why=result.get("why", ""),
                            patch=result.get("patch", ""),
                            steps=result.get("steps", 0),
                            usd=total[0],
                            finished_at=fin_time,
                        )
                    self._claimed = False

        thread = threading.Thread(target=runner, daemon=True)
        # register run record before starting thread
        with self._lock:
            prior = self._runs.get(run_id)
            if prior is not None and (prior["finished_at"] is None or not prior["fetched"]):
                # two runs never share an id: a live run, or a result nobody has read yet, is never replaced
                # (a read result may be, so an unchanged snapshot can be run again)
                raise Refused("duplicate_id", "a run with this id exists")
            self._runs[run_id] = {
                "thread": thread,
                "snap": snap,
                "engine": engine,
                "total": total,
                "stop_evt": stop_evt,
                "finished_at": None,
                "status": "running",
                "why": "",
                "patch": "",
                "steps": 0,
                "usd": 0.0,
                "fetched": False,
            }
        thread.start()
        return {"id": run_id, "status": "running"}

    # ------------------------------------------------------------------

    def status(self, run_id: str) -> Dict[str, Any]:
        self._purge()
        with self._lock:
            rec = self._runs.get(run_id)
            if not rec:
                raise Refused("no_run", "run not found")
            if rec["finished_at"] is None:
                return {"id": run_id, "status": "running", "usd": rec["total"][0]}
            rec["fetched"] = True
            return {
                "id": run_id,
                "status": rec["status"],
                "why": rec["why"],
                "patch": rec["patch"],
                "steps": rec["steps"],
                "usd": rec["usd"],
                "untrusted": True,
            }

    # ------------------------------------------------------------------

    def stop(self, run_id: str) -> Dict[str, str]:
        self._purge()
        with self._lock:
            rec = self._runs.get(run_id)
            if not rec:
                raise Refused("no_run", "run not found")
            if rec["finished_at"] is None:
                rec["stop_evt"].set()
                return {"id": run_id, "status": "stopping"}
            # already finished – report final status
            return {"id": run_id, "status": rec["status"]}

    # ------------------------------------------------------------------

    def busy(self) -> bool:
        self._purge()
        with self._lock:
            return self._busy_locked()

    # ------------------------------------------------------------------

    def join(self, run_id: str, timeout: Optional[float] = None) -> None:
        with self._lock:
            rec = self._runs.get(run_id)
            thread = rec["thread"] if rec else None
        if thread:
            thread.join(timeout)

# ----------------------------------------------------------------------
# The held descriptor's shape (the approval window shows it: gt_farm_approve.agent_view, through gt_farm_render)
# ----------------------------------------------------------------------


def descriptor(body: bytes) -> Optional[Dict[str, Any]]:
    """-> the parsed descriptor when `body` is exactly the broker's canonical serialisation of one in the shape the
    approval window shows whole (every group, file and message exactly its known keys, sizes whole numbers); None for
    anything else (a chat body, or a view that could hide something). Shows nothing itself: the window renders it
    through gt_farm_render, the one renderer."""
    if not isinstance(body, (bytes, bytearray)):
        return None
    try:
        data = json.loads(body)
        canonical = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                               allow_nan=False).encode()
    except Exception:
        return None
    if canonical != body or not isinstance(data, dict):
        return None
    groups = ("files", "dirs", "messages", "run", "engine", "caps")
    if not set(groups) <= set(data) <= set(groups) | {"schema", "totals"}:
        return None

    def keys(v, *names):
        return isinstance(v, dict) and set(v) == set(names)

    def strs(v):
        return isinstance(v, list) and all(isinstance(x, str) for x in v)

    run_, eng_, caps = data["run"], data["engine"], data["caps"]
    if not (keys(run_, "test_command", "allow", "deny") and isinstance(run_["test_command"], str)
            and strs(run_["allow"]) and strs(run_["deny"])
            and keys(eng_, "host", "model") and isinstance(eng_["host"], str) and isinstance(eng_["model"], str)
            and strs(data["dirs"])
            and isinstance(caps, dict) and isinstance(caps.get("limits", {}), dict)
            and isinstance(data["files"], list)
            and all(keys(f, "path", "size", "sha256", "exec") and isinstance(f["path"], str)
                    and type(f["size"]) is int and f["size"] >= 0 and isinstance(f["sha256"], str)
                    and type(f["exec"]) is bool for f in data["files"])
            and isinstance(data["messages"], list)
            and all(keys(m, "role", "content") and isinstance(m["role"], str) and isinstance(m["content"], str)
                    for m in data["messages"])):
        return None
    return data
