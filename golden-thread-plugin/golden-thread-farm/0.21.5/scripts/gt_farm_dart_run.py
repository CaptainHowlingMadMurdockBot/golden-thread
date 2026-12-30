"""Run a judge case in a confined environment."""

import os
import shutil
import stat
import tempfile
import uuid

try:
    import gt_farm_judge_cases
except ImportError:
    from . import gt_farm_judge_cases


def run_case(tree, case, confined, timeout=60):
    """Run a judge case against a workspace tree in a confined environment."""
    parent_dir = None
    answer = None
    try:
        parent_dir = tempfile.mkdtemp()
        copy_dir = os.path.join(parent_dir, "work")
        confined.copy_tree(tree, copy_dir)

        files = case.get("files")
        if files:
            for rel_path, content in files.items():
                parts = rel_path.split("/")
                curr = copy_dir
                for idx, part in enumerate(parts):
                    curr = os.path.join(curr, part)
                    is_last = (idx == len(parts) - 1)
                    if os.path.lexists(curr):
                        if os.path.islink(curr):
                            answer = {
                                "result": "blocked",
                                "failed": [],
                                "why": f"Path component '{part}' in '{rel_path}' is a symbolic link",
                            }
                            break
                        if not is_last:
                            if not os.path.isdir(curr):
                                answer = {
                                    "result": "blocked",
                                    "failed": [],
                                    "why": f"Parent component '{part}' in '{rel_path}' is not a directory",
                                }
                                break
                        else:
                            if os.path.isdir(curr):
                                answer = {
                                    "result": "blocked",
                                    "failed": [],
                                    "why": f"Target file '{rel_path}' is a directory",
                                }
                                break
                    else:
                        if not is_last:
                            os.mkdir(curr)
                if answer is not None:
                    break
                with open(curr, "w", encoding="utf-8", newline="") as f:
                    f.write(content)

        if answer is None:
            argv = case["argv"]
            stdin_data = case.get("stdin")
            reads = None
            if stdin_data:
                stdin_dir = os.path.join(parent_dir, "stdin")
                os.mkdir(stdin_dir)
                stdin_filename = f".stdin_{uuid.uuid4().hex}"
                stdin_path = os.path.join(stdin_dir, stdin_filename)
                with open(stdin_path, "w", encoding="utf-8", newline="") as f:
                    f.write(stdin_data)
                if argv[0].startswith("-") and "/" in argv[0]:
                    argv = ["./" + argv[0], *argv[1:]]
                run_argv = [
                    "/bin/sh",
                    "-c",
                    'f=$1; shift; exec "$@" < "$f"',
                    "sh",
                    stdin_path,
                    *argv,
                ]
                reads = (stdin_dir,)
            else:
                run_argv = argv

            run_kwargs = {
                "shell": False,
                "timeout": timeout,
                "writable_tree": True,
            }
            if reads is not None:
                run_kwargs["reads"] = reads
            res = confined.run(copy_dir, run_argv, **run_kwargs)

            if not isinstance(res, dict):
                answer = {
                    "result": "blocked",
                    "failed": [],
                    "why": "confined.run did not return a dict",
                }
            else:
                status = res.get("status")
                why = str(res.get("why") or "")

                if status == "ran":
                    rc = res.get("rc")
                    out = res.get("out", b"")
                    err = res.get("err", b"")
                    if type(rc) is not int:
                        rc = -1
                    if type(out) is not bytes:
                        out = bytes(out) if isinstance(out, (bytes, bytearray)) else str(out).encode("utf-8")
                    if type(err) is not bytes:
                        err = bytes(err) if isinstance(err, (bytes, bytearray)) else str(err).encode("utf-8")

                    observation = {
                        "ran": True,
                        "timed_out": bool(res.get("timed_out", False)),
                        "truncated": bool(res.get("truncated", False)),
                        "cleanup_confirmed": True,
                        "exit": rc,
                        "stdout": out,
                        "stderr": err,
                    }
                    judged = gt_farm_judge_cases.judge_command(case, observation)
                    answer = {
                        "result": judged["result"],
                        "failed": judged["failed"],
                        "why": why,
                    }
                elif status == "fail":
                    answer = {
                        "result": "fail",
                        "failed": [],
                        "why": why,
                    }
                else:
                    answer = {
                        "result": "blocked",
                        "failed": [],
                        "why": why,
                    }

    except Exception as e:
        answer = {
            "result": "blocked",
            "failed": [],
            "why": str(e),
        }
    finally:
        if parent_dir and os.path.lexists(parent_dir):
            try:
                if os.path.isdir(parent_dir) and not os.path.islink(parent_dir):
                    os.chmod(
                        parent_dir,
                        os.stat(parent_dir, follow_symlinks=False).st_mode
                        | stat.S_IRWXU,
                    )
                    for root, dirs, _ in os.walk(
                        parent_dir, topdown=True, followlinks=False
                    ):
                        real_dirs = []
                        for name in dirs:
                            path = os.path.join(root, name)
                            if os.path.islink(path):
                                continue
                            real_dirs.append(name)
                            try:
                                os.chmod(
                                    path,
                                    os.stat(
                                        path, follow_symlinks=False
                                    ).st_mode
                                    | stat.S_IRWXU,
                                )
                            except OSError:
                                pass
                        dirs[:] = real_dirs
            except OSError:
                pass
            shutil.rmtree(parent_dir, ignore_errors=True)
            if os.path.lexists(parent_dir):
                answer = {
                    "result": "blocked",
                    "failed": [],
                    "why": "temporary copy was left behind",
                }

    return answer
