"""gt_mail_remote: session mail between machines through a git remote a person sets.

By default session mail stays on this machine. With a remote set, sealed mail files go
through one branch of that repository (and of an optional second one, "away").
A message is data: nothing here runs, approves or answers anything because of one.
"""
import argparse
import contextlib
import json
import os
import re
import stat
import sys
import time
from urllib.parse import urlsplit

_here = os.path.dirname(os.path.abspath(__file__))
if not sys.path or sys.path[0] != _here:
    if _here in sys.path:
        sys.path.remove(_here)
    sys.path.insert(0, _here)

import gt_session_mail  # noqa: E402
import gt_bridge  # noqa: E402
import gt_mail_git  # noqa: E402

MAX_CONFIG = 64 * 1024
_NEED_CRYPTO = "the Python package cryptography is needed for session mail between machines"
_REFUSED = "the bridge refused, run: gt_mail_remote.py sync"
_SYNC_FILES = "could not sync: a file in the state folder failed"
MAX_LINE = 200
_SENDER_BAD = re.compile(r"[^A-Za-z0-9._-]")
_SCP_RE = re.compile(r"^(?:[^@/\s]+@)?([^:/\s]+):(.*)$")


class MailRemoteError(Exception):
    pass


# ------------------------------------------------------------ folder and config

def folder():
    return os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "session-mail-remote")


def _config_path():
    return os.path.join(folder(), "config.json")


def _good(url):
    try:
        return isinstance(url, str) and bool(gt_bridge.good_url(url))
    except (SystemExit, Exception):
        return False


def load_config():
    path = _config_path()
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError:
        raise MailRemoteError("config.json cannot be read") from None
    if not stat.S_ISREG(st.st_mode):
        raise MailRemoteError("config.json is not a regular file")
    if st.st_size > MAX_CONFIG:
        raise MailRemoteError("config.json is too large")
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "rb") as f:
            raw = f.read(MAX_CONFIG + 1)
    except OSError:
        raise MailRemoteError("config.json cannot be read") from None
    if len(raw) > MAX_CONFIG:
        raise MailRemoteError("config.json is too large")
    try:
        cfg = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise MailRemoteError("config.json is not JSON") from None
    if not isinstance(cfg, dict) or set(cfg) != {"v", "url", "away"}:
        raise MailRemoteError("config.json has other keys")
    if cfg["v"] != 1 or isinstance(cfg["v"], bool) or not isinstance(cfg["v"], int):
        raise MailRemoteError("config.json has another version")
    if not _good(cfg["url"]):
        raise MailRemoteError("config.json holds a bad address")
    if cfg["away"] is not None and not _good(cfg["away"]):
        raise MailRemoteError("config.json holds a bad away address")
    return {"v": 1, "url": cfg["url"], "away": cfg["away"]}


def _write_config(url, away):
    base = folder()
    os.makedirs(base, mode=0o700, exist_ok=True)
    try:
        os.chmod(base, 0o700)
    except OSError:
        pass
    data = json.dumps({"v": 1, "url": url, "away": away}, indent=2).encode("utf-8") + b"\n"
    path = _config_path()
    tmp = "%s.tmp-%s" % (path, os.urandom(4).hex())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    try:
        try:
            os.write(fd, data)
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


# ------------------------------------------------------------ the last result

def _result_path():
    return os.path.join(folder(), "last-result.json")


def _line(text, cfg):
    """One short line for last-result.json; an address of the config is never in it."""
    text = str(text)
    for url in (cfg["url"], cfg["away"]):
        if url:
            text = text.replace(url, "(address)")
    return " ".join(text.split())[:MAX_LINE]


