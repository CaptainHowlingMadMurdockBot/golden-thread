"""Run one command on a build worker VM and return its result."""

import os
import re
import shlex
import subprocess


def _decode(value):
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode(errors="replace")
    if isinstance(value, str):
        return value
    try:
        return str(value)
    except Exception:
        return ""


def _result(reason=""):
    return {
        "rc": None,
        "out": "",
        "err": "",
        "timed_out": False,
        "reason": reason,
    }


def _exception_text(exc):
    try:
        return str(exc)[:300]
    except Exception:
        return ""


def run_on_worker(worker, tree, command, job, timeout=600, run=subprocess.run):
    """Copy a tree to a worker, run a command there, and clean up."""
    if not isinstance(worker, str) or re.fullmatch(
        r"[a-z][a-z0-9-]{0,30}", worker
    ) is None:
        return _result("worker")

    if (
        not isinstance(job, str)
        or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", job) is None
        or ".." in job
    ):
        return _result("job")

    if not isinstance(tree, str):
        return _result("tree")
    try:
        if not os.path.isdir(tree):
            return _result("tree")
        abs_tree = os.path.abspath(tree)
    except Exception:
        return _result("tree")

    if (
        not isinstance(command, list)
        or not command
        or any(
            not isinstance(element, str)
            or not element
            or "\0" in element
            for element in command
        )
    ):
        return _result("command")

    if (
        not isinstance(timeout, int)
        or isinstance(timeout, bool)
        or not 1 <= timeout <= 3600
    ):
        return _result("timeout")

    result = _result()
    remote_folder = ".gt-jobs/" + job

    try:
        try:
            copied = run(
                [
                    "rsync",
                    "-a",
                    "--delete",
                    "--exclude",
                    ".git",
                    "--exclude",
                    "__pycache__",
                    "-e",
                    "ssh -o BatchMode=yes -o ConnectTimeout=15",
                    abs_tree + "/",
                    worker + ":" + remote_folder + "/",
                ],
                capture_output=True,
                timeout=300,
            )
            if copied.returncode != 0:
                result["reason"] = (
                    "copy failed: " + _decode(copied.stderr)[:300]
                )
            else:
                try:
                    completed = run(
                        [
                            "ssh",
                            "-o",
                            "BatchMode=yes",
                            "-o",
                            "ConnectTimeout=15",
                            worker,
                            "cd "
                            + remote_folder
                            + " && "
                            + shlex.join(command),
                        ],
                        capture_output=True,
                        timeout=timeout,
                    )
                    result["rc"] = completed.returncode
                    result["out"] = _decode(completed.stdout)[-200000:]
                    result["err"] = _decode(completed.stderr)[-200000:]
                except subprocess.TimeoutExpired as exc:
                    result["timed_out"] = True
                    result["reason"] = "timeout"
                    result["out"] = _decode(
                        getattr(exc, "stdout", None)
                    )[-200000:]
                    result["err"] = _decode(
                        getattr(exc, "stderr", None)
                    )[-200000:]
                except OSError:
                    result["reason"] = "ssh unavailable"
                except Exception as exc:
                    result["reason"] = _exception_text(exc)
        except OSError:
            result["reason"] = "rsync unavailable"
        except Exception as exc:
            result["reason"] = _exception_text(exc)
    finally:
        try:
            run(
                [
                    "ssh",
                    "-o",
                    "BatchMode=yes",
                    "-o",
                    "ConnectTimeout=15",
                    worker,
                    "rm -rf -- " + remote_folder,
                ],
                capture_output=True,
                timeout=60,
            )
        except Exception:
            pass

    result["out"] = result["out"][-200000:]
    result["err"] = result["err"][-200000:]
    return result
