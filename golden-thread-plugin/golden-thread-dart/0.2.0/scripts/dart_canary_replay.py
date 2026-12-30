"""Replay one canary fixture in a temporary folder and return a verdict."""

import io
import os
import re
import shutil
import subprocess
import tarfile
import tempfile


class _ReplayFailure(Exception):
    """An expected replay failure with a user-facing reason."""


def _result(verdict, reason):
    return {"verdict": verdict, "reason": str(reason)[:300]}


def _unreplayable(reason):
    return _result("unreplayable", reason)


def _decode(value):
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", errors="replace")
    if value is None:
        return ""
    return str(value)


def _git_message(result):
    stderr = getattr(result, "stderr", None)
    if stderr:
        return _decode(stderr)
    return _decode(getattr(result, "stdout", None))


def _run_git(run, args, **kwargs):
    try:
        return run(args, capture_output=True, timeout=120, **kwargs)
    except subprocess.TimeoutExpired:
        raise _ReplayFailure("timeout")
    except OSError:
        raise _ReplayFailure("git unavailable")


def _extract_archive(data, work):
    root = os.path.realpath(work)
    try:
        archive = tarfile.open(fileobj=io.BytesIO(data))
    except Exception as exc:
        raise _ReplayFailure("base commit: bad archive: %s" % exc)

    with archive:
        for member in archive:
            if member.issym() or member.islnk():
                raise _ReplayFailure("archive contains a link member")

            target = os.path.realpath(os.path.join(root, member.name))
            if target != root and not target.startswith(root + os.sep):
                raise _ReplayFailure("archive member leaves work folder")

            if member.isdir():
                os.makedirs(target, exist_ok=True)
            elif member.isreg():
                os.makedirs(os.path.dirname(target), exist_ok=True)
                source = archive.extractfile(member)
                if source is None:
                    raise _ReplayFailure("base commit: unreadable archive member")
                content = source.read()
                with open(target, "wb") as destination:
                    written = destination.write(content)
                if written < len(content):
                    raise _ReplayFailure("short write")
                os.chmod(target, 0o755 if member.mode & 0o111 else 0o644)
            else:
                raise _ReplayFailure("archive contains unsupported member")


def _judge(judge, work):
    if judge is None:
        return "same", "patch applied"

    try:
        outcome = judge(work)
    except BaseException as exc:
        raise _ReplayFailure("judge failed: %s" % exc)

    if isinstance(outcome, str) and outcome in ("same", "different"):
        return outcome, "judged " + outcome

    if (
        isinstance(outcome, tuple)
        and len(outcome) == 2
        and outcome[0] in ("same", "different")
        and isinstance(outcome[0], str)
        and isinstance(outcome[1], str)
    ):
        return outcome

    raise _ReplayFailure("judge failed: bad result")


def replay_fixture(fixture, repo, tools_tree, tmp_root=None, run=subprocess.run,
                   judge=None):
    try:
        if not isinstance(fixture, dict):
            return _unreplayable("fixture must be a dict")
        if "row" not in fixture:
            return _unreplayable("fixture missing row")

        for field in ("base_commit", "patch_path"):
            if field not in fixture:
                return _unreplayable("fixture missing " + field)
            if not isinstance(fixture[field], str) or not fixture[field]:
                return _unreplayable(
                    "fixture %s must be a non-empty str" % field
                )

        if not isinstance(repo, str) or not repo:
            return _unreplayable("repo must be a non-empty str")
        if not isinstance(tools_tree, str) or not tools_tree:
            return _unreplayable("tools_tree must be a non-empty str")
        if tmp_root is not None and not isinstance(tmp_root, str):
            return _unreplayable("tmp_root must be a str or None")
        if judge is not None and not callable(judge):
            return _unreplayable("judge failed: judge is not callable")

        base_commit = fixture["base_commit"]
        if (
            base_commit.startswith("-")
            or not re.fullmatch(r"[0-9A-Za-z._/-]+", base_commit)
        ):
            return _unreplayable("base_commit is not a valid commit name")

        repo = os.path.abspath(repo)
        tools_tree = os.path.abspath(tools_tree)
        patch_path = os.path.abspath(fixture["patch_path"])
        if tmp_root is not None:
            tmp_root = os.path.abspath(tmp_root)

        if not os.path.isdir(tools_tree):
            return _unreplayable("tools_tree is not a directory")
        if tmp_root is not None and not os.path.isdir(tmp_root):
            return _unreplayable("tmp_root is not a directory")

        try:
            with open(patch_path, "rb") as patch_file:
                patch_data = patch_file.read()
        except OSError as exc:
            return _unreplayable("patch unreadable: %s" % exc)
        if not patch_data:
            return _unreplayable("patch is empty")
        if b"\x00" in patch_data:
            return _unreplayable("patch is binary")

        temporary = os.path.abspath(
            tempfile.mkdtemp(prefix="canary-", dir=tmp_root)
        )
    except Exception as exc:
        return _unreplayable(exc)

    try:
        work = os.path.join(temporary, "work")
        os.makedirs(work)

        archive = _run_git(
            run,
            ["git", "-C", repo, "archive", "--format=tar", base_commit],
        )
        if getattr(archive, "returncode", None) != 0:
            raise _ReplayFailure("base commit: " + _git_message(archive))

        archive_data = getattr(archive, "stdout", None)
        if not isinstance(archive_data, (bytes, bytearray)):
            raise _ReplayFailure("base commit: archive output is not bytes")
        _extract_archive(bytes(archive_data), work)

        environment = dict(os.environ)
        environment["GIT_CEILING_DIRECTORIES"] = temporary

        checked = _run_git(
            run,
            ["git", "apply", "--check", patch_path],
            cwd=work,
            env=environment,
        )
        if getattr(checked, "returncode", None) != 0:
            raise _ReplayFailure(_git_message(checked))

        applied = _run_git(
            run,
            ["git", "apply", patch_path],
            cwd=work,
            env=environment,
        )
        if getattr(applied, "returncode", None) != 0:
            raise _ReplayFailure(_git_message(applied))

        verdict, reason = _judge(judge, work)
        return _result(verdict, reason)
    except _ReplayFailure as exc:
        return _unreplayable(str(exc))
    except Exception as exc:
        return _unreplayable(exc)
    finally:
        shutil.rmtree(temporary, ignore_errors=True)
