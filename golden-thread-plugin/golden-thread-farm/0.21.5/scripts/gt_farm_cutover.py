"""Cutover helper run by the installer around its copy of the farm service.

Commands:
  hold    stop the farm service and the broker, then take the supervisor and
          broker locks and block on stdin until EOF, holding the farm quiet.
  finish  remove gt_farm_broker.py from other version folders, reinstall the
          farm service, and either turn farm sending back on (--was-off 0) or
          leave it off as it was (--was-off 1).

The lock period and any active lockdown are never touched by this tool.
"""

import argparse
import contextlib
import fcntl
import os
import stat
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import gt_farm_env

gt_farm_env.enter(__name__)

sys.dont_write_bytecode = True

import gt_farm_broker as B
import gt_farm_service as S

LOCK_WAIT_S = 600


def _take_lock(path, who, stop_broker):
    folder = os.path.dirname(path)
    if not os.path.isdir(folder):
        try:
            os.makedirs(folder, 0o700)
        except OSError:
            pass
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | getattr(os, "O_BINARY", 0), 0o600)
    except OSError:
        return None
    deadline = time.monotonic() + LOCK_WAIT_S
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except OSError:
            if time.monotonic() >= deadline:
                os.close(fd)
                return None
            time.sleep(0.1)


def _alert(service, message):
    try:
        S.notifier().notify(
            "farm_service", "critical", message, "farm-service",
            home=getattr(service, "home"),
        )
    except Exception:
        pass


def _do_hold(service, stdin, stop_broker):
    if not os.path.exists(service.plist):
        print("none")
        return 0
    was_off = service._present(B.OFF_FILE)
    with contextlib.redirect_stdout(sys.stderr):
        rc = service.off()
    if rc:
        print("failed: the farm service did not stop")
        return 1
    stop_broker()
    sup_lock = _take_lock(
        os.path.join(service.gt, "farm", "lotr-serve.lock"), "supervisor",
        stop_broker)
    brk_lock = None
    if sup_lock is not None:
        brk_lock = _take_lock(
            os.path.join(service.bdir, "lock"), "broker", stop_broker)
    if sup_lock is None or brk_lock is None:
        who = "the supervisor" if sup_lock is None else "the broker"
        message = "%s would not stop; farm sending stays off" % who
        print("failed: " + message)
        _alert(service, message)
        if sup_lock is not None:
            os.close(sup_lock)
        if brk_lock is not None:
            os.close(brk_lock)
        return 1
    print("held %d" % (1 if was_off else 0), flush=True)
    try:
        stdin.read()
    except Exception:
        return 1
    finally:
        os.close(sup_lock)
        os.close(brk_lock)
    return 0


def _do_finish(service, was_off):
    if not os.path.exists(service.plist):
        return 0
    sup = service._installed_supervisor()
    if sup is None:
        print("failed: could not find installed supervisor")
        return 1
    sup_scripts = os.path.dirname(sup)
    base = os.path.join(
        getattr(service, "home"), ".claude", "plugins", "cache",
        "golden-thread-plugin", "gt-farm")
    failed = False
    try:
        base_fd = os.open(
            base, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except FileNotFoundError:
        base_fd = None
    except OSError:
        print("failed: could not open the cache folder")
        return 1
    if base_fd is not None:
        try:
            for name in os.listdir(base_fd):
                try:
                    st = os.stat(name, dir_fd=base_fd, follow_symlinks=False)
                except OSError:
                    failed = True
                    print("failed: could not look at %s" % name)
                    continue
                if stat.S_ISLNK(st.st_mode):
                    failed = True
                    print("failed: symbolic link found")
                    continue
                if not stat.S_ISDIR(st.st_mode):
                    continue
                try:
                    entry_fd = os.open(
                        name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                        dir_fd=base_fd)
                except OSError:
                    failed = True
                    print("failed: could not open %s" % name)
                    continue
                try:
                    try:
                        if os.path.samestat(
                                os.stat(os.path.dirname(sup_scripts)), os.fstat(entry_fd)):
                            continue
                    except OSError:
                        failed = True
                        print("failed: could not compare %s" % name)
                        continue
                    try:
                        sst = os.stat(
                            "scripts", dir_fd=entry_fd, follow_symlinks=False)
                    except FileNotFoundError:
                        continue
                    except OSError:
                        failed = True
                        print("failed: could not look at scripts in %s" % name)
                        continue
                    if stat.S_ISLNK(sst.st_mode):
                        failed = True
                        print("failed: symbolic link found")
                        continue
                    if not stat.S_ISDIR(sst.st_mode):
                        continue
                    try:
                        scripts_fd = os.open(
                            "scripts", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                            dir_fd=entry_fd)
                    except OSError:
                        failed = True
                        print("failed: could not open scripts in %s" % name)
                        continue
                    try:
                        try:
                            os.unlink("gt_farm_broker.py", dir_fd=scripts_fd)
                        except FileNotFoundError:
                            pass
                        except OSError:
                            failed = True
                            print("failed: could not unlink gt_farm_broker.py")
                    finally:
                        os.close(scripts_fd)
                finally:
                    os.close(entry_fd)
        finally:
            os.close(base_fd)
    if failed:
        return 1
    if service.install():
        print("farm sending stays off")
        return 1
    if was_off:
        print("farm sending stays off, as it was")
        return 0
    return service.on()


def main(argv=None, service=None, stdin=None, stop_broker=None):
    parser = argparse.ArgumentParser(prog="gt_farm_cutover")
    sub = parser.add_subparsers(dest="cmd")
    sub.add_parser("hold")
    fin = sub.add_parser("finish")
    fin.add_argument("--was-off", type=int, choices=[0, 1], required=True)
    args = parser.parse_args(argv)

    if service is None:
        service = S.Service()
    if stdin is None:
        stdin = sys.stdin
    if stop_broker is None:
        def stop_broker():
            try:
                subprocess.run(
                    [sys.executable, "-I", "-B",
                     os.path.join(HERE, "gt_farm_broker.py"), "stop"],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    timeout=700)
            except Exception:
                pass

    if args.cmd == "hold":
        return _do_hold(service, stdin, stop_broker)
    if args.cmd == "finish":
        return _do_finish(service, bool(args.was_off))
    parser.print_usage(sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
