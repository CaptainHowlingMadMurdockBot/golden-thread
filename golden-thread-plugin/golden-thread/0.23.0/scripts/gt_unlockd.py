#!/usr/bin/env python3
"""gt_unlockd -- the unlock authority: one per user, owned by gt core (0.20.1).

    gt_unlockd.py [--home DIR]

It holds the merged policy, the factor enrolments, the in-memory grant table and an append-only
audit log, and answers every consumer -- gt's hooks, `gt_unlock.py`, gt-lotr's daemon, the
credential broker -- over gt_ipc (a 600 unix socket, or a user-SID-only named pipe on Windows).
Started on demand by gt_unlock_client.ensure(); `gt_unlock.py daemon stop` stops it.

THE INVARIANTS, each enforced where it is commented below:
  I1  Identity comes from the kernel (gt_ipc peer), never from a message. A `subject` named in
      a check is only ever a process the CONSUMER identified by its own kernel peer lookup
      (lotrd naming its socket peer); the answer is about that subject, and asking grants
      nothing to the asker.
  I2  Only the authority collects factors. A client may REQUEST an unlock; it can never
      assert one -- there is no method that takes "the user already approved".
  I3  Grants live in memory only. A daemon restart revokes everything; nothing on disk can be
      forged into a grant. A grant id is an audit handle, not a credential.
  I4  A grant is bound to a SESSION ROOT (the `claude` process, or a terminal's shell) by pid +
      start time, and lotr:* scopes are served only to the session's registered MCP shim when
      the door is mcp_only. Bash, which also descends from `claude`, is refused lotr:*.
  I5  Revocation on: TTL, idle, shim exit, session root exit, SessionEnd, screen lock, sleep (a
      wall-clock jump against the monotonic clock), wall-clock rollback, `lock`, restart.
  I6  Fail closed when on: an unusable policy, an admin floor problem, K above the usable
      factors, or an out-of-band policy edit locks every scope (never "allow").
  I7  Unattended jobs get only allow-listed narrow scopes and never a prompt.
  I8  Every decision is audited: who (pid, executable), what scope, which grant, the verdict.
      Never a secret value, never a TOTP code.
"""
import argparse
import hashlib
import importlib
import json
import re
import os
import secrets
import signal
import sys
import threading
import time
import types

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import gt_ipc                                    # noqa: E402
import gt_private                                # noqa: E402
import gt_unlock_factors as F                    # noqa: E402
import gt_unlock_policy as P                     # noqa: E402

RELEASE = os.path.basename(os.path.dirname(HERE))   # J36: the plugin version, from the release folder (as gt_provider does)
VERSION = RELEASE
IS_WINDOWS = os.name == "nt"
TICK_S = 0.5
SLEEP_JUMP_S = 30
ROLLBACK_S = 5
PROMPT_COOLDOWN_S = 10
COLLECT_OPS = frozenset(("step_up", "stop", "confirm_action", "farm_window", "farm_send",
                         "policy_change", "code_sign", "farm_corpus", "farm_secrets",
                         "farm_period", "unlock", "relax", "fake_values"))
CONFIRMATION_OPS = frozenset(("step_up", "stop", "confirm_action", "farm_window", "farm_send"))
TOTP_SIGN_OPS = frozenset(("code_sign", "farm_corpus", "farm_secrets", "farm_period"))
# The claude test walks a requester's chain up to the root (pid 1), at most this many links (D2 review M1): a nest of
# shells deeper than the old 12-link walk hid a `claude` ancestor. A chain still longer than this is "cut": classify
# refuses it (no claude test can be trusted on it), so every method refuses it.
CHAIN_LIMIT = 256

# What a `claude` process looks like, for finding a session's root. The native installer runs
# ~/.local/share/claude/versions/<v> with argv[0] "claude" (its comm is the version number).
CLAUDE_NAMES = ("claude", "claude.exe")


def _is_claude(info, names=CLAUDE_NAMES):
    path = gt_ipc.process_path(info["pid"]).replace("\\", "/")
    args = gt_ipc.process_args(info["pid"])
    base = os.path.basename(path).lower()
    a0 = os.path.basename(args[0]).lower() if args else ""
    if base in names or a0 in names or (info.get("comm") or "").lower() in names:
        return True
    if "/claude/versions/" in path.lower():
        return True
    return any("@anthropic-ai/claude-code" in a for a in args[:3])


def installed_plugins_file():
    return os.path.join(os.path.expanduser("~"), ".claude", "plugins", "installed_plugins.json")


def _marketplace_dir(plugins_dir, market, name):
    """Where Claude Code runs `name` from when `market` is a folder marketplace, else None. Only a real folder
    inside <plugins_dir>/marketplaces counts, listed by a relative source that stays inside that marketplace."""
    try:
        with open(os.path.join(plugins_dir, "known_marketplaces.json"), "r", encoding="utf-8") as f:
            known = json.load(f)[market]
        if known["source"]["source"] != "directory":
            return None
        root = os.path.realpath(known["installLocation"])
        if not root.startswith(os.path.realpath(os.path.join(plugins_dir, "marketplaces")) + os.sep):
            return None
        with open(os.path.join(root, ".claude-plugin", "marketplace.json"), "r", encoding="utf-8") as f:
            listed = [p["source"] for p in json.load(f)["plugins"] if p.get("name") == name]
        for source in listed:
            if isinstance(source, str) and source.startswith("./"):
                folder = os.path.realpath(os.path.join(root, source))
                if folder.startswith(root + os.sep) and os.path.isdir(folder):
                    return folder
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return None