def _write_result(ok, why):
    data = json.dumps({"v": 1, "at": int(time.time()), "ok": bool(ok),
                       "why": list(why)}, indent=2).encode("utf-8") + b"\n"
    path = _result_path()
    tmp = "%s.tmp-%s" % (path, os.urandom(4).hex())
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        try:
            os.write(fd, data)
        finally:
            os.close(fd)
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def _load_result():
    """Returns (ok, time text, why lines), or None for a missing or unusable file."""
    path = _result_path()
    try:
        st = os.lstat(path)
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_CONFIG:
            return None
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "rb") as f:
            raw = f.read(MAX_CONFIG + 1)
    except OSError:
        return None
    if len(raw) > MAX_CONFIG:
        return None
    try:
        res = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        return None
    if not isinstance(res, dict):
        return None
    v, at, ok, why = res.get("v"), res.get("at"), res.get("ok"), res.get("why")
    if isinstance(v, bool) or not isinstance(v, int) or v != 1:
        return None
    if isinstance(at, bool) or not isinstance(at, (int, float)):
        return None
    if not isinstance(ok, bool):
        return None
    if not isinstance(why, list) or any(not isinstance(w, str) for w in why):
        return None
    try:
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(at))
    except (OverflowError, OSError, ValueError):
        return None
    return ok, when, ["".join(c for c in w if c.isprintable())[:MAX_LINE] for w in why]


@contextlib.contextmanager
def _noting(cfg):
    """Writes the problem that stops the command into last-result.json, then lets it go on up."""
    try:
        yield
    except MailRemoteError as exc:
        _write_result(False, [_line(exc, cfg)])
        raise
    except SystemExit:
        _write_result(False, [_REFUSED])
        raise
    except Exception as exc:
        _write_result(False, ["the sync stopped: %s" % type(exc).__name__])
        raise


# ------------------------------------------------------------ same repository

def _clean_path(path):
    path = path.strip("/")
    if path.endswith(".git"):
        path = path[:-4]
    return path.strip("/")


def repo_id(url):
    if not isinstance(url, str):
        return None
    url = url.strip()
    low = url.lower()
    if low.startswith("file://") or url.startswith("/"):
        path = url[7:] if low.startswith("file://") else url
        try:
            path = os.path.realpath(path)
        except (OSError, ValueError):
            pass
        path = path.lower().rstrip("/")
        if path.endswith(".git"):
            path = path[:-4].rstrip("/")
        return "file:" + path
    if "://" in low:
        try:
            parts = urlsplit(low)
            host = parts.hostname or ""
        except ValueError:
            return low
        return "%s/%s" % (host, _clean_path(parts.path))
    m = _SCP_RE.match(low)
    if m:
        return "%s/%s" % (m.group(1), _clean_path(m.group(2)))
    return _clean_path(low)


def _host(api):
    if not isinstance(api, str) or not api:
        return None
    try:
        host = urlsplit(api if "://" in api else "https://" + api).hostname
    except ValueError:
        return None
    return host.lower() if host else None


def _bridge_ids():
    try:
        url = gt_bridge.remote_url()
    except (SystemExit, Exception):
        return set()
    rid = repo_id(url) if isinstance(url, str) and url else None
    return {rid} if rid else set()


def _phone_ids():
    path = os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "phone-relay", "config.json")
    try:
        with open(path, "rb") as f:
            cfg = json.loads(f.read(MAX_CONFIG + 1).decode("utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return set()
    if not isinstance(cfg, dict):
        return set()
    ids = set()
    repo = cfg.get("repo")
    if isinstance(repo, str) and repo.strip("/"):
        host = _host(cfg.get("api"))
        if host is None or host == "api.github.com":
            host = "github.com"
        ids.add("%s/%s" % (host, _clean_path(repo.lower())))
    home = cfg.get("home_server")
    if isinstance(home, dict):
        host = _host(home.get("api"))
        hrepo = home.get("repo")
        if host and isinstance(hrepo, str) and hrepo.strip("/"):
            ids.add("%s/%s" % (host, _clean_path(hrepo.lower())))
    return ids


# ------------------------------------------------------------ sender names

def _reserved(name):
    return "".join(c for c in name.lower() if c.isalnum()) in gt_session_mail.RESERVED_SENDERS


def _check_sender(name):
    try:
        gt_session_mail._check_name(name, "sender")
    except ValueError:
        raise MailRemoteError("bad sender name") from None
    if _reserved(name):
        raise MailRemoteError("this sender name is reserved")


class LocalBox:
    """Puts one opened message into the local mailbox of the session it names."""

    def deliver(self, machine, session, sender, text):
        try:
            target = gt_session_mail.resolve(session)
        except ValueError:
            raise LookupError("no such session on this machine") from None
        if target is None:
            raise LookupError("no such session on this machine")
        sender = _SENDER_BAD.sub("-", sender)[:64] if isinstance(sender, str) else ""
        if sender in ("", ".", "..") or _reserved(sender):
            sender = "unnamed"
        gt_session_mail.send(target, sender, text, machine=machine)


# ------------------------------------------------------------ commands

def _cmd_show(args):
    cfg = load_config()
    if cfg is None:
        print("session mail: this machine only; session mail stays on this machine, nothing leaves it")
        return 0
    print("session mail remote: %s" % cfg["url"])
    print("away: %s" % (cfg["away"] or "none"))
    last = _load_result()
    if last is None:
        print("last sync: never")
        return 0
    ok, when, why = last
    print("last sync: %s, %s" % ("ok" if ok else "failed", when))
    for line in why:
        print("  " + line)
    return 0


def _cmd_set(args):
    gt_bridge.require_human_terminal()
    urls = [args.url] + ([args.away] if args.away is not None else [])
    bridge, phone = _bridge_ids(), _phone_ids()
    for url in urls:
        if not _good(url):
            raise MailRemoteError(str(gt_bridge.BAD_URL))
        rid = repo_id(url)
        if rid in bridge:
            raise MailRemoteError("the bridge uses this repository; session mail needs its own")
        if rid in phone:
            raise MailRemoteError("the phone relay uses this repository; session mail needs its own")
        gt_bridge.require_remote(url, "session mail")
    if args.away is not None and repo_id(args.url) == repo_id(args.away):
        raise MailRemoteError("the two addresses are the same repository")
    try:
        _write_config(args.url, args.away)
    except OSError:
        raise MailRemoteError("could not write config.json") from None
    print("session mail remote set: %s" % args.url)
    print("away: %s" % (args.away or "none"))
    return 0


def _cmd_off(args):
    try:
        os.unlink(_config_path())
    except FileNotFoundError:
        pass
    except OSError:
        raise MailRemoteError("could not delete config.json") from None
    print("session mail stays on this machine; the outbox is kept")
    return 0


def _gate(sending):
    """Returns (config, exit code); a code that is not None ends the command."""
    cfg = load_config()
    if cfg is None:
        if sending:
            raise MailRemoteError("no remote is set; a person sets one with: gt_mail_remote.py set URL")
        return None, 0
    if gt_session_mail._mail_off():
        if sending:
            raise MailRemoteError("session mail is switched off")
        return None, 0
    with _noting(cfg):
        if gt_bridge.is_locked():
            raise MailRemoteError("the bridge is locked; nothing is sealed, sent or received")
    return cfg, None


_servers_built = []  # the (name, transport) pairs of the latest _build


def _troubles(cfg):
    """Returns (one line for each server with trouble, True when every server had trouble)."""
    why = []
    for name, transport in _servers_built:
        text = getattr(transport, "trouble", None)
        if text is not None:
            why.append(_line("%s: %s" % (name, text), cfg))
    return why, bool(_servers_built) and len(why) == len(_servers_built)


def _build(cfg):
    try:
        import gt_mail_sync
    except ImportError:
        raise MailRemoteError(_NEED_CRYPTO) from None
    base = folder()
    keys = gt_bridge.Keys()
    servers = [("first", gt_mail_git.GitTransport(cfg["url"], os.path.join(base, "git-first")))]
    if cfg["away"]:
        servers.append(("away", gt_mail_git.GitTransport(cfg["away"], os.path.join(base, "git-away"))))
    _servers_built[:] = servers
    state_dir = os.path.join(base, "state")
    return gt_mail_sync, gt_mail_sync.MailSync(keys.me, keys, servers, LocalBox(), state_dir), state_dir


def _cmd_send(args):
    cfg, code = _gate(True)
    if code is not None:
        return code
    _check_sender(args.sender)
    del _servers_built[:]
    with _noting(cfg):
        sync_mod, mail, state_dir = _build(cfg)
    text = sys.stdin.read()
    if text.endswith("\n"):
        text = text[:-1]
    try:
        item_id = mail.send(args.machine, args.session, args.sender, text)
    except sync_mod.MailError as exc:
        raise MailRemoteError(str(exc)) from None
    except OSError:
        raise MailRemoteError("could not write the outbox") from None
    try:
        result = mail.sync()
    except SystemExit:
        _write_result(False, [_REFUSED])
    except sync_mod.MailError as exc:
        _write_result(False, [_line(exc, cfg)])
    except OSError:
        _write_result(False, [_SYNC_FILES])
    except Exception as exc:
        _write_result(False, ["the sync stopped: %s" % type(exc).__name__])
    else:
        if not (isinstance(result, dict) and result.get("busy")):
            why, failed = _troubles(cfg)
            _write_result(not failed, why)
    if not os.path.lexists(os.path.join(state_dir, "outbox", args.machine, item_id + ".enc")):
        print("%s sent to %s" % (item_id, args.machine))
        return 0
    print("%s waiting: no server took it yet; it is sent at a later sync" % item_id)
    return 5


def _cmd_sync(args):
    cfg, code = _gate(False)
    if code is not None:
        return code
    del _servers_built[:]
    with _noting(cfg):
        sync_mod, mail, _state_dir = _build(cfg)
        try:
            result = mail.sync()
        except sync_mod.MailError as exc:
            raise MailRemoteError(str(exc)) from None
        except OSError:
            raise MailRemoteError(_SYNC_FILES) from None
    if result.get("busy"):
        print("busy: another sync is running")
        return 0
    why, failed = _troubles(cfg)
    _write_result(not failed, why)
    print("sent %d, waiting %d, shown %d, left %d, dropped %d" % tuple(
        result.get(k, 0) for k in ("sent", "waiting", "shown", "left", "dropped")))
    for line in why:
        print(line)
    return 5 if failed else 0


_COMMANDS = {"show": _cmd_show, "set": _cmd_set, "off": _cmd_off,
             "send": _cmd_send, "sync": _cmd_sync}


def _parser():
    parser = argparse.ArgumentParser(prog="gt_mail_remote")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("show")
    p = sub.add_parser("set")
    p.add_argument("url")
    p.add_argument("--away", default=None)
    sub.add_parser("off")
    p = sub.add_parser("send")
    p.add_argument("machine")
    p.add_argument("session")
    p.add_argument("--from", dest="sender", required=True)
    p = sub.add_parser("sync")
    p.add_argument("--quiet", action="store_true")
    return parser


def _run(args):
    try:
        return _COMMANDS[args.cmd](args)
    except MailRemoteError as exc:
        print("gt_mail_remote: %s" % exc, file=sys.stderr)
        return 2
    except SystemExit:
        return 2


def main(argv=None):
    try:
        args = _parser().parse_args(argv)
    except SystemExit as exc:
        if exc.code is None:
            return 0
        return exc.code if isinstance(exc.code, int) else 2
    if getattr(args, "quiet", False):
        with open(os.devnull, "w", newline="\n") as null:
            with contextlib.redirect_stdout(null), contextlib.redirect_stderr(null):
                return _run(args)
    return _run(args)


def _crypto_first(argv):
    if not argv or argv[0] not in ("send", "sync"):
        return
    try:
        import cryptography  # noqa: F401
        return
    except ImportError:
        pass
    try:
        import gt_phone_relay
    except ImportError:
        return
    if "--quiet" in argv:
        with open(os.devnull, "w", newline="\n") as null:
            with contextlib.redirect_stdout(null), contextlib.redirect_stderr(null):
                gt_phone_relay._reexec_with_crypto()
    else:
        gt_phone_relay._reexec_with_crypto()


if __name__ == "__main__":
    _crypto_first(sys.argv[1:])
    sys.exit(main())