def installed_plugin_dirs(name, plugins_file=None):
    """The install paths Claude Code records for plugin `name` (any marketplace), from
    ~/.claude/plugins/installed_plugins.json, then the folder it runs each one from when the marketplace is a
    folder (it runs the marketplace copy, not the recorded cache) -- realpaths, never raises."""
    try:
        with open(plugins_file or installed_plugins_file(), "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return []
    plugins = data.get("plugins") if isinstance(data, dict) else None
    out, running = [], []
    plugins_dir = os.path.dirname(os.path.abspath(plugins_file or installed_plugins_file()))
    for key, entries in (plugins or {}).items():
        if not isinstance(key, str) or key.split("@", 1)[0] != name:
            continue
        for e in entries if isinstance(entries, list) else [entries]:
            p = e.get("installPath") if isinstance(e, dict) else None
            if isinstance(p, str) and os.path.isabs(p):
                out.append(os.path.realpath(p))
                folder = _marketplace_dir(plugins_dir, key.partition("@")[2], name)
                if folder:
                    running.append(folder)
    return out + [d for d in running if d not in out]          # the recorded path stays first


def runs_installed_script(peer, plugin, script, plugins_file=None):
    """Is `peer` a python process whose __main__ file IS `<installPath>/scripts/<script>` of an
    installed `plugin` -- compared by realpath, never by file name?

    SCOPE: this rejects look-alikes, such as a non-Python process or another file of the same name.
    It does NOT authenticate a peer against a determined same-user program (gt_ipc.main_script).

    INVARIANT (review F5, 2026-10-03): a look-alike -- /tmp/x/lotrd.py with a lotrlib/engine.py
    beside it -- passed the old file-name check and received the shim's credential. Now only
    the file Claude Code installed counts. Residual (documented, L1/L2): installed_plugins.json
    and the installed files are the user's own, so a same-user process can edit them or run the
    real file with its own arguments; L3 (admin-owned code) closes that.

    INVARIANT (review L1, 2026-10-04): the right FILE is not enough -- PYTHONPATH pointing at a
    sitecustomize.py ran arbitrary code inside the real lotr_mcp.py before its first line. The
    interpreter must also have been started isolated (python -I; gt_ipc.isolation_problem),
    which is how gt's own manifests start it."""
    pid = (peer or {}).get("pid")
    main = gt_ipc.main_script(pid)
    if not main:
        return False
    real = os.path.realpath(main)
    if not any(real == os.path.realpath(os.path.join(d, "scripts", script))
               for d in installed_plugin_dirs(plugin, plugins_file)):
        return False
    return gt_ipc.isolation_problem(pid) is None


def is_lotr_daemon(peer, plugins_file=None):
    """Is `peer` the INSTALLED gt-lotr's lotrd.py? The one process allowed to resolve a secret,
    or ask for consent, ON BEHALF of another (the MCP shim it serves): it uses the value for the
    downstream call and never returns it to a client (gt-lotr ADR-3)."""
    return runs_installed_script(peer, "gt-lotr", "lotrd.py", plugins_file)


def lotr_daemon_problem(peer, plugins_file=None):
    """Return a human-readable diagnostic string when `peer` is NOT an accepted gt-lotr daemon,
    or None when it is fine. Used by the consent handler to surface actionable hints.

    Possible returns (non-exhaustive):
    - "lotrd.py main script could not be determined" -- OS could not read /proc/<pid>
    - "lotrd.py path is not the installed gt-lotr daemon" -- wrong file (cache vs installed)
    - "lotrd.py is not running isolated (-I)" -- started without python -I
    - None (ok)
    """
    pid = (peer or {}).get("pid")
    main = gt_ipc.main_script(pid)
    if not main:
        return "lotrd.py main script could not be determined (pid %s)" % pid
    real = os.path.realpath(main)
    dirs = installed_plugin_dirs("gt-lotr", plugins_file)
    if not any(real == os.path.realpath(os.path.join(d, "scripts", "lotrd.py")) for d in dirs):
        return ("lotrd.py path %r is not the installed gt-lotr daemon "
                "(installed paths: %s)" % (real, ", ".join(dirs) or "none"))
    why = gt_ipc.isolation_problem(pid)
    if why:
        return "lotrd.py is not running isolated (-I): %s" % why
    return None


def is_lotr_shim(peer, plugins_file=None):
    """Is `peer` the INSTALLED gt-lotr's lotr_mcp.py -- the only file that may take a session's
    shim seat (review F7)?"""
    return runs_installed_script(peer, "gt-lotr", "lotr_mcp.py", plugins_file)


def is_vault_shim(peer, plugins_file=None):
    """Is `peer` the INSTALLED gt plugin's gt_vault_mcp.py -- the only file that may take a
    session's VAULT seat (gt sandbox mode, 0.20.1)? Same realpath rule as is_lotr_shim."""
    return runs_installed_script(peer, "gt", "gt_vault_mcp.py", plugins_file)


def is_farm_broker(peer, plugins_file=None):
    """Is `peer` the INSTALLED gt-farm's gt_farm_broker.py, started isolated (0.23.0, hosted vault answers U7a)?
    The one process that may TAKE an owner approval or window budget for a hosted send (farm_send_take,
    farm_window_take). Same realpath + python -I rule as the shims. Residual (documented, as for every
    installed-script check): a same-user process can run the real file itself; taking then only uses up an
    approval or budget (a denial of service), it never gives the taker a route to a hosted engine (P4)."""
    return runs_installed_script(peer, "gt-farm", "gt_farm_broker.py", plugins_file)


# gt sandbox mode (0.20.1): scopes served, under door mcp_only, only to the session's registered
# vault MCP server -- never to a process from the session's shell, nor to LOTR's shim.
VAULT_PREFIX = "gt:vault:"
IO_PREFIX = "gt:io:"          # the I/O brokers (0.21.0) live in the same registered MCP server

# gt 0.23.0 (LOTR credential binding, attack round 2): step-up scopes whose request ALWAYS asks, whatever
# the grant's step-up timer says. A LOTR hub-admin / credential gate names the hosts a stored credential
# may go to in its dialog; inside the fresh_s window after any other step-up (a git push, an earlier gate)
# it passed with no dialog, so those hosts were never shown. The factors collected for the very request
# that created the grant still count (one dialog, not two). A non-request check of one is never fresh.
# Enrolling a factor and changing security settings are here too (owner 2026-11-26): both can weaken every other check.
ALWAYS_FRESH_SCOPES = ("gt:hub:enroll", "gt:unlock:enroll", "gt:settings:security")

# Grants are held PER SEAT (review L4, 2026-10-04): the vault MCP server's unlock (a prompt
# that says "gt vault MCP") must not unlock LOTR's shim or the session's shell for lotr:*, and
# the other way round. Seat "vault" = the session's registered gt vault MCP server; seat
# "main" = everything else in the session (LOTR's shim, the shell, a terminal).
SEATS = ("main", "vault")

# Asks (see "asks" below): what one part's approval collection may hold, and for how long a denial stands.
MAX_ASKS = 6
DENY_HOLD_S = 30 * 60
ASK_PENDING, ASK_DENIED, ASK_BUSY, ASK_STALE = "phone_pending", "phone_denied", "phone_busy", "phone_stale"   # named for the one approver today


def seat_of(kind):
    return "vault" if kind == "vault_shim" else "main"


def _sha(data):
    return hashlib.sha256(data).hexdigest()


# M12 (usability run 2026-10-04): the files whose code the authority runs. An install, upgrade
# or rollback that changes any of them leaves a running authority on OLD code; code_status
# reports that, and stop_if_stale ends it (gt_unlock.py daemon restart-if-stale, run by
# install.sh). Since 2026-11-28 every gt_*.py beside it: gt_integrity.py was missed, so a changed integrity module
# was reported as current code, and the authority's full import tree (lazy imports included) reaches nearly every
# script, so a list of names would only drift. An install that changes any gt script restarts the authority.
CODE_GLOBS = ("gt_*.py", "gt_unlock_hello.ps1")


def code_fingerprint(d=None):
    """sha256 over the names and contents of the authority's code files in `d` (default: the
    directory this module runs from). A file added, removed or changed changes it."""
    import glob
    d = d or HERE
    names = sorted({os.path.basename(p) for g in CODE_GLOBS
                    for p in glob.glob(os.path.join(d, g))})
    h = hashlib.sha256()
    for n in names:
        try:
            with open(os.path.join(d, n), "rb") as f:
                data = f.read()
        except OSError:
            data = b"\0unreadable"
        h.update(n.encode("utf-8") + b"\0" + hashlib.sha256(data).digest())
    return h.hexdigest()


class Session:
    def __init__(self, root, kind, session_id=None, job=None):
        self.root = root                  # {"pid", "start"}
        self.kind = kind                  # claude | terminal | job
        self.session_id = session_id
        self.job = job
        self.shim = None                  # {"pid", "start"} -- one live shim per session
        self.had_shim = False             # a registered shim exited; the next one starts bare
        self.vault_shim = None            # the session's gt vault MCP server (0.20.1), same rules
        self.had_vault_shim = False
        self.created = time.time()

    @property
    def key(self):
        return (self.root["pid"], self.root["start"])

    def gkey(self, seat="main"):
        """The grant table key for one of this session's seats (L4)."""
        return (self.root["pid"], self.root["start"], seat)


class Grant:
    def __init__(self, session_key, factors, ttl, idle, keepalive=None):
        self.gid = secrets.token_hex(16)  # 128 bits; an audit handle only (I3)
        self.session_key = session_key
        self.factors = list(factors)
        self.created = time.monotonic()
        self.created_wall = time.time()
        self.last_use = self.created
        self.step_up_at = self.created if any(f in ("touchid", "hello") for f in factors) \
            else None
        self.step_up_via = None
        self.consent_until = 0.0
        self.relaxed = False      # 0.22.0: session relax -- set after one fresh factor, ends with the grant
        self.tag = None           # what a part's proof was made under (its credential and generation): checked on every use
        self.ttl = ttl
        self.idle = idle
        # G7: how long checks alone (no fresh factor) may keep this grant alive. Any allowed check refreshes `idle`, so
        # without this a loop keeps a grant to its full ttl. Measured from the last factor proof (created or step_up_at).
        self.keepalive = ttl if keepalive is None else keepalive

    def expired(self, now):
        if now - self.created >= self.ttl:
            return "ttl"
        if now - self.last_use >= self.idle:
            return "idle"
        if now - max(self.created, self.step_up_at or self.created) >= self.keepalive:
            return "keepalive"
        return None


class Snapshot:
    """One immutable look at what a decision of the authority rests on (Authority.snapshot): the effective policy, the
    ends of every session and seat so far, and each part's own sample of its state. Passed by value; never changed."""
    __slots__ = ("eff", "stamp", "ended_all", "ended", "parts")

    def __init__(self, **fields):
        for k, v in fields.items():
            object.__setattr__(self, k, v)

    def __setattr__(self, name, value):
        raise AttributeError("a snapshot is immutable")

    def world(self, root, seat):
        """The generation a request for this session and seat is made in: the locks and clock rollbacks so far, the ends
        of this session and of this seat's server, and the policy. A proof taken in one world is not granted in another."""
        root = tuple(root)
        return [self.ended_all, self.ended.get(root), self.ended.get(root + (seat,)), self.stamp]


class Denied(Exception):
    def __init__(self, code, message, hints=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.hints = hints or []


# Optional parts of the authority (P.OPTIONAL_PARTS), each in its own file beside this one, so a build can leave one
# out. A part is made by <module>.attach(authority, Denied) and is reached only through methods(), on_tick(),
# on_revoke(key, why), on_revoke_all(why) and, when it keeps a factor of its own, factor_methods() -> {name: (enroll,
# unenroll)} (Authority.part_factor). A part may also answer options(params) (Authority.part_options) and, to collect an
# owner's approval for a plain unlock of a session's seat instead of a prompt here, sample(eff, screen) -- what it
# decides on, read once per decision into the Snapshot -- and, from that sample alone, route / eligible / generation /
# serves, plus card (the ask table, below). An approval is granted only by commit_proof, in ONE hold of the authority's
# lock; a part ends its own grants through revoke_where. OPTIONAL CODE NEVER STOPS THE AUTHORITY: a file that
# is NOT THERE is skipped without a word; one that is there and fails is audited, shown by status and doctor, and done
# without. A part's hooks run with the authority's lock held or not, as the call may be: a part keeps no lock of its own
# and takes this one for every change to what it decides on.
OPTIONAL_PARTS = P.OPTIONAL_PARTS
PART_ERRORS = (Exception, SystemExit)


def load_parts(auth):
    """-> ({name: part}, {name: its wire methods}) for every part that is here and loads."""
    parts, methods = {}, {}
    for name in OPTIONAL_PARTS:
        try:
            try:
                os.lstat(os.path.join(HERE, name + ".py"))
            except FileNotFoundError:
                continue
            part = importlib.import_module(name).attach(auth, Denied)
            methods[name] = dict(part.methods())
            parts[name] = part
        except PART_ERRORS as e:
            auth.part_problem("part_failed", name, e)
    return parts, methods


class Authority:
    """The authority's state and decisions, independent of the transport (tests drive it
    directly or over a real socket)."""

    def __init__(self, home, *, factors=None, admin_paths=None, trusted_uids=(0,),
                 claude_names=CLAUDE_NAMES, is_claude=None, screen_locked=None, desktop_seen=None, clock=None,
                 consumer_ok=None, shim_ok=None, vault_shim_ok=None, interactive=None, farm_broker_ok=None):
        self.home = home
        os.makedirs(home, mode=0o700, exist_ok=True)
        if not IS_WINDOWS:
            os.chmod(home, 0o700)
        gt_private.lock_home(home)         # Windows: owner-only ACL (mode bits mean nothing there)
        self.factors = factors if factors is not None else F.registry()
        # Factors that read policy outside a prove() (SSO's available()) read THIS authority's
        # policy, not whatever ~/.claude happens to hold.
        for fac in self.factors.values():
            if hasattr(fac, "_policy_loader") and getattr(fac, "_policy_loader") is None:
                fac._policy_loader = lambda: (self.eff.policy if self.eff is not None
                                              else P.default_policy())
        self.admin_paths = admin_paths
        self.trusted_uids = trusted_uids
        self.claude_names = tuple(claude_names)
        self.is_claude = is_claude or (lambda info: _is_claude(info, self.claude_names))
        self.consumer_ok = consumer_ok or is_lotr_daemon
        self.shim_ok = shim_ok or is_lotr_shim
        self.vault_shim_ok = vault_shim_ok or is_vault_shim
        self.farm_broker_ok = farm_broker_ok or is_farm_broker     # U7a: who may take (tests may stand in)
        # H2: is a "terminal" peer a person's terminal, or an orphan? (tests may stand in)
        self._interactive = interactive or (lambda ident: gt_ipc.interactive_chain(
            gt_ipc.ancestry(ident["pid"])))
        self._screen_locked = screen_locked or screen_locked_now
        self._desktop_seen = desktop_seen or desktop_seen_now      # presence (0.22.0)
        self._clock = clock or (lambda: (time.time(), time.monotonic()))
        self.lock = threading.RLock()
        self.prompt_lock = threading.Lock()
        self.sessions = {}                # key -> Session
        self.grants = {}                  # session key -> Grant
        # (subject pid, subject start, grant id, name) -> (value, monotonic expiry). Only while
        # the policy's secrets_window_s > 0; per subject AND grant, never global (review F4);
        # cleared with every revocation.
        self.sealed_cache = {}
        self.cooldown = {}                # requester root key -> monotonic time
        self.ended_all = 0                # locks and clock rollbacks so far (world)
        self.ended = {}                   # session or seat key -> times it or its server ended (world)
        self.asks = {}                    # ask id -> ask: an owner's approval a part is collecting or holds (memory only)
        self.denials = {}                 # need -> when the owner denied it
        self.started = time.time()
        self.code = code_fingerprint()     # M12: what this process loaded
        # The latest revocation, so `status` can say "revoked at 14:02: screen locked" instead
        # of the grant silently vanishing (usability run 2026-10-04). Never a secret.
        self.last_revoked = None
        w, m = self._clock()
        self._skew = w - m
        self._last_wall = w
        self._policy_stamp = None
        self.eff = None
        self._was_on = False              # unlock was ON at some point in this daemon's life
        self._off_by_policy = False       # ... and was turned off through policy_set
        # 0.22.0 relax, review F3: once the tighten-only marker has been seen (or relax_off ran),
        # standing relax stays off for this daemon's life until policy_set re-enables it with a
        # factor. A marker deleted behind the authority's back is audited and put back.
        self._relax_latched = False
        # M3: the highest policy-approval serial accepted -- in memory for the daemon's life,
        # and persisted beside state.json so a restart keeps it ({"serial", "hash"}).
        self._floor = self._read_floor()
        # 0.23.0 D2 (anchor sessions): `confirm_action` keeps one record per confirmed run window
        # (window_id -> {window_id, digest, anchor, at, ends_at}). In memory only: a daemon restart
        # loses them and every open window closes (fails closed). They are NOT grants: screen lock
        # and sleep leave them alone; a clock rollback, the window's end or its anchor's exit drop
        # them, and a dropped record never comes back. `confirm_times` is the GLOBAL prompt rate.
        self.confirm_records = {}
        self.confirm_times = []
        # 0.23.0 hosted vault answers U7a. MEMORY ONLY, never a file (a restart closes all of them):
        #   farm_approvals  pending_id -> one owner decision on ONE pending hosted request (farm_send_decide), bound
        #                   to the engine and the FULL sha256 of the body (plus the max_output_tokens variant's).
        #                   farm_approval_take POPS it under the lock: one take, whatever its outcome; it lives at
        #                   most FARM_APPROVAL_TTL_S (gt_unlockd_methods) after the touch.
        #   farm_windows    engine -> the L2 window the owner opened (farm_window_open): window_id, anchor (the
        #                   terminal shell that ran the sealed opener, pid + start), ends_at and a byte budget that
        #                   farm_window_take spends under the lock. One window per engine; a new one replaces it.
        # Both end at their end time (wall OR monotonic, whichever passes first), on a clock rollback, and with the
        # process. A window also ends when its anchor exits. PURGE RULE (enforced by gt_farm_broker.window_listed,
        # U10): a held result tagged with a window_id that farm_window_status no longer lists (expired, closed, anchor
        # gone, or the authority restarted, so its `started` changed) is purged at the broker's next look, never
        # released.
        self.farm_approvals = {}
        self.farm_windows = {}
        self.reload()
        self.enrolment_lock = threading.Lock()      # a leaf: nothing else is taken while it is held
        self.part_failures = {}           # (part, hook or None) -> what failed, once each, for status and doctor
        self.parts = {}
        self.parts, self.part_methods = load_parts(self)
        self.audit("daemon_start", verdict="ok", reason="grants start empty (I3)")

    # ------------------------------------------------------------------ optional parts
    def part_problem(self, event, name, exc, hook=None):
        """A part that failed is loud, never fatal: on record once, with the error's type and first line."""
        if (name, hook) in self.part_failures:
            return
        first = (str(exc).splitlines() or [""])[0]
        error = "".join(c for c in "%s: %s" % (type(exc).__name__, first) if c.isprintable())[:200]
        self.part_failures[(name, hook)] = {"part": name, "hook": hook, "error": error}
        self.audit(event, part=name, hook=hook, error=error)

    def call_parts(self, hook, *args):
        """Run one hook of every part. A part's exception never reaches the caller, so core revocation goes on. A part
        whose REVOCATION hook failed may still hold what should be gone, so it is put out of use until a restart."""
        for name, part in list(self.parts.items()):
            fn = getattr(part, hook, None)
            if fn is None:
                continue                      # a part answers the hooks it has
            try:
                fn(*args)
            except PART_ERRORS as e:
                self.part_problem("part_error", name, e, hook)
                if hook.startswith("on_revoke"):
                    self.parts.pop(name, None)

    def part_factor(self, name):
        """-> (enroll, unenroll) of the part that keeps the factor `name`, or None. Never one of core's own factors."""
        if not isinstance(name, str) or name in P.FACTORS:
            return None
        for part in list(self.parts.values()):
            got = getattr(part, "factor_methods", dict)().get(name)
            if got:
                return got
        return None

    def asked(self, hook, *args):
        """Put one question to every part that answers `hook` -> yields (name, part, answer). The part is looked up
        when it is asked, and its answer counts only while it is still in use. A part's Denied is its answer and
        reaches the caller; anything else it raises is recorded once and read as no answer."""
        for name in list(self.parts):
            part = self.parts.get(name)
            fn = getattr(part, hook, None)
            if fn is None:
                continue
            try:
                got = fn(*args)
            except Denied:
                raise
            except PART_ERRORS as e:
                self.part_problem("part_error", name, e, hook)
                continue
            if self.parts.get(name) is part:
                yield name, part, got

    def part_options(self, params):
        """What the parts read out of one request's params. Nothing with no part: the params are then ignored."""
        out = {}
        for _name, _part, got in self.asked("options", params):
            out.update(got)
        return out

    @staticmethod
    def policy_stamp(eff):
        """What the effective policy is, as one string: any change to it changes the stamp."""
        blob = json.dumps([eff.policy, bool(eff.enabled), list(eff.problems)], sort_keys=True, default=str)
        return _sha(blob.encode("utf-8"))

    # ------------------------------------------------------------------ the snapshot
    # ONE immutable look at everything one decision rests on, taken under this lock and handed BY VALUE to the world
    # comparison, the eligibility and the grant: the effective policy (read once), the ends of every session and seat,
    # and what each part samples of its own state. A decision takes one in its outermost hold of the lock and uses
    # nothing else: no helper reloads the policy or reads `self.eff` for itself. What lives outside this process (a
    # file edited by hand, the screen) is SAMPLED here, once, and a sample is what the decision then rests on.
    def snapshot(self, screen=False):
        """-> Snapshot. `screen` also reads whether the screen is locked (only a decision that asks the phone needs it)."""
        with self.lock:
            eff = self.reload()
            samples = {}
            for name, part in list(self.parts.items()):
                fn = getattr(part, "sample", None)
                if fn is None:
                    continue
                try:
                    samples[name] = fn(eff, screen)
                except PART_ERRORS as e:
                    self.part_problem("part_error", name, e, "sample")
                    samples[name] = None            # a part that cannot be read says nothing: it stands for nothing
            return Snapshot(eff=eff, stamp=self.policy_stamp(eff), ended_all=self.ended_all,
                            ended=types.MappingProxyType(dict(self.ended)), parts=types.MappingProxyType(samples))

    def _from(self, snap, name, part, hook, *args):
        """What `part` says for `hook`, from the snapshot's sample of it (the sample is the hook's first argument). A part
        that has no such hook, no sample, or raises says nothing (None). A part's Denied is its answer."""
        fn, sample = getattr(part, hook, None), snap.parts.get(name)
        if fn is None or sample is None:
            return None
        try:
            return fn(sample, *args)
        except Denied:
            raise
        except PART_ERRORS as e:
            self.part_problem("part_error", name, e, hook)
            return None

    # ------------------------------------------------------------------ asks
    # A part may collect the owner's approval of one PLAIN UNLOCK of a session's seat instead of a prompt here. Nothing
    # else is asked of the phone: a step-up, and every request whose content a caller describes, are the Mac's. The
    # AUTHORITY makes the request, once, from what it knows: the session and seat, the authenticated peer's program, the
    # validated subject's, how long the unlock would last, the world it is made in and the part's generation. That
    # canonical request is the ask; the card is derived from it and nothing a caller says is in either. A retry finds the
    # ask by the digest of that request, which only LOCATES it; a waiting call keeps the exact ask it waited on. An allow
    # is a state of the ask and is spent in one place, commit_proof, under this lock, in the same hold as the grant.
    @staticmethod
    def program_of(pid):
        """What a process runs, from the kernel: its script, or its executable. A retry is a new pid of the same one."""
        if not pid:
            return ""
        return gt_ipc.main_script(pid) or gt_ipc.process_path(pid) or ""

    def stamp(self):
        wall, mono = self._clock()
        return {"wall": wall, "mono": mono}

    def age(self, stamp):
        """Seconds since `stamp`: wall or monotonic, whichever is longer (a Mac's monotonic clock stops asleep)."""
        wall, mono = self._clock()
        return max(wall - stamp["wall"], mono - stamp["mono"])

    @staticmethod
    def _digest(*parts):
        return _sha(json.dumps(parts, sort_keys=True, separators=(",", ":")).encode("utf-8"))

    @staticmethod
    def _need(snap, scope, origin):
        """What a part is told of a request, for its eligibility: the scope, the level the snapshot's policy gives it, and
        whether a caller describes content for it."""
        return {"scope": scope, "level": snap.eff.level(scope), "described": origin.get("context") is not None}

    def stand_in(self, session, seat, scope, origin, options):
        """-> a proof {"factors", "ask", ...}: an approval the owner gave for this plain unlock, to be claimed by
        commit_proof -- or None: prompt here, as always. Raises Denied phone_pending (asked, not answered: not a refusal),
        phone_denied, phone_busy or phone_stale (the ask this call waited on ended). Called by do_unlock ONLY, with no
        lock held (it may wait): step-ups, relax, enrolment, policy, consent and signing always prompt here. Nothing it
        returns grants anything by itself."""
        if not self.parts:
            return None
        origin = origin or {}
        peer = self.program_of(origin.get("pid"))                 # kernel facts about the authenticated peer
        subject = self.program_of(origin["subject_pid"]) if origin.get("subject_pid") else None
        with self.lock:                                           # one hold, one snapshot: the request is made from it
            snap = self.snapshot(screen=True)
            asked = self._need(snap, scope, origin)
            for name in list(self.parts):
                part = self.parts.get(name)
                route = self._from(snap, name, part, "route", asked, options or {})
                if isinstance(route, dict) and route.get("factor") and route["factor"] not in P.FACTORS:
                    break
            else:
                self.ask_sweep(snap)             # the phone does not stand in: what it had open under this look ends
                return None
            request = {"purpose": "unlock", "root": list(session.key), "seat": seat, "peer": peer, "subject": subject,
                       "ttl_s": int((snap.eff.policy.get("grant") or {}).get("ttl_s", 28800)),
                       "world": snap.world(session.key, seat), "gen": route["gen"]}
            canon = json.dumps(request, sort_keys=True, separators=(",", ":"))
            digest = self._digest(name, canon)
            need = self._digest("unlock", request["root"], request["seat"])
            self.ask_prune()
            self._refuse_denied(need)
            ask = self._ask_at(digest)
            if ask is None:
                ask = self._ask_open(name, part, request, canon, digest, need, route)
                if ask is None:
                    return None                  # the part cannot show it whole: prompt here
            elif ask["state"] == "allowed":
                return self._ask_proof(ask, part)
            if not route.get("wait_s"):
                raise self._pending(ask)
        ask["event"].wait(route["wait_s"])       # holding no lock; the exact ask is the one waited on
        with self.lock:
            snap = self.snapshot(screen=True)
            self.ask_prune()
            if self.asks.get(ask["ask_id"]) is not ask or self._ask_dead(ask, snap):
                self._ask_drop(ask, "ended")
                self._refuse_denied(need)        # a denial is a denial
                raise Denied(ASK_STALE, "the ask this call was waiting on ended (the phone was switched off, the session "
                             "or the policy changed, or it expired): nothing was granted. Make the call again.")
            self._refuse_denied(need)            # a denial that landed while this call waited beats an approval
            live = self._from(snap, name, part, "eligible", self._need(snap, scope, origin))
            if not isinstance(live, dict) or live.get("gen") != ask["gen"]:
                return None                      # still asked, but the phone no longer stands in (the screen is unlocked)
            if ask["state"] == "allowed":
                return self._ask_proof(ask, part)
            raise self._pending(ask)

    @staticmethod
    def _pending(ask):
        return Denied(ASK_PENDING, "Sent to the owner's phone (ask %s). This is not a refusal: make the same call again "
                      "and it passes once approved." % ask["ask_id"][:8])

    def _ask_at(self, digest):
        return next((a for a in self.asks.values() if a["digest"] == digest), None)

    def _ask_open(self, name, part, request, canon, digest, need, route):
        if len(self.asks) >= MAX_ASKS:
            raise Denied(ASK_BUSY, "%d asks are already waiting on the owner's phone" % MAX_ASKS)
        ask = {"ask_id": secrets.token_hex(16), "name": name, "purpose": request["purpose"], "canon": canon,
               "gen": route["gen"], "digest": digest, "need": need, "factor": route["factor"], "ask_s": route["ask_s"],
               "keep_s": route["keep_s"], "state": "waiting", "event": threading.Event(), "at": self.stamp(),
               "decided": None, "root": tuple(request["root"]), "seat": request["seat"]}
        try:
            text = part.card(json.loads(canon), digest)      # derived from the canonical request alone
        except PART_ERRORS as e:
            self.part_problem("part_error", name, e, "card")
            return None
        if not isinstance(text, str) or not text:
            return None
        ask["text"], ask["text_sha256"] = text, _sha(text.encode("utf-8"))
        self.asks[ask["ask_id"]] = ask
        self.audit("phone_ask", ask=ask["ask_id"], purpose=ask["purpose"], session=ask["root"][0])
        return ask

    @staticmethod
    def _ask_proof(ask, part):
        return {"name": ask["name"], "part": part, "factors": [ask["factor"]], "ask": ask, "ask_id": ask["ask_id"],
                "digest": ask["digest"]}

    def _refuse_denied(self, need):
        if need in self.denials:
            raise Denied(ASK_DENIED, "the owner denied this on the phone; it is not asked again for %d minutes"
                         % (DENY_HOLD_S // 60))

    def _ask_drop(self, ask, why):
        """(lock held)"""
        if self.asks.pop(ask["ask_id"], None) is ask:
            ask["event"].set()                 # a caller waiting on it wakes and finds it gone
            self.audit("phone_drop", ask=ask["ask_id"], reason=why, approved=ask["state"] == "allowed")

    def ask_prune(self):
        """Age out what is old, and what belongs to a session root that exited (lock held; run before every use)."""
        with self.lock:
            for a in list(self.asks.values()):
                held = a["at"] if a["state"] == "waiting" else a["decided"]
                limit = a["ask_s"] if a["state"] == "waiting" else a["keep_s"]
                if self.age(held) >= limit:
                    self._ask_drop(a, "expired")
                elif not gt_ipc.alive(*a["root"]):
                    self._ask_drop(a, "session_root_exit")
            for need in [n for n, s in self.denials.items() if self.age(s) >= DENY_HOLD_S]:
                self.denials.pop(need)

    def _ask_dead(self, ask, snap):
        """Has the generation this ask was made in ended, as the snapshot sees it? (Not: is it usable now.)"""
        if self.parts.get(ask["name"]) is None:
            return True
        request = json.loads(ask["canon"])
        if request["world"] != snap.world(request["root"], request["seat"]):
            return True
        return self._from(snap, ask["name"], self.parts[ask["name"]], "generation") != ask["gen"]

    def ask_live(self, ask, snap):
        """Is this very ask still in the table and in the world it was made in? One that is not is dropped, by identity.
        (lock held; `snap` is the caller's snapshot)"""
        if self.asks.get(ask["ask_id"]) is not ask:
            return False
        if self._ask_dead(ask, snap):
            self._ask_drop(ask, "ended")
            return False
        return True

    def ask_sweep(self, snap=None):
        """Drop the asks of an ended generation, each by identity, in the hold that is looking at it. Run at every
        revocation, at every tick and by every writer of what an ask depends on; never what makes one valid."""
        with self.lock:
            snap = snap or self.snapshot()
            self.ask_prune()
            for ask in [a for a in self.asks.values() if self._ask_dead(a, snap)]:
                self._ask_drop(ask, "ended")

    def asks_waiting(self):
        """The asks no one has answered (lock held by the caller, who is a part listing them)."""
        return [a for a in self.asks.values() if a["state"] == "waiting"]

    def ask_decide(self, ask, decision, snap):
        """The owner's answer, brought by the part that checked it (under this lock, from `snap`) -> True if it counted.
        An answer to an ask that has ended counts for nothing -- a deny of one holds no need. An allow only marks the
        ask: it is spent by commit_proof. A deny holds the need for DENY_HOLD_S and ends every ask of it."""
        with self.lock:
            self.ask_prune()
            if not self.ask_live(ask, snap) or ask["state"] != "waiting":
                return False
            if decision == "allow":
                ask["state"], ask["decided"] = "allowed", self.stamp()
                ask["event"].set()
            else:
                self.denials[ask["need"]] = self.stamp()
                for sibling in [a for a in self.asks.values() if a["need"] == ask["need"]]:
                    self._ask_drop(sibling, "denied")
            return True

    def _claim(self, proof, session, seat, scope, origin, snap):
        """Is this proof's ask still the one the owner allowed, and may it be spent now? (lock held; `snap` is this
        decision's one look) If so it is spent. Everything is read from `snap`, from the ask's own canonical request and
        from the claiming call: nothing is read again."""
        ask = proof["ask"]
        if self.asks.get(ask["ask_id"]) is not ask or ask["state"] != "allowed" or ask["ask_id"] != proof["ask_id"] \
                or ask["digest"] != proof["digest"] or ask["digest"] != self._digest(ask["name"], ask["canon"]):
            return False
        request = json.loads(ask["canon"])
        if request["root"] != list(session.key) or request["seat"] != seat \
                or request["world"] != snap.world(session.key, seat):
            return False
        if self.age(ask["decided"]) >= ask["keep_s"]:              # the deadline, checked here: no tick is needed
            self._ask_drop(ask, "expired")
            return False
        if ask["need"] in self.denials:
            return False
        live = self._from(snap, ask["name"], proof["part"], "eligible", self._need(snap, scope, origin))
        if not isinstance(live, dict) or live.get("gen") != ask["gen"]:
            return False
        self.asks.pop(ask["ask_id"], None)
        self.audit("phone_approval_used", ask=ask["ask_id"], purpose=ask["purpose"])
        return True

    def commit_proof(self, proof, session, seat, scope, origin):
        """Grant on an owner's approval -> the grant, as ONE step in one hold of the authority's lock, from one snapshot:
        the part is still in use, the session root is alive, and the ask is still there and the same, in the world it was
        made in, inside its deadline, not denied since, and the part says from that snapshot that it may approve this
        scope now; then the ask is spent and the grant made, tagged with the generation that PROVED it. Otherwise
        stale_proof, and nothing is granted."""
        got = None
        with self.lock:
            snap = self.snapshot(screen=True)
            if self.parts.get(proof["name"]) is proof["part"] and gt_ipc.alive(*session.key) \
                    and self._claim(proof, session, seat, scope, origin or {}, snap):
                got = self.grant_for(session, proof["factors"], seat, tag=proof["ask"]["gen"], snap=snap)
        if got is None:
            self.audit("stale_proof", session=session.root["pid"], seat=seat, part=proof["name"])
            raise Denied("stale_proof", "what was approved no longer holds (the screen, the policy, the session or the "
                         "stand-in changed since): nothing was granted. Make the call again.")
        return got

    def revoke_instance(self, g, why, snap=None):
        """Revoke this very grant, if it is still the one at its key -> True. A grant made since stays."""
        with self.lock:
            if self.grants.get(g.session_key) is not g:
                return False
            self.revoke_key(g.session_key, why, snap)
            return True

    def revoke_where(self, pick, why):
        """Revoke every grant `pick` chooses -> how many. Chosen and revoked in one hold, each by identity."""
        with self.lock:
            chosen = [g for g in list(self.grants.values()) if pick(g)]
            return sum(1 for g in chosen if self.revoke_instance(g, why))

    @staticmethod
    def part_backed(g):
        """Was this grant made by a part's proof alone? (no factor of core's own)"""
        return not set(g.factors) & set(P.FACTORS)

    def part_standing(self, g, scope, snap=None):
        """What grant `g` is, for `scope`: "serves" (a factor of core's own proved it, or a part's proof that reaches this
        scope); "not_here" (a part's proof that counts but does not reach this scope: confirmed here, for this one
        check); or "void" (a part's proof that no longer counts -- its credential or generation is not the one that
        proved this grant, or it is off -- or one with no part to ask: it is no grant). From `snap`, or from one taken
        now."""
        if not self.part_backed(g):
            return "serves"
        with self.lock:
            snap = snap or self.snapshot()
            level = snap.eff.level(scope)
            got = [self._from(snap, name, part, "serves", g.factors, scope, level, g.tag)
                   for name, part in list(self.parts.items())]
        return "serves" if "serves" in got else "not_here" if "not_here" in got else "void"

    def authorize_use(self, g, scope, stamp, confirmed=False):
        """The last step of every use of a grant a part's proof alone made -> g, with its use recorded. ONE hold, one
        snapshot: this very grant is still the one at its key, it has not expired, its session lives, the policy is the
        one the decision was made under (`stamp`), and the part still says it counts and reaches `scope` -- or, after a
        confirmation at this machine (`confirmed`, made outside the lock), that it counts and does not. An end that took
        the lock first gives stale_proof and no use is recorded. This orders the authorization, not what is done after."""
        stale = Denied("stale_proof", "the grant, the phone's standing or the policy changed while this was decided: "
                       "nothing was granted. Make the call again.")
        with self.lock:
            snap = self.snapshot()
            if self.grants.get(g.session_key) is not g:
                raise stale
            why = g.expired(time.monotonic())
            if why:
                self.revoke_instance(g, why, snap)
                raise stale
            if not gt_ipc.alive(*g.session_key[:2]):
                self.revoke_instance(g, "session_root_exit", snap)
                raise stale
            if snap.stamp != stamp:
                raise stale
            standing = self.part_standing(g, scope, snap)
            if standing == "void":
                self.revoke_instance(g, "void_proof", snap)
                raise stale
            if standing != "serves" and not confirmed:
                raise stale
            g.last_use = time.monotonic()
            return g

    # ------------------------------------------------------------------ files / state
    def path(self, name):
        return os.path.join(self.home, name)

    def enrolment(self):
        return F.read_json(self.path("enrolment.json"), {"factors": {}}) or {"factors": {}}

    def save_enrolment(self, data):
        F.write_json(self.path("enrolment.json"), data, durable=True)

    def change_enrolment(self, change):
        """Read, change and write enrolment.json as one step, so no writer puts back a copy it read before a prompt.
        `change(data)` edits in place; returning False writes nothing."""
        with self.enrolment_lock:
            data = self.enrolment()
            if change(data) is not False:
                self.save_enrolment(data)

    def state(self):
        return F.read_json(self.path("state.json"), {}) or {}

    def save_state(self, st):
        F.write_json(self.path("state.json"), st)

    # ------------------------------------------------------------------ approval floor (M3)
    def _read_floor(self):
        f = F.read_json(self.path(FLOOR_FILE), {}) or {}
        try:
            return {"serial": max(0, int(f.get("serial") or 0)),
                    "hash": f.get("hash") if isinstance(f.get("hash"), str) else None}
        except (TypeError, ValueError, AttributeError):
            return {"serial": 0, "hash": None}

    def approval_floor(self):
        """The highest approval serial accepted so far: the larger of memory and disk (a
        rolled-back or deleted floor file never lowers what this daemon already saw)."""
        disk = self._read_floor()
        with self.lock:
            if disk["serial"] > self._floor["serial"]:
                self._floor = disk
            return dict(self._floor)

    def raise_floor(self, serial, h):
        with self.lock:
            if serial < self._floor["serial"]:
                return
            self._floor = {"serial": int(serial), "hash": h}
            floor = dict(self._floor)
        F.write_json(self.path(FLOOR_FILE), floor)

    def next_approval(self):
        """-> (serial, ts) for a new approval: one above the floor, stamped now."""
        return self.approval_floor()["serial"] + 1, int(time.time())

    def _policy_file_hash(self):
        try:
            with open(self.path("policy.json"), "rb") as f:
                return _sha(f.read())
        except OSError:
            return None

    def reload(self):
        """Re-read the policy when either file changed (cheap: stats, then a read)."""
        stamp = []
        # enrolment.json and state.json are stamped too: an enrolment changes K's usable count,
        # and state.json carries the policy approval.
        for p in [self.path("policy.json"), self.path("enrolment.json"),
                  self.path("state.json"), self.path(FLOOR_FILE), P.relax_marker_path(self.home),
                  self._profile_path()] \
                + list(self.admin_paths or P.admin_paths()):
            try:
                st = os.stat(p)
                stamp.append((p, st.st_mtime_ns, st.st_size))
            except OSError:
                stamp.append((p, None, None))
        stamp = tuple(stamp)
        if stamp == self._policy_stamp and self.eff is not None:
            return self.eff
        user, uprob = _read_user_at(self.path("policy.json"))
        admin, aprob = P.read_admin(self.admin_paths, self.trusted_uids)
        problems = [x for x in (uprob, aprob) if x]
        admin_exists = any(os.path.lexists(p) for p in (self.admin_paths or P.admin_paths())) \
            or (IS_WINDOWS and P._admin_registry() is not None)
        # An unreadable user policy counts as ON (I6): corrupting the file must not be a way
        # to switch unlock off.
        marker = bool(self.state().get("unlock_on")) or P.marker_present(self.home)
        enabled = bool((user or {}).get("enabled")) or admin_exists or bool(uprob) or marker
        # I6: unlock was on in this daemon's life and its files now say otherwise, without a
        # policy_set turning it off: that is a deletion behind the authority's back.
        vanished = self._was_on and not enabled and not self._off_by_policy
        if vanished:
            enabled = True
            problems.append("unlock was on and its policy files were removed or rewritten "
                            "outside gt_unlock.py; everything gated stays locked")
        try:
            merged = P.merge(user if not uprob else None, admin)
        except (P.PolicyError, TypeError, ValueError) as e:
            problems.append("policy invalid: %s" % e)
            merged = P.default_policy()
        if P.relax_marker_present(self.home):
            self._relax_latched = True
        elif self._relax_latched:
            # Review F3: the marker vanished without a policy_set re-enable: tampering, not a choice.
            restored = P.set_relax_marker(self.home, True)
            self.audit("relax", verdict="marker_vanished", restored=bool(restored))
        P.apply_relax_marker(merged, self.home)          # 0.22.0: a tighten-only marker switches standing relax off
        if self._relax_latched:
            merged["relax"] = dict(merged.get("relax") or {}, standing=False)
        eff = P.Effective(merged, problems, enabled)
        # I6: a user policy edited behind the authority's back (not through policy_set) is
        # not trusted until it is approved with a step-up.
        h = self._policy_file_hash()
        if eff.enabled and h is None and not admin_exists and not vanished:
            eff.problems.append("unlock is on (its marker is present) but policy.json is "
                                "missing; everything gated stays locked until a policy is set "
                                "with `gt_unlock.py policy`")
        elif eff.enabled and h is not None:
            why = self._approval_problem(h)
            if why:
                eff.problems.append(why)
        # I6: K above the usable factors locks; it is never lowered.
        if eff.enabled and not eff.problems:
            prob = self._k_problem(eff.policy)
            if prob:
                eff.problems.append(prob)
        self.eff = eff
        self._policy_stamp = stamp
        if eff.enabled:
            self._was_on = True
            self._off_by_policy = False
        return eff

    def off_is_approved(self):
        """True when policy.json on disk is the approved one (review L2): state.json alone is not believed."""
        h = self._policy_file_hash()
        return h is not None and self._approval_problem(h) is None

    # ------------------------------------------------------------------ policy approval (I6)
    def approval_challenge(self, policy_hash, nonce, requester, factor, serial=None, ts=None):
        """The challenge a platform factor signs to approve policy bytes with sha256
        `policy_hash`: the same construction as every other factor challenge, with purpose
        "change" and scope approval_bind(), so the signature binds exactly those bytes AND,
        since review M3 (2026-10-04), the approval's serial and time."""
        return self._challenge(nonce, "change", "policy:" + approval_bind(policy_hash, serial,
                                                                          ts),
                               requester, factor)

    def _serial_problem(self, appr, h):
        """M3: -> None when the approval's serial is not below the floor (equal only for the
        very approval the floor recorded), else why. A serial-less approval (written before
        0.20.1's M3 fix) counts as serial 0: accepted until the first serial'd approval."""
        try:
            serial = int(appr.get("serial") or 0)
        except (TypeError, ValueError):
            return "the policy approval's serial is malformed"
        floor = self.approval_floor()
        if serial < floor["serial"] or (serial == floor["serial"] and floor["serial"] > 0
                                        and floor["hash"] != h):
            return ("the policy approval is older than one already accepted (serial %d, "
                    "highest seen %d): a restored or replayed approval is refused -- approve "
                    "the policy again with `gt_unlock.py policy approve`"
                    % (serial, floor["serial"]))
        return None

    def _accept_serial(self, appr, h):
        try:
            serial = int(appr.get("serial") or 0)
        except (TypeError, ValueError):
            return
        if serial > self.approval_floor()["serial"]:
            self.raise_floor(serial, h)

    def _approval_problem(self, h):
        """-> None when policy.json (sha256 `h`) carries a valid approval, else the reason.

        Review F3 (2026-10-03): the approval used to be a plain sha256 in state.json, which any
        same-user process could write. Where a platform factor (Touch ID / Hello) is enrolled,
        the approval is now that factor's signature over the policy hash, made during the
        step-up that approved it, and verified here under the enrolled public key. Without a
        platform factor (Linux: TOTP only) the hash alone is all there is -- L1, documented.
        Invalid or missing => the caller fails closed (the most restrictive policy, never
        "off")."""
        st = self.state()
        appr = st.get("policy_approval") if isinstance(st.get("policy_approval"), dict) else {}
        enrolled = self.enrolment().get("factors") or {}
        platform = [n for n in P.PLATFORM_FACTORS
                    if n in enrolled and hasattr(self.factors.get(n), "verify")]
        if not platform:
            if appr.get("hash") == h:
                why = self._serial_problem(appr, h)
                if why:
                    return why
                self._accept_serial(appr, h)
                return None
            if h == st.get("policy_approved") and self.approval_floor()["serial"] == 0:
                return None
            return ("policy.json changed outside `gt_unlock.py policy` -- approve it with "
                    "`gt_unlock.py policy approve` (needs your factors)")
        if appr.get("hash") != h:
            return ("policy.json changed outside `gt_unlock.py policy`, or its approval is not "
                    "signed -- approve it with `gt_unlock.py policy approve` (needs Touch ID / "
                    "Windows Hello)")
        name = appr.get("factor")
        if name not in platform:
            return "the policy approval is not signed by an enrolled platform factor"
        # A Secure Enclave key blob is not bound to the binary that made it (verified on this
        # Mac 2026-10-03 18:59): a same-user process holding a NON-biometric key's blob can sign
        # with it at will. Only a key whose use needs a finger / PIN may approve a policy; an
        # enrolment that says otherwise is refused (fail closed), never trusted.
        if (enrolled.get(name) or {}).get("biometric", True) is not True \
                and not getattr(self.factors.get(name), "_test", False):
            return ("the policy approval is signed by a %s key that needs no finger or PIN; "
                    "only a biometric key may approve -- re-enrol %s" % (name, name))
        import base64
        try:
            nonce = base64.b64decode(appr.get("nonce") or "", validate=True)
            sig = base64.b64decode(appr.get("sig") or "", validate=True)
        except (TypeError, ValueError):
            return "the policy approval is malformed"
        serial, ts = appr.get("serial"), appr.get("ts")
        if (serial is None) != (ts is None) or any(
                v is not None and (not isinstance(v, int) or isinstance(v, bool) or v < 0)
                for v in (serial, ts)):
            return "the policy approval's serial / time is malformed"
        ch = self.approval_challenge(h, nonce, str(appr.get("requester") or ""), name,
                                     serial, ts)
        try:
            ok = bool(self.factors[name].verify(enrolled[name], ch, sig))
        except Exception:                                     # noqa: BLE001
            ok = False
        if not ok:
            return "the policy approval's %s signature does not verify" % name
        # M3: a valid signature is not enough -- an OLDER valid approval (a looser policy the
        # owner once approved, restored with its state.json) is a replay.
        why = self._serial_problem(appr, h)
        if why:
            return why
        self._accept_serial(appr, h)
        return None

    def usable_factors(self, policy=None):
        policy = policy or self.eff.policy
        enrolled = self.enrolment().get("factors") or {}
        allowed = set((policy.get("factors") or {}).get("allowed") or [])
        out = []
        for name in ("touchid", "hello", "sso", "totp"):
            if name in enrolled and name in allowed and name in self.factors:
                ok, _why = self.factors[name].available()
                if ok:
                    out.append(name)
        # design 42: on a machine with NO platform factor usable (a Mac with no Touch ID), the Mac password is the
        # strongest factor there is, so it is a usable factor at every scope. Where Touch ID is usable it is not
        # listed here: it never counts toward K and never fills in a factor; it only stands in for Touch ID at an
        # ordinary scope (password_may_stand_in).
        if not any(x in P.PLATFORM_FACTORS for x in out) and self._password_enrolled(policy):
            out.insert(0, "password")
        return out

    def _password_enrolled(self, policy=None):
        policy = policy or self.eff.policy
        enrolled = self.enrolment().get("factors") or {}
        allowed = set((policy.get("factors") or {}).get("allowed") or [])
        fac = self.factors.get("password")
        if fac is None or "password" not in enrolled or "password" not in allowed:
            return False
        return bool(fac.available()[0])

    def password_may_stand_in(self, scope, state):
        """May the Mac password factor replace Touch ID for this scope (design 42)? Only when: the owner turned
        `step_up.password` on, the factor is enrolled and usable, the scope is not fingerprint-only, and three
        password failures in ten minutes have not switched it off until a fingerprint approves."""
        pol = self.eff.policy
        if (pol.get("step_up") or {}).get("password") is not True:
            return False
        if not P.password_scope_ok(scope) or not self._password_enrolled(pol):
            return False
        return not (state or {}).get("password_locked")

    @staticmethod
    def _password_failed(state):
        """Record one failed password approval; three inside the window switch the factor off (state only)."""
        now = time.time()
        recent = [t for t in (state.get("password_fails") or [])
                  if isinstance(t, (int, float)) and now - t < P.PASSWORD_LOCK_WINDOW_S]
        recent.append(now)
        state["password_fails"] = recent
        if len(recent) >= P.PASSWORD_LOCK_FAILS:
            state["password_locked"] = True

    @staticmethod
    def _fingerprint_approved(state):
        """A Touch ID / Hello proof succeeded: the password factor is switched back on and the count cleared."""
        state.pop("password_fails", None)
        state.pop("password_locked", None)

    def _k_problem(self, policy):
        f = policy.get("factors") or {}
        k = int(f.get("required", 1))
        usable = self.usable_factors(policy)
        # M5 (usability run 2026-10-04): name the supported way out. A machine with only TOTP
        # (a Mac without a sensor or the Command Line Tools, a desktop Mac, a PC without Hello)
        # had no route but a hand-edited policy.
        choose = ("enrol more, or choose the factors on purpose: gt_unlock.py policy enable "
                  "--factors %s" % (",".join(usable) or "totp"))
        # A sensor that is gone (lid closed, or lost after the policy was cached) is the one case where fewer usable
        # factors than K is not a problem: _stand_in_rule, K = 2, totp the ONLY usable factor and this host's platform
        # factor the one missing. K itself is never lowered: the code is collected in the platform factor's place and
        # audited as factor_fallback. Strict, an administrator floor, totp_with_platform false, any other usable
        # factor, K above 2 or a foreign platform enrolment all lock as before.
        if len(usable) < k and not self._stand_in_rule(policy):
            return ("K = %d (how many factors must agree to unlock) but only %d factor(s) are "
                    "enrolled and usable here (%s); %s -- K is never lowered silently"
                    % (k, len(usable), ", ".join(usable) or "none", choose))
        one_of = f.get("require_one_of") or []
        # the one exception: a policy where a code may stand in for this host's platform factor (_stand_in_rule)
        if one_of and not set(one_of) & set(usable) and not self._stand_in_rule(policy):
            return ("the policy requires one of %s in every unlock, and none is enrolled and "
                    "usable here; %s" % (", ".join(one_of), choose))
        return None

    # ------------------------------------------------------------------ audit (I8)
    def audit(self, event, **fields):
        """Append one line. -> True when it was written. A caller that must not act without a
        record (write / consent / secret verdicts) refuses on False (review, low)."""
        rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "event": event}
        for k, v in fields.items():
            if v is not None and k not in ("value", "secret", "code", "token", "seed"):
                rec[k] = v
        line = (json.dumps(rec, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
        try:
            fd = os.open(self.path("audit.jsonl"),
                         os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0),
                         0o600)
            try:
                os.write(fd, line)
            finally:
                os.close(fd)
            return True
        except OSError:
            return False

    # ------------------------------------------------------------------ subjects
    def _ident(self, peer):
        return {"pid": peer["pid"], "start": peer["start"]}

    def describe(self, pid):
        """Who asks, in the words a prompt shows. Usability run 2026-10-04: an MCP shim or a
        hook of Claude Code read "Python (pid N)". Now a direct child of `claude` is "Claude
        Code session (pid <claude>)", a deeper descendant names both, and a python process
        names the script it runs. From the kernel's process table only (I1)."""
        def name(info_pid):
            main = gt_ipc.main_script(info_pid)
            if main:
                return os.path.basename(main)
            return os.path.basename(gt_ipc.process_path(info_pid)) or "?"
        try:
            chain, cut = self.chain_of(pid)                   # the walk classify() uses, not a shorter one
        except Exception:                                     # noqa: BLE001
            chain, cut = [], False
        for i, info in enumerate(chain):
            if self.is_claude(info):
                if i <= 1:
                    return "Claude Code session (pid %s)" % info["pid"]
                return "%s (pid %s), a command in Claude Code session (pid %s)" % (
                    name(pid), pid, info["pid"])
        if cut:
            return "%s (pid %s), chain cut: it is deeper than %d links, so who started it is not shown" % (
                name(pid), pid, CHAIN_LIMIT)
        return "%s (pid %s)" % (name(pid), pid)

    def chain_of(self, pid):
        """-> (chain, cut): the kernel's ancestry of `pid` up to the root, at most CHAIN_LIMIT links; `cut` is True
        when the root was not reached within the limit (D2 review M1)."""
        chain = gt_ipc.ancestry(pid, limit=CHAIN_LIMIT + 1)
        return chain[:CHAIN_LIMIT], len(chain) > CHAIN_LIMIT

    def classify(self, peer, job=None):
        """-> (kind, session_root_ident, shim_session_or_None). kind: shim | vault_shim |
        claude | terminal | job. The ancestry walk uses the kernel's parent links (gt_ipc) and goes up to the root,
        so a `claude` ancestor above any depth of shells is found; a chain longer than CHAIN_LIMIT (never reaching the
        root) is refused (Denied "chain_cut")."""
        chain, cut = self.chain_of(peer["pid"])
        if not chain or chain[0]["start"] != peer["start"]:
            raise Denied("peer_gone", "the requesting process could not be identified")
        if cut:
            raise Denied("chain_cut", "the requesting process's chain is longer than %d links and never reaches the "
                         "root: refused (chain cut)" % CHAIN_LIMIT)
        with self.lock:
            for s in self.sessions.values():
                if s.shim and s.shim["pid"] == peer["pid"] and s.shim["start"] == peer["start"]:
                    return "shim", s.root, s
                v = s.vault_shim
                if v and v["pid"] == peer["pid"] and v["start"] == peer["start"]:
                    return "vault_shim", s.root, s
        for info in chain[1:]:
            if self.is_claude(info):
                return "claude", {"pid": info["pid"], "start": info["start"]}, None
        if job:
            return "job", None, None
        if len(chain) > 1:
            return "terminal", {"pid": chain[1]["pid"], "start": chain[1]["start"]}, None
        return "terminal", {"pid": chain[0]["pid"], "start": chain[0]["start"]}, None

    def interactive(self, ident):
        try:
            return bool(self._interactive(ident))
        except Exception:                                     # noqa: BLE001 - fail closed
            return False

    def terminal_claim(self, peer):
        """Is this caller a person's interactive terminal? Only then does its own `tty` flag count (0.23.0)."""
        try:
            return bool(self.classify(peer)[0] == "terminal" and _has_tty(peer) and self.interactive(peer))
        except Exception:                                     # noqa: BLE001 - fail closed
            return False

    def session_for(self, root, kind, session_id=None):
        key = (root["pid"], root["start"])
        with self.lock:
            s = self.sessions.get(key)
            if s is None:
                s = Session(root, kind, session_id)
                self.sessions[key] = s
            elif session_id and not s.session_id:
                s.session_id = session_id
            return s

    def active_grant(self, key):
        with self.lock:
            g = self.grants.get(key)
            if g is None:
                return None
            why = g.expired(time.monotonic())
            if why:
                self.revoke_key(key, why)
                return None
            return g

    # ------------------------------------------------------------------ revocation (I5)
    def revoke_key(self, key, why, snap=None):
        """Revoke one grant (a 3-tuple seat key) or EVERY seat's grant of a session (its
        2-tuple session key). -> a revoked Grant, or None. `snap`: the caller's decision, when it has one."""
        with self.lock:
            if why in ("session_end", "session_root_exit", "shim_exit", "vault_shim_exit", "shim_replaced",
                       "vault_shim_replaced"):
                self.ended[tuple(key)] = self.ended.get(tuple(key), 0) + 1
            keys = [key] if len(key) == 3 else [k for k in self.grants if k[:2] == tuple(key)]
            gone = [g for g in (self.grants.pop(k, None) for k in keys) if g is not None]
            self.sealed_cache.clear()          # every revocation empties it (sealed I2)
            self.ask_sweep(snap)               # what was asked in the generation that just ended goes with it
        for g in gone:
            self.audit("revoke", grant=g.gid, reason=why, session=key[0])
        if gone:
            self.last_revoked = {"at": time.time(), "why": why, "grants": len(gone)}
        self.call_parts("on_revoke", key, why)
        return gone[0] if gone else None

    def presence(self):
        """Is a person's session unlocked right now? Read-only (0.22.0, phase 70): no prompt, no
        factor, no grant id in the answer, and the grants' idle timers are not touched. Any doubt
        -- unlock off, screen locked or unreadable, no desktop seen (Windows over SSH or from a
        service), no unexpired grant -- is "not present"."""
        none = {"active": False, "age_s": None}
        try:
            if not self.reload().enabled:
                return none
            if self._screen_locked():          # also what teaches Windows it has a desktop
                return none
            if not self._desktop_seen():
                return none
        except Exception:                                  # noqa: BLE001 - fail closed
            return none
        now = time.monotonic()
        with self.lock:
            # Age since a factor was PROVED (created), never since the grant was last used: a
            # `check` from a shell refreshes last_use, and must not make an empty room look attended.
            ages = [now - g.created for g in self.grants.values() if g.expired(now) is None]
        return {"active": True, "age_s": int(min(ages))} if ages else none

    def revoke_all(self, why):
        """One hold of the lock: the generation ends, the grants that are there are chosen and each is revoked by
        identity, so a grant made after it is neither refused by a stale mark nor removed by a stale key."""
        with self.lock:
            if why in ("lock", "clock_rollback"):
                self.ended_all += 1
            chosen = list(self.grants.values())
            for g in chosen:
                self.revoke_instance(g, why)
            self.sealed_cache.clear()
            self.ask_sweep()
        self.call_parts("on_revoke_all", why)
        return len(chosen)

    def tick(self):
        """One pass of every time- and process-based revocation trigger."""
        wall, mono = self._clock()
        triggers = ((self.eff.policy if self.eff else {}).get("grant") or {}).get("lock_on")
        lock_on = set(P.LOCK_ON if triggers is None else triggers)      # [] means no optional trigger
        skew = wall - mono
        if wall < self._last_wall - ROLLBACK_S:
            self.revoke_all("clock_rollback")          # always, whatever lock_on says
            self.drop_confirmations("clock_rollback")  # D2: a window's end time is wall-clock
            self.farm_drop_all("clock_rollback")       # U7a: so are farm approvals' and windows'
        elif skew - self._skew > SLEEP_JUMP_S and "sleep" in lock_on:
            self.revoke_all("sleep")
        self._skew = skew
        self._last_wall = wall
        if self.grants and "screen_lock" in lock_on:
            try:
                if self._screen_locked():
                    self.revoke_all("screen_lock")
            except Exception:                           # noqa: BLE001
                pass
        with self.lock:
            sessions = list(self.sessions.values())
        for s in sessions:
            if s.shim and not gt_ipc.alive(s.shim["pid"], s.shim["start"]):
                s.shim = None
                s.had_shim = True
                if "shim_exit" in lock_on:
                    self.revoke_key(s.gkey("main"), "shim_exit")
            if s.vault_shim and not gt_ipc.alive(s.vault_shim["pid"], s.vault_shim["start"]):
                s.vault_shim = None
                s.had_vault_shim = True
                if "shim_exit" in lock_on:
                    self.revoke_key(s.gkey("vault"), "vault_shim_exit")
            if s.kind != "job" and not gt_ipc.alive(s.root["pid"], s.root["start"]):
                self.revoke_key(s.key, "session_root_exit")
                with self.lock:
                    self.sessions.pop(s.key, None)
        with self.lock:
            keys = list(self.grants)
        for k in keys:
            self.active_grant(k)
        with self.lock:
            wids = list(self.confirm_records)
        for wid in wids:
            self.live_confirmation(wid)
        self.farm_prune()
        self.ask_sweep()
        self.call_parts("on_tick")

    # ------------------------------------------------------------------ hosted send approvals and windows (U7a)
    def _farm_over(self, rec):
        wall, mono = self._clock()
        return wall >= rec["ends_at"] or mono >= rec["mono_end"]

    def farm_prune(self):
        """Drop every farm approval and window past its end (and every window whose anchor is gone)."""
        with self.lock:
            gone_a = [k for k, r in self.farm_approvals.items() if self._farm_over(r)]
            for k in gone_a:
                self.farm_approvals.pop(k, None)
            gone_w = [(k, r) for k, r in self.farm_windows.items() if self._farm_over(r)]
            for k, _r in gone_w:
                self.farm_windows.pop(k, None)
        for k in gone_a:
            self.audit("farm_approval_drop", reason="expired", pending=k[:12])
        for _k, r in gone_w:
            self.audit("farm_window_drop", reason="expired", window=r["window_id"], engine=r["engine"])
        for k, r in list(self.farm_windows.items()):
            self.live_farm_window(k)

    def farm_drop_all(self, why):
        with self.lock:
            na, nw = len(self.farm_approvals), list(self.farm_windows.values())
            self.farm_approvals.clear()
            self.farm_windows.clear()
        if na:
            self.audit("farm_approval_drop", reason=why, n=na)
        for r in nw:
            self.audit("farm_window_drop", reason=why, window=r["window_id"], engine=r["engine"])
        return na + len(nw)

    def farm_approval_put(self, rec):
        """Store one owner decision (made by farm_send_decide after the platform factor). A later decision on the
        same pending id replaces it."""
        with self.lock:
            self.farm_approvals[rec["pending_id"]] = rec

    def farm_approval_take(self, pending_id, engine, body_sha256, equal):
        """ONE take per decision: the record is POPPED under the lock before it is judged, so a replay, a second
        broker or a bait-and-switch attempt finds nothing. -> the record when it is a live APPROVAL for this engine
        whose body hash (or its max_output_tokens variant's) equals `body_sha256` in full (`equal`, constant time);
        else Denied: no_approval (none, used or expired), declined, or mismatch (engine or body; the decision is
        used up all the same)."""
        with self.lock:
            rec = self.farm_approvals.pop(pending_id, None)
        if rec is None:
            raise Denied("no_approval", "no owner approval is waiting for this request (never given, already used, "
                         "or expired)")
        if self._farm_over(rec):
            raise Denied("no_approval", "the owner approval for this request expired")
        if rec["decision"] != "approve":
            raise Denied("declined", "the owner declined this request")
        same_body = [equal(body_sha256, h) for h in rec["hashes"]]       # every hash compared, no early exit
        if not (rec["engine"] == engine and any(same_body)):
            raise Denied("mismatch", "the request does not match what the owner approved (engine or exact body); "
                         "the approval is used up")
        return rec

    def farm_window_put(self, rec):
        """Open (or replace) the window for rec["engine"]."""
        with self.lock:
            old = self.farm_windows.get(rec["engine"])
            self.farm_windows[rec["engine"]] = rec
        if old is not None:
            self.audit("farm_window_drop", reason="replaced", window=old["window_id"], engine=old["engine"])

    def farm_window_drop(self, engine, why, window_id=None):
        with self.lock:
            rec = self.farm_windows.get(engine)
            if rec is None or (window_id is not None and rec["window_id"] != window_id):
                return False
            self.farm_windows.pop(engine, None)
        self.audit("farm_window_drop", reason=why, window=rec["window_id"], engine=engine)
        return True

    def live_farm_window(self, engine):
        """-> the live window for `engine`, or None; one past its end or whose anchor is gone is dropped for good."""
        with self.lock:
            rec = self.farm_windows.get(engine)
        if rec is None:
            return None
        if self._farm_over(rec):
            self.farm_window_drop(engine, "expired", rec["window_id"])
            return None
        a = rec["anchor"]
        if not gt_ipc.alive(a["pid"], a["start"]):
            self.farm_window_drop(engine, "anchor_gone", rec["window_id"])
            return None
        return rec

    def farm_window_take(self, engine, nbytes, window_id=None):
        """Spend `nbytes` of the live window for `engine`, atomically (all or nothing). `window_id` (U10): spend only
        from THAT window (the one the broker read in farm_window_status), so a window closed and reopened in between
        gives nothing. -> (window_id, remaining, ends_at); Denied no_window (none, another window, expired, anchor
        gone, restarted) or window_budget (not enough left)."""
        rec = self.live_farm_window(engine)
        if rec is None or (window_id is not None and rec["window_id"] != window_id):
            raise Denied("no_window", "no hosted send window is open for this engine")
        with self.lock:
            cur = self.farm_windows.get(engine)
            if cur is not rec or self._farm_over(rec):
                raise Denied("no_window", "no hosted send window is open for this engine")
            if nbytes > rec["remaining"]:
                raise Denied("window_budget", "the window's byte budget does not cover this send (%d left)"
                             % rec["remaining"])
            rec["remaining"] -= nbytes
            return rec["window_id"], rec["remaining"], rec["ends_at"]

    # ------------------------------------------------------------------ run-window records (D2)
    def drop_confirmations(self, why):
        with self.lock:
            gone = list(self.confirm_records)
            self.confirm_records.clear()
        for wid in gone:
            self.audit("confirmation_drop", reason=why, window=wid)
        return len(gone)

    def drop_confirmation(self, window_id, why):
        with self.lock:
            rec = self.confirm_records.pop(window_id, None)
        if rec is not None:
            self.audit("confirmation_drop", reason=why, window=window_id)
        return rec is not None

    def live_confirmation(self, window_id):
        """-> the live record for `window_id`, or None. A record past its end time, or whose anchor is gone
        (pid dead or start time changed), is dropped here for good."""
        with self.lock:
            rec = self.confirm_records.get(window_id)
        if rec is None:
            return None
        wall, _mono = self._clock()
        if wall >= rec["ends_at"]:
            self.drop_confirmation(window_id, "expired")
            return None
        a = rec["anchor"]
        if not gt_ipc.alive(a["pid"], a["start"]):
            self.drop_confirmation(window_id, "anchor_gone")
            return None
        return rec

    # ------------------------------------------------------------------ factor collection
    def _challenge(self, nonce, purpose, scope, requester, factor):
        blob = json.dumps({"v": 1, "purpose": purpose, "scope": scope, "requester": requester,
                           "factor": factor}, sort_keys=True).encode("utf-8")
        return hashlib.sha256(b"gt-unlock-challenge\0" + nonce + b"\0" + blob).digest()

    def collect(self, ctx, purpose, scope, requester, *, k=None, need_platform=False,
                use_recovery=False, evidence=None, only=None, op=None):
        """Run K factors (I2). -> list of factor names that passed. Raises Denied.
        `evidence` (a dict) receives the nonce and each platform factor's signature, for an
        approval that must be verifiable later (policy approval, F3). `only` (a tuple of factor
        names) narrows the factors this collection may use (the farm actions under hosted_gate
        standard: an authenticator code, never another weaker factor)."""
        if op is not None and op not in COLLECT_OPS:
            raise ValueError("unknown collect op")
        ctx.confirmation = (op in CONFIRMATION_OPS)
        pol = self.eff.policy
        f = pol.get("factors") or {}
        k = int(k if k is not None else f.get("required", 1))
        usable = [x for x in self.usable_factors() if only is None or x in only]
        enrolled = self.enrolment().get("factors") or {}
        plan = []
        if use_recovery:
            if F.RecoveryFactor().remaining(self.home) <= 0:
                raise Denied("no_recovery", "no unused recovery codes")
            plan.append("recovery")
        platform_usable = [x for x in usable if x in P.PLATFORM_FACTORS]
        one_of = [x for x in (f.get("require_one_of") or []) if x in usable]
        # a signing op (design CE0 phase 2): with TOTP enrolled, a code can sign where no platform factor can
        totp_sign = (op in TOTP_SIGN_OPS and evidence is not None and need_platform and only is None
                     and k == 1 and not use_recovery and self.totp_choice_allowed())
        if need_platform:
            if not platform_usable:
                if not totp_sign:
                    raise Denied("no_platform_factor", "this needs Touch ID or Windows Hello, and "
                                 "neither is enrolled and usable")
                nonce = secrets.token_bytes(32)
                evidence["nonce"], evidence["requester"], evidence["sigs"] = nonce, requester, {}
                return self._collect_totp_signature(ctx, nonce, purpose, scope, requester, evidence, op,
                                                    enrolled)
            plan.append(platform_usable[0])
        elif one_of and not use_recovery:
            plan.append(one_of[0])
        for name in usable:
            if len(plan) >= k:
                break
            if name not in plan:
                plan.append(name)
        if len(plan) < k:
            raise Denied("factors_unavailable", "%d factor(s) required, %d usable" %
                         (k, len(set(plan))))
        # design 42: where the owner allows it, the Mac password factor (a key the OS opens with the fingerprint OR
        # the login password) takes Touch ID's place for an ordinary scope, in an unlock or a step-up only. A call
        # narrowed with `only` (the farm confirms, policy approvals with evidence) is never touched.
        if only is None and evidence is None and purpose in ("unlock", "step_up") and plan \
                and plan[0] == "touchid" and self.password_may_stand_in(scope, ctx.state):
            plan[0] = "password"
        nonce = secrets.token_bytes(32)
        done = []
        if evidence is not None:
            evidence["nonce"], evidence["requester"], evidence["sigs"] = nonce, requester, {}
        for name in plan:
            fac = self.factors.get(name) if name != "recovery" else F.RecoveryFactor()
            ch = self._challenge(nonce, purpose, scope, requester, name)
            try:
                proof = fac.prove(enrolled.get(name) or {}, ch, ctx)
                if evidence is not None and name in P.PLATFORM_FACTORS \
                        and isinstance(proof, (bytes, bytearray)):
                    evidence["sigs"][name] = bytes(proof)
            except F.FactorError as e:
                # Three wrong password approvals in ten minutes switch the stand-in off until a fingerprint
                # approves. Only where Touch ID is usable: a password-only Mac must never lock itself out.
                if name == "password" and e.code == "wrong" \
                        and any(x in P.PLATFORM_FACTORS for x in self.usable_factors()):
                    self._password_failed(ctx.state)
                self.save_state(ctx.state)
                self.audit("factor_failed", factor=name, scope=scope, requester=requester,
                           reason=e.code, op=op,
                           channel=getattr(ctx, "channel", None),
                           deny_reason=getattr(ctx, "deny_reason", None))
                if totp_sign and name in P.PLATFORM_FACTORS \
                        and e.code in ("cancelled", "unavailable", "timeout",
                                       "helper_failed", "locked_out"):
                    try:
                        return self._collect_totp_signature(ctx, nonce, purpose, scope, requester, evidence, op,
                                                            enrolled)
                    except Denied as d:
                        if d.code == "totp_resign" and e.code == "cancelled":
                            raise Denied(d.code, "%s was cancelled; " % ("Windows Hello" if name == "hello" else "Touch ID")
                                             + d.message, d.hints)
                        raise
                if name in P.PLATFORM_FACTORS \
                        and e.code in ("cancelled", "unavailable", "timeout",
                                       "helper_failed", "locked_out") \
                        and (ctx.confirmation or op == "relax") and evidence is None and only is None \
                        and k == 1 and not use_recovery and self.totp_choice_allowed():
                    ch = self._challenge(nonce, purpose, scope, requester, "totp")
                    try:
                        self.factors["totp"].prove(enrolled.get("totp") or {}, ch, ctx)
                    except F.FactorError as totp_error:
                        self.save_state(ctx.state)
                        self.audit("factor_failed", factor="totp", scope=scope,
                                   requester=requester, reason=totp_error.code, op=op,
                                   channel=getattr(ctx, "channel", None),
                                   deny_reason=getattr(ctx, "deny_reason", None))
                        raise Denied("factor_" + totp_error.code,
                                     "totp: %s" % totp_error.message)
                    done = ["totp"]
                    self.audit("factor_fallback", factor="totp", scope=scope,
                               requester=requester, op=op, reason=e.code)
                    break
                raise Denied("factor_" + e.code, "%s: %s" % (name, e.message))
            done.append(name)
            if name in P.PLATFORM_FACTORS:
                self._fingerprint_approved(ctx.state)
        self.save_state(ctx.state)
        return done

    def _collect_totp_signature(self, ctx, nonce, purpose, scope, requester, evidence, op, enrolled):
        """A signing op, signed with the authenticator code (design CE0 phase 2). Order: the legacy check (before any
        prompt), the code (checked and consumed durably by the totp state), and only then the signing key.
        -> ["totp"], with the signature in evidence["sigs"]["totp"] and the public key in evidence["sign_pub"]."""
        def _hex(v, n):
            return isinstance(v, str) and len(v) == n and all(c in "0123456789abcdef" for c in v)

        def _legacy():
            return Denied("totp_resign", "re-enrol TOTP to enable signing with a code "
                          "(gt_unlock.py enroll totp)")

        def _save_without_totp():
            # the verifier fields belong to totp_state.update: never put an older snapshot of them back
            self.save_state({k: v for k, v in ctx.state.items() if k != "totp"})

        rec = enrolled.get("totp") or {}
        if not (_hex(rec.get("sign_pub"), 64) and _hex(rec.get("sign_gen"), 16)):
            raise _legacy()
        try:
            # a missing or unreadable key refuses BEFORE the code prompt, so a code is never spent for nothing
            seed = F.TotpFactor().read_sign_key(self.home, rec["sign_gen"])
            if F.ed25519.public_key(seed).hex() != rec["sign_pub"]:
                raise _legacy()
        except F.FactorError:
            raise _legacy()
        ch = self._challenge(nonce, purpose, scope, requester, "totp")
        try:
            self.factors["totp"].prove(rec, ch, ctx)
        except F.FactorError as e:
            _save_without_totp()
            self.audit("factor_failed", factor="totp", scope=scope, requester=requester, reason=e.code, op=op,
                       channel=getattr(ctx, "channel", None), deny_reason=getattr(ctx, "deny_reason", None))
            raise Denied("factor_" + e.code, "totp: %s" % e.message)
        with self.enrolment_lock:
            rec = (self.enrolment().get("factors") or {}).get("totp") or {}
            if not (_hex(rec.get("sign_pub"), 64) and _hex(rec.get("sign_gen"), 16)):
                raise _legacy()
            try:
                sig = F.TotpFactor().sign(self.home, rec["sign_gen"], ch)
            except F.FactorError as e:
                raise Denied("factor_" + e.code, e.message)
        evidence["sigs"]["totp"] = bytes(sig)
        evidence["sign_pub"] = rec["sign_pub"]
        self.audit("factor_fallback", factor="totp", scope=scope, requester=requester, op=op)
        return ["totp"]

    def _ctx(self, reason, conn, rid, tty):
        def ask(need):
            if conn is None:
                return None
            try:
                return conn.ask(rid, need)
            except (gt_ipc.IpcError, OSError, ValueError):
                return None
        return F.Context(self.home, reason, ask_client=ask, state=self.state(),
                         policy=self.eff.policy, tty=bool(tty))

    def _prompting(self, root_key):
        """One prompt flow at a time, and a short cooldown after a refusal, so a process
        cannot carpet the screen with prompts hoping one is approved by reflex."""
        last = self.cooldown.get(root_key)
        if last and time.monotonic() - last < PROMPT_COOLDOWN_S:
            raise Denied("cooldown", "a recent request was refused; wait %d s before asking "
                         "again" % max(1, int(PROMPT_COOLDOWN_S - (time.monotonic() - last))
                                       + 1))
        if not self.prompt_lock.acquire(timeout=0.1):
            raise Denied("busy", "another unlock prompt is open")
        return self.prompt_lock

    def totp_choice_allowed(self):
        """May a person who has a platform factor choose the authenticator code instead (owner ruling 2026-12-15, restated
        2026-12-18)? On unless the policy says `step_up.totp_with_platform: false`. Never for a call that needs a signature."""
        if "totp" not in self.usable_factors():
            return False
        return (self.eff.policy.get("step_up") or {}).get("totp_with_platform", True) is not False

    # ---- TOTP code-alone unlock (owner ruling 2026-12-27, standard profile only)
    PLATFORM_DENIED = ("factor_cancelled", "factor_unavailable", "factor_timeout",
                       "factor_helper_failed", "factor_locked_out")

    def _profile_path(self):
        """<unlock home>/../../vault-config.json, never from $HOME."""
        return os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(self.home))), "vault-config.json")

    def _standard_profile(self):
        """Is the farm's hosted_gate profile `standard`? Read from the file every time it is asked (never cached).
        For this path a missing or unreadable file counts as strict."""
        import gt_unlockd_methods as M
        path = self._profile_path()
        if not os.path.isfile(path):
            return False
        try:
            return M.farm_gate_profile(path) == "standard"
        except Exception:                                     # noqa: BLE001 - fail closed
            return False

    def _stand_in_rule(self, policy):
        """THE rule, on a policy: may ONE authenticator code stand in for this host's platform factor? Only when the
        policy needs one factor -- or two, where the second can only be this host's platform factor: it is enrolled
        and allowed here, and no usable factor other than it and totp exists (a missing or cancelled platform factor
        counts for at most ONE factor, a foreign platform enrolment for none, and no security key, SSO or password
        factor is ever dropped; so K above 2 is always no) --, step_up.totp_with_platform is not false, no administrator floor asks for
        more than a code, both required lists are empty or name only this host's platform factor or totp, totp is
        enrolled, allowed and usable, and the profile (read now) is standard. Any doubt is no."""
        try:
            f = policy.get("factors") or {}
            k = int(f.get("required", 1))
            if k not in (1, 2):
                return False
            if (policy.get("step_up") or {}).get("totp_with_platform", True) is False:
                return False
            if (policy.get(P.ADMIN_FLOOR_KEY) or {}).get("code_alone_ok", True) is not True:
                return False
            ok = {HOST_PLATFORM, "totp"}
            for key in ("require_one_of", "require_any_of"):
                if not set(f.get(key) or []) <= ok:
                    return False
            usable = self.usable_factors(policy)
            if "totp" not in usable:
                return False
            if k == 2:
                # the code stands in for ONE factor, and only for this host's own platform factor
                enrolled = self.enrolment().get("factors") or {}
                allowed = set(f.get("allowed") or [])
                if HOST_PLATFORM not in enrolled or HOST_PLATFORM not in allowed:
                    return False
                if set(usable) - {HOST_PLATFORM, "totp"}:
                    return False          # another factor is usable: it is never dropped for a lone code
            return self._standard_profile()
        except Exception:                                     # noqa: BLE001 - fail closed
            return False

    def may_stand_in(self, eff):
        """The ONE eligibility rule for a code in the platform factor's place: unlock on, not failed closed, and
        _stand_in_rule on this decision's own policy. Used by the fallback after the platform factor is denied, by
        the sensor-gone case and by an explicit factor='totp' choice the lists do not admit; there is no other."""
        try:
            return bool(eff.enabled and not eff.failed_closed and self._stand_in_rule(eff.policy))
        except Exception:                                     # noqa: BLE001 - fail closed
            return False

    def _code_in_place(self, eff, factor):
        """Would this unlock put a lone code where the policy asks for something else (so it needs may_stand_in)?
        An explicit factor='totp': when a required list does not name totp, or an administrator floor asks for more
        than a code. No choice: when a required list has no usable member (never filtered away to nothing), or the
        enrolled platform factor is not usable, the floor asks for more than a code, and a lone code is what
        ordinary collection would take."""
        pol = eff.policy
        f = pol.get("factors") or {}
        one_of = list(f.get("require_one_of") or [])
        lists = [x for x in (one_of, list(f.get("require_any_of") or [])) if x]
        floor_no = (pol.get(P.ADMIN_FLOOR_KEY) or {}).get("code_alone_ok", True) is not True
        if factor == "totp":
            return floor_no or any("totp" not in x for x in lists)
        usable = self.usable_factors(pol)
        if any(not set(x) & set(usable) for x in lists):
            return True
        # fewer usable factors than K (the sensor is gone): ordinary collection cannot meet the policy, so only
        # may_stand_in can let a code through; a K that cannot be read is treated the same (and is then refused)
        try:
            if len(usable) < int(f.get("required", 1)):
                return True
        except (TypeError, ValueError):
            return True
        enrolled = self.enrolment().get("factors") or {}
        sensor_gone = any(n in enrolled for n in P.PLATFORM_FACTORS) \
            and not any(x in P.PLATFORM_FACTORS for x in usable)
        pick = next((x for x in one_of if x in usable), usable[0] if usable else None)
        try:
            one = int(f.get("required", 1)) == 1
        except (TypeError, ValueError):
            one = False
        return bool(floor_no and sensor_gone and one and pick == "totp")

    def _platform_denied(self, d):
        return d.code in self.PLATFORM_DENIED and d.message.startswith(
            tuple(n + ":" for n in P.PLATFORM_FACTORS))

    def _unlock_now(self, session, ctx, scope, requester, seat, factor):
        """Every non-recovery unlock -> the grant. The policy stamp is taken before the prompt; a code in the
        platform factor's place is collected only under may_stand_in (decided before the prompt, or after the
        platform factor was denied); the grant is made in ONE hold of the lock, from one snapshot whose stamp is
        that same one, with unlock on and not failed closed. The code's own Denied when the code fails (lockout
        counting is the totp factor's, saved by collect)."""
        eff = self.reload()
        stamp = self.policy_stamp(eff)
        only, k, stood = (("totp",) if factor == "totp" else None), None, None
        if self._code_in_place(eff, factor):
            if not self.may_stand_in(eff):
                raise Denied("factor_required", "a factor the policy requires is not usable or was not chosen, and "
                             "an authenticator code may not take its place here")
            only, k, stood = ("totp",), 1, ("chosen" if factor == "totp" else "the required factor is not usable")
        try:
            try:
                used = self.collect(ctx, "unlock", scope, requester, k=k, only=only, op="unlock")
            except Denied as d:
                if only is not None or not self._platform_denied(d) or not self.may_stand_in(self.reload()):
                    raise
                stood = d.code
                used = self.collect(ctx, "unlock", scope, requester, k=1, only=("totp",), op="unlock")
        except Denied:
            self.cooldown[session.key] = time.monotonic()
            raise
        with self.lock:
            snap = self.snapshot()
            if snap.stamp != stamp or not snap.eff.enabled or snap.eff.failed_closed \
                    or (stood and not self.may_stand_in(snap.eff)):
                raise Denied("policy_changed", "the unlock policy changed while the prompt was open: nothing was "
                             "granted. Make the call again.")
            g = self.grant_for(session, used, seat, snap=snap)
        if stood:
            self.audit("factor_fallback", factor="totp", scope=scope, requester=requester, op="unlock",
                       reason="single code unlocked: %s" % stood, grant=g.gid)
        return g

    def do_unlock(self, session, requester, scope, reason, conn, rid, tty, use_recovery=False,
                  seat="main", options=None, origin=None, factor=None):
        """Collect K factors and grant `session`'s `seat` (L4). `factor="totp"`: the person chose the authenticator
        code in place of Touch ID; nothing else is ever chosen by the caller."""
        if factor is not None:
            if factor != "totp" or use_recovery:
                raise Denied("bad_request", "factor can only be totp, and not with a recovery code")
            if not self.totp_choice_allowed():
                raise Denied("totp_not_allowed", "the authenticator code is not available here: it is not enrolled, "
                             "or the policy turns it off for unlock")
        head = "%s asks to unlock gt%s." % (requester, " for %s" % scope if scope else "")
        if factor == "totp":
            head += " Approve with the code from your authenticator app (weaker than Touch ID)."
        text = prompt_text(head, reason)
        # a part may collect this proof itself (no prompt here: no prompt lock, no cooldown)
        if not use_recovery and factor is None:
            origin = origin or {}
            proof = self.stand_in(session, seat, scope, origin, options)
            if proof:
                return self.commit_proof(proof, session, seat, scope, origin)
        lk = self._prompting(session.key)
        try:
            ctx = self._ctx(text, conn, rid, tty)
            g = None
            if use_recovery:                    # the recovery-code path, exactly as it was
                try:
                    used = self.collect(ctx, "unlock", scope, requester, use_recovery=True, op="unlock")
                except Denied:
                    self.cooldown[session.key] = time.monotonic()
                    raise
            else:
                g = self._unlock_now(session, ctx, scope, requester, seat, factor)
        finally:
            lk.release()
        if g is None:
            g = self.grant_for(session, used, seat)
        if ctx.state.get("needs_reenrol"):
            self.audit("recovery_used", grant=g.gid, reason="re-enrolment required")
        return g

    def grant_for(self, session, used, seat="main", tag=None, snap=None):
        """Make `session`'s `seat` grant. `snap`: the decision's own look, when it has one (a part's proof is always made
        from one); otherwise the policy is read now."""
        gp = (snap.eff if snap is not None else self.reload()).policy.get("grant") or {}
        g = Grant(session.gkey(seat), used, int(gp.get("ttl_s", 28800)),
                  int(gp.get("idle_s", 900)), int(gp.get("keepalive_s", 7200)))
        g.tag = tag
        with self.lock:
            self.grants[session.gkey(seat)] = g
        self.audit("grant", grant=g.gid, factors=",".join(used), session=session.root["pid"],
                   kind=session.kind, seat=seat)
        return g

    def satisfies_step_up(self, factors):
        """Would `factors`, collected just now, be what step_up() asks for? The platform
        factor where one is usable; otherwise any factor but a recovery code."""
        factors = [f for f in factors if f in P.FACTORS]      # a part's proof is never a step-up
        plat = [x for x in self.usable_factors() if x in P.PLATFORM_FACTORS]
        if plat:
            return any(f in P.PLATFORM_FACTORS for f in factors)
        return any(f != "recovery" for f in factors)

    def confirm_here(self, session, requester, scope, text, conn, rid, tty, info=None):
        """One fresh confirmation at this machine -> the factor names used. step-up = one fresh PLATFORM factor where
        one is enrolled; TOTP otherwise (Linux), which the status output labels as the weaker step-up it is."""
        plat = [x for x in self.usable_factors() if x in P.PLATFORM_FACTORS]
        lk = self._prompting(session.key)
        try:
            ctx = self._ctx(text, conn, rid, tty)
            used = self.collect(ctx, "step_up", scope, requester, k=1, need_platform=bool(plat),
                                op="step_up")
            if isinstance(info, dict):
                info["channel"] = ctx.channel
            return used
        finally:
            lk.release()

    def step_up_fresh(self, g, policy, now):
        fresh = int((policy.get("step_up") or {}).get("fresh_s", 60))
        if g.step_up_at is None or now - g.step_up_at > fresh:
            return False
        via = getattr(g, "step_up_via", None)
        if via == "terminal" and P.confirm_mode(policy) != "terminal":
            return False
        return True

    def step_up(self, session, g, requester, scope, reason, conn, rid, tty, always=False):
        """A fresh confirmation, at THIS machine: the owner's phone never gives one."""
        now = time.monotonic()
        if not always and self.step_up_fresh(g, self.reload().policy, now):
            return g
        head = "%s asks for a fresh confirmation for %s." % (requester, scope)
        info = {}
        used = self.confirm_here(session, requester, scope, prompt_text(head, reason), conn, rid, tty,
                                 info=info)
        # design 42: a password approval counts for THIS action only. It never makes the grant "fresh", so it cannot
        # stand in for a fingerprint at another scope inside the window.
        if any(x in P.FACTORS and x != "password" for x in used):
            g.step_up_at = time.monotonic()
            g.step_up_via = ("terminal" if info.get("channel") == "terminal"
                             else "totp" if "totp" in used
                             and not any(x in P.PLATFORM_FACTORS for x in used)
                             else None)
        self.audit("step_up", grant=g.gid, factors=",".join(used), scope=scope)
        return g

    def fresh_confirmation(self, session, requester, why, conn, rid, tty):
        """ONE fresh factor, asked for now whatever the grant's step-up timer says (0.22.0, relax):
        the platform factor where one is enrolled, TOTP otherwise -- the same bar step_up() sets.
        -> the factor names used. Raises Denied when it is not given."""
        usable = self.usable_factors()
        plat = [x for x in usable if x in P.PLATFORM_FACTORS]
        # Review F5: name the session being relaxed (its root pid and executable, from the kernel),
        # so a prompt raised from a window the person did not open still says what it changes.
        text = prompt_text("%s asks to stop asking you for a fresh confirmation in %s."
                           % (requester, self.describe(session.root["pid"])), why)
        lk = self._prompting(session.key)
        try:
            ctx = self._ctx(text, conn, rid, tty)
            return self.collect(ctx, "step_up", "relax", requester, k=1, need_platform=bool(plat),
                                op="relax")
        finally:
            lk.release()

    # ------------------------------------------------------------------ the decision
    def evaluate(self, peer, scope, *, subject=None, request=False, reason="", conn=None,
                 rid=None, tty=False, job=None, context=None, options=None):
        """-> {"allowed": bool, "code", "message", "grant", "level"}. Never raises."""
        eff = self.reload()
        target = subject or peer
        try:
            if not eff.enabled:
                return self._verdict(True, "disabled", "unlock is off", None, "off", scope,
                                     target)
            if eff.failed_closed:                                    # I6
                return self._verdict(False, "failed_closed", "; ".join(eff.problems), None,
                                     "deny", scope, target)
            level = eff.level(scope)
            if level == "deny":
                return self._verdict(False, "denied", "policy denies %s" % scope, None, level,
                                     scope, target)
            kind, root, shim_session = self.classify(target, job=job)
            if kind == "job":                                        # I7
                allowed = {(e.get("job"), e.get("scope"))
                           for e in (eff.policy.get("unattended") or {}).get("allowed") or []}
                ok = (job, scope) in allowed and P.unattended_scope_ok(scope)
                return self._verdict(ok, "unattended" if ok else "not_allowed_unattended",
                                     "job %s %s %s" % (job, "may use" if ok else "may not use",
                                                       scope), None, level, scope, target,
                                     must_audit=_must_audit(scope))
            # I4: the door. Under mcp_only only the registered shim gets lotr:* -- and, since
            # the review's F4, the broker's scopes too: a secret is bound to the exact
            # requesting process, exactly like lotr:*.
            if (scope.startswith(("lotr:", "secret:")) or scope in BROKER_SCOPES) \
                    and eff.policy.get("door") == "mcp_only" and kind in ("claude",
                                                                          "vault_shim"):
                return self._verdict(False, "mcp_only", "%s is served only to the "
                                     "registered MCP shim (door: mcp_only); a process started "
                                     "from the session's shell is refused"
                                     % ("lotr" if scope.startswith("lotr:") else scope),
                                     None, level, scope, target)
            # gt sandbox mode (0.20.1): the vault and locked-folder scopes are served only by
            # the session's registered gt vault MCP server, never Bash and never LOTR's shim.
            if scope.startswith((VAULT_PREFIX, IO_PREFIX, "gt:lock:")) and eff.policy.get("door") == "mcp_only" \
                    and kind in ("claude", "shim"):
                return self._verdict(False, "mcp_only", "%s is served only to the session's "
                                     "registered gt vault MCP server (door: mcp_only); a "
                                     "process started from the session's shell is refused"
                                     % scope, None, level, scope, target)
            # F6 + H2: read_without_unlock is for a person at a terminal. A "terminal" peer
            # with no controlling terminal (a double-forked orphan, a daemon) -- or an ORPHAN
            # that gave itself one (setsid + openpty + TIOCSCTTY; review H2, 2026-10-04): no
            # login shell above it, its chain ending at init/launchd -- is not a person at a
            # terminal, so lotr:, vault, IO and locked-folder scopes need an explicit grant.
            if level == "open" and kind == "terminal" \
                    and scope.startswith(("lotr:", "gt:lotr:", VAULT_PREFIX, IO_PREFIX, "gt:lock:")) \
                    and not (_has_tty(target) and self.interactive(target)):
                level = "unlocked"
            if level == "open":
                return self._verdict(True, "open", "open scope", None, level, scope, target,
                                     must_audit=_must_audit(scope))     # an open write is on record too
            session = shim_session or self.session_for(root, kind)
            seat = seat_of(kind)
            g = self.active_grant(session.gkey(seat))
            if g is not None and self.part_standing(g, scope) == "void":
                self.revoke_instance(g, "void_proof")        # a proof that no longer counts is no grant at all
                g = None
            origin = {"pid": peer.get("pid"), "subject_pid": subject.get("pid") if subject else None,
                      "context": context}
            confirmed_here = False          # this request's own unlock was a step-up's factor
            pw_here = False                 # ... or the Mac password (design 42), for this action only
            confirmed = False               # a confirmation at this machine, for this one check (a part's grant)
            used = []
            requester = self.describe(peer["pid"]) if request else None
            if request and scope == "gt:code:write":
                # design 27 C2: the authority words the code-write prompt itself -- the requester's script PATH
                # from the kernel, then the verdict, version, label and serial it is handed (validated, never
                # free text); the caller's reason follows only as the quoted, unverified claim
                requester = code_write_requester(requester, gt_ipc.main_script(peer["pid"])
                                                 or gt_ipc.process_path(peer["pid"]), context)
            if g is None:
                if not request:
                    return self._verdict(False, "locked", "gt is locked; unlock first", None,
                                         level, scope, target,
                                         hints=["gt_unlock.py unlock", "or call again and "
                                                "approve the prompt"])
                g = self.do_unlock(session, requester, scope, reason, conn, rid, tty,
                                   seat=seat, options=options, origin=origin)
                # M6 (usability run 2026-10-04): the factors just collected FOR THIS VERY
                # REQUEST are its fresh confirmation, when they are what a step-up would ask
                # for (the platform factor where one is usable; else any non-recovery factor).
                # Asking again made TOTP-only machines type two codes from two 30 s windows
                # for one command. A grant made earlier still steps up as before.
                if g.step_up_at is None and self.satisfies_step_up(g.factors):
                    g.step_up_at = g.created
                confirmed_here = self.satisfies_step_up(g.factors)
                # design 42: the unlock this very request just made was done with the Mac password at an ordinary
                # scope: that is this request's confirmation, for this action only (it sets no step_up_at).
                pw_here = "password" in g.factors and P.password_scope_ok(scope)
            standing = self.part_standing(g, scope)
            if standing == "void":
                self.revoke_instance(g, "void_proof")        # by identity: only this grant, and no other that replaced it
                raise Denied("stale_proof", "the proof behind this grant stopped counting: nothing was granted")
            served = standing == "serves"
            if not served:
                level = "step_up"             # a part's proof does not reach this scope
            if level == "step_up":
                always = scope in ALWAYS_FRESH_SCOPES
                if not served:
                    # confirmed at this machine for this one check, every time: nothing cached or confirmed before
                    # counts, no part is asked, and it makes nothing fresh
                    if not request:
                        return self._verdict(False, "step_up", "%s needs a confirmation at this machine" % scope,
                                             g, level, scope, target)
                    used = self.confirm_here(session, requester, scope, prompt_text(
                        "%s asks for a fresh confirmation for %s." % (requester, scope), reason), conn, rid, tty)
                    confirmed = True        # authorize_use revalidates the very grant, after the prompt, below
                elif not request:
                    if always or not self.step_up_fresh(g, eff.policy, time.monotonic()):
                        return self._verdict(False, "step_up", "%s needs a fresh "
                                             "confirmation" % scope, g, level, scope, target)
                elif not pw_here:
                    g = self.step_up(session, g, requester, scope, reason, conn, rid, tty,
                                     always=always and not confirmed_here)
            if self.part_backed(g):
                # the last step of a use of a grant a part alone proved: one hold, every condition together
                g = self.authorize_use(g, scope, self.policy_stamp(eff), confirmed)
                if confirmed:
                    self.audit("step_up", grant=g.gid, factors=",".join(used), scope=scope)
            else:
                g.last_use = time.monotonic()
            return self._verdict(True, "granted", "granted", g, level, scope, target,
                                 must_audit=_must_audit(scope))
        except Denied as e:
            return self._verdict(False, e.code, e.message, None, "?", scope, target,
                                 hints=e.hints)

    def _verdict(self, ok, code, message, g, level, scope, target, hints=None,
                 must_audit=False):
        if code != "disabled":
            wrote = self.audit("check", scope=scope, verdict="allow" if ok else "deny",
                               reason=code, grant=g.gid if g else None,
                               subject=target.get("pid"),
                               exe=os.path.basename(gt_ipc.process_path(target.get("pid") or 0)))
            if ok and must_audit and not wrote:
                # Never act without the record (review, low): a write / consent / secret
                # allow that cannot be audited is refused.
                return {"allowed": False, "code": "audit_failed",
                        "message": "the audit log could not be written, so %s is refused"
                        % scope, "grant": None, "level": level,
                        "hints": ["check %s" % self.path("audit.jsonl")]}
        return {"allowed": bool(ok), "code": code, "message": message,
                "grant": g.gid if g else None, "level": level, "hints": hints or []}

    # ------------------------------------------------------------------ status / level
    def assurance(self):
        """The level this machine actually runs at -- what doctor and status print."""
        eff = self.reload()
        if not eff.enabled:
            return {"level": "off", "why": "unlock is off (the default)"}
        if eff.failed_closed:
            return {"level": "locked", "why": "; ".join(eff.problems)}
        f = eff.policy.get("factors") or {}
        plat_required = set(f.get("require_one_of") or []) & set(P.PLATFORM_FACTORS)
        plat_usable = [x for x in self.usable_factors() if x in P.PLATFORM_FACTORS]
        if plat_required and self.may_stand_in(eff):
            return {"level": "L1", "why": "the platform factor is required in every unlock, but under the standard "
                    "profile one correct authenticator code also unlocks when it is cancelled or unavailable: this "
                    "stops agents and accidents, not malware running as you"}
        if plat_required and plat_usable:
            # Touch ID takes the enrolled finger only (a Mac password is not accepted by that key); Windows Hello
            # also takes its PIN. Say which, so the line never offers what the key refuses.
            how = "your finger or PIN" if plat_usable[0] == "hello" else "your finger"
            return {"level": "L2", "why": "every unlock needs %s (a hardware key that a "
                    "process cannot use without %s); sealed: refs are "
                    "encrypted under it" % (plat_usable[0], how)}
        return {"level": "L1", "why": "no platform factor is required in every unlock: this "
                "stops agents and accidents, not malware running as you"}

    def status(self):
        eff = self.reload()
        enr = self.enrolment().get("factors") or {}
        avail = {}
        for name, fac in self.factors.items():
            ok, why = fac.available()
            avail[name] = {"enrolled": name in enr, "available": ok, "why": why}
        avail["recovery"] = {"enrolled": F.RecoveryFactor().remaining(self.home) > 0,
                             "available": True,
                             "why": "%d unused code(s)" % F.RecoveryFactor().remaining(self.home)}
        with self.lock:
            sess = [{"root": s.root["pid"], "kind": s.kind, "shim": bool(s.shim),
                     "vault_shim": bool(s.vault_shim),
                     "grant": (self.grants[s.gkey("main")].gid
                               if s.gkey("main") in self.grants else None),
                     "vault_grant": (self.grants[s.gkey("vault")].gid
                                     if s.gkey("vault") in self.grants else None)}
                    for s in self.sessions.values()]
        import gt_unlock_seal as S
        failed = list(self.part_failures.values())         # no key at all when nothing failed
        return {**({"parts_failed": failed} if failed else {}),
                "version": VERSION, "enabled": eff.enabled, "problems": eff.problems,
                "assurance": self.assurance(), "factors": avail,
                "required": (eff.policy.get("factors") or {}).get("required"),
                "require_one_of": (eff.policy.get("factors") or {}).get("require_one_of"),
                "door": eff.policy.get("door"), "sessions": sess,
                "grants": len(self.grants), "sealed": S.names(self.home),
                "admin_floor": any(os.path.lexists(p) for p in
                                   (self.admin_paths or P.admin_paths())),
                "needs_reenrol": bool(self.state().get("needs_reenrol")),
                "factors_chosen": (eff.policy.get("factors") or {}).get("chosen"),
                "last_revoked": self.last_revoked,
                "relax": {"standing": bool((eff.policy.get("relax") or {}).get("standing")),
                          "allow": (eff.policy.get("relax") or {}).get("allow", True) is True,
                          "sessions_relaxed": sum(1 for g in self.grants.values()
                                                  if getattr(g, "relaxed", False))},
                "pid": os.getpid(), "since": self.started}

    def code_status(self):
        """M12: is this process running the code now on disk? -> dict (never raises)."""
        now = code_fingerprint()
        return {"pid": os.getpid(), "since": self.started, "version": VERSION,
                "code": self.code, "code_now": now, "stale": now != self.code}


BROKER_SCOPES = ("gt:secrets",)
# This host's platform factor: the only one an authenticator code may stand in for (Authority.may_stand_in).
HOST_PLATFORM = "hello" if IS_WINDOWS else "touchid"
# M3: the highest policy-approval serial this authority has accepted.
FLOOR_FILE = "approval-floor.json"


def approval_bind(policy_hash, serial=None, ts=None):
    """What a policy approval signs, after "policy:": the policy's sha256, then -- since
    review M3 -- the approval's monotonic serial and its Unix time. A serial-less approval
    (before M3) binds the hash alone."""
    if serial is None:
        return policy_hash
    return "%s:serial=%d:ts=%d" % (policy_hash, int(serial), int(ts or 0))


_CW_VERDICTS = ("SIGNED", "UNSIGNED", "ROLLBACK")


def code_write_requester(requester, path, context):
    """-> "<requester> (<path>) to INSTALL gt <version> (<label>, serial <n>): <VERDICT> <fp>" for a gt:code:write
    prompt. Every field is checked against its exact shape; a field that fails is shown as "?", so a caller cannot
    write the prompt through it."""
    who = "%s (%s)" % (requester or "?", path or "?")
    c = context if isinstance(context, dict) else {}
    if not c:
        return who
    ver = str(c.get("version") or "")
    ver = ver if re.fullmatch(r"\d+\.\d+\.\d+", ver) else "?"
    label = c.get("label") if c.get("label") in ("home", "work") else "?"
    serial = c.get("serial") if isinstance(c.get("serial"), int) and not isinstance(c.get("serial"), bool) else "?"
    verdict = str(c.get("verdict") or "").upper()
    verdict = verdict if verdict in _CW_VERDICTS else "?"
    fp = str(c.get("fp") or "")
    fp = fp if re.fullmatch(r"SHA256:[A-Za-z0-9+/]{43}", fp) else ""
    return "%s to INSTALL gt %s (%s, serial %s): %s%s" % (who, ver, label, serial, verdict, (" " + fp) if fp else "")


def prompt_text(head, claim=None):
    """Every prompt the authority raises is composed HERE: `head` names the requester (from
    the kernel) and the scope. A caller's own `reason` is shown only as a quoted, single-line,
    length-capped claim, labelled as unverified -- it can never write the prompt or pose as
    the authority's own words. Residual (documented): a same-user process can still race a
    prompt of its own, or drive the Touch ID helper with its own text."""
    head = head.strip()
    claim = " ".join(str(claim or "").split())
    claim = "".join(ch for ch in claim if ch.isprintable())[:160]
    if not claim:
        return head
    return '%s\nIt says (unverified): "%s"' % (head, claim.replace('"', "'"))


def _must_audit(scope):
    """Scopes whose ALLOW must be on record before anything acts on it."""
    return scope.endswith((":write", ":consent")) or scope in BROKER_SCOPES \
        or scope.startswith(("secret:", "gt:"))


def _has_tty(ident):
    info = gt_ipc.process_info((ident or {}).get("pid"))
    if not info or info.get("start") != (ident or {}).get("start"):
        return False
    # None = the platform cannot say (Windows): treated as a terminal, documented.
    return info.get("tty") is not False


def _read_user_at(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except FileNotFoundError:
        return None, None
    except (OSError, ValueError) as e:
        return None, "user policy unreadable: %s" % e
    if not isinstance(raw, dict):
        return None, "user policy is not a JSON object"
    return raw, None


# ============================================================================ screen lock

def screen_locked_now():
    """True when the console session is locked. Unknown counts as NOT locked (the TTL and idle
    limits still apply) -- a probe that cannot run must not lock the user out constantly."""
    if IS_WINDOWS:
        return _win_screen_locked()
    if sys.platform == "darwin":
        return _mac_screen_locked()
    return False


_cg = None


def desktop_seen_now():
    """Positive evidence that a person's desktop exists and its lock state is readable. Windows:
    the input desktop was seen once (never over SSH or from a service). macOS: the console session
    dictionary was readable. Anywhere else (Linux has no reliable signal) there is none, so presence
    is "not present" there. An unknown lock state is never read as "unlocked"."""
    if IS_WINDOWS:
        return _win_had_desktop[0]
    if sys.platform == "darwin":
        return _mac_session_seen[0]
    return False


_mac_session_seen = [False]


def _mac_screen_locked():
    global _cg
    import ctypes
    import ctypes.util
    if _cg is None:
        cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
        cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        cg.CGSessionCopyCurrentDictionary.restype = ctypes.c_void_p
        cf.CFDictionaryGetValue.restype = ctypes.c_void_p
        cf.CFDictionaryGetValue.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        cf.CFStringCreateWithCString.restype = ctypes.c_void_p
        cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
        cf.CFBooleanGetValue.restype = ctypes.c_bool
        cf.CFBooleanGetValue.argtypes = [ctypes.c_void_p]
        cf.CFRelease.argtypes = [ctypes.c_void_p]
        key = cf.CFStringCreateWithCString(None, b"CGSSessionScreenIsLocked", 0x08000100)
        _cg = (cg, cf, key)
    cg, cf, key = _cg
    d = cg.CGSessionCopyCurrentDictionary()
    if not d:
        _mac_session_seen[0] = False
        return False
    _mac_session_seen[0] = True
    try:
        v = cf.CFDictionaryGetValue(d, key)
        return bool(v) and cf.CFBooleanGetValue(v)
    finally:
        cf.CFRelease(d)


class _WinDesktop:
    """The input-desktop calls behind the Windows lock probe. A seam: tests and gt_win_smoke.py stand
    in for it, so the four states of _win_screen_locked run off Windows."""

    def open_input_desktop(self):
        import ctypes
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        u32.OpenInputDesktop.restype = ctypes.c_void_p
        return u32.OpenInputDesktop(0, False, 0x0100)       # DESKTOP_SWITCHDESKTOP

    def close_desktop(self, h):
        import ctypes
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        u32.CloseDesktop.argtypes = [ctypes.c_void_p]
        u32.CloseDesktop(h)


_win_api = [None]


def _win_screen_locked(api=None):
    api = api or _win_api[0] or _WinDesktop()
    h = api.open_input_desktop()
    if not h:
        # No access to the input desktop: the session is locked (or this is not the
        # console). Over SSH there is never an input desktop, so only report "locked" when a
        # desktop existed earlier in this process's life. A UAC prompt or a screen saver also
        # lands here and revokes the grants: kept on purpose (fail closed, a nuisance not a hole).
        return _win_had_desktop[0]
    _win_had_desktop[0] = True
    api.close_desktop(h)
    return False


_win_had_desktop = [False]


# ============================================================================ the server

class Server:
    """Method dispatch for one Authority over gt_ipc."""

    def __init__(self, auth):
        self.auth = auth
        import gt_unlockd_methods as M
        self.methods = M.methods(auth)
        self.part_of = {}                 # wire method -> the part it belongs to
        for name, methods in auth.part_methods.items():
            taken = sorted(set(methods) & set(self.methods))
            if taken:                     # a part may add methods, never replace one: it is done without
                auth.part_problem("part_failed", name,
                                  ValueError("takes a method name already in use: %s" % ", ".join(taken)))
                auth.parts.pop(name, None)
                continue
            self.methods.update(methods)
            self.part_of.update(dict.fromkeys(methods, name))

    def handle(self, conn):
        while True:
            try:
                req = conn.recv_obj()
            except (ValueError, gt_ipc.IpcError):
                conn.send_obj({"id": None, "error": {"code": "bad_request",
                                                     "message": "not a JSON object", "hints": []}})
                return
            if req is None:
                return
            rid = req.get("id")
            fn = self.methods.get(req.get("method"))
            if fn is not None and req.get("method") in self.part_of \
                    and self.part_of[req.get("method")] not in self.auth.parts:
                fn = None                 # the part was put out of use: its methods are gone with it
            params = req.get("params") if isinstance(req.get("params"), dict) else {}
            if fn is None:
                conn.send_obj({"id": rid, "error": {"code": "unknown_method",
                                                    "message": "no such method", "hints": []}})
                continue
            if params.get("tty") and not self.auth.terminal_claim(conn.peer):
                params = dict(params, tty=False)          # a code then goes to gt's own dialog, not to the caller
            try:
                res = fn(conn.peer, params, conn=conn, rid=rid)
                conn.send_obj({"id": rid, "result": res})
            except Denied as e:
                conn.send_obj({"id": rid, "error": {"code": e.code, "message": e.message,
                                                    "hints": e.hints}})
            except Exception as e:                    # noqa: BLE001 - never crash the daemon
                conn.send_obj({"id": rid, "error": {"code": "internal",
                                                    "message": type(e).__name__, "hints": []}})


def run(home, stop_event=None, on_ready=None, **kw):
    auth = Authority(home, **kw)
    srv = Server(auth)
    stop = stop_event or threading.Event()
    auth.stop = stop

    def ticker():
        while not stop.wait(TICK_S):
            try:
                auth.tick()
            except Exception:                         # noqa: BLE001
                pass
    threading.Thread(target=ticker, daemon=True).start()
    addr = gt_ipc.default_address(home, "unlockd")
    gt_ipc.serve(addr, srv.handle, stop_event=stop, on_ready=on_ready)
    return auth


def main(argv=None):
    ap = argparse.ArgumentParser(prog="gt_unlockd", description="gt unlock authority daemon")
    ap.add_argument("--home", help="unlock home (default ~/.claude/golden-thread/unlock)")
    ns = ap.parse_args(argv)
    home = os.path.abspath(ns.home or P.unlock_home())
    stop = threading.Event()

    def on_signal(signum, frame):
        stop.set()
    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    try:
        F.write_private(os.path.join(home, "unlockd.pid"), ("%d\n" % os.getpid()).encode())
        run(home, stop_event=stop)
    except gt_ipc.IpcError as e:
        sys.stderr.write(json.dumps({"ok": False, "error": e.to_dict()}) + "\n")
        return 1
    finally:
        try:
            os.unlink(os.path.join(home, "unlockd.pid"))
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    # Run as the IMPORTED module, not __main__: gt_unlockd_methods imports gt_unlockd, and two
    # copies of the module would mean two Denied classes -- every refusal would then escape
    # the server's `except Denied` as an "internal" error.
    import gt_unlockd
    sys.exit(gt_unlockd.main())
