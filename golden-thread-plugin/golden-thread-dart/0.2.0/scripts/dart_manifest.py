import json
import os
import subprocess
from pathlib import Path


def regenerate(trial, base, changed, gt_components):
    trial_path = Path(trial).resolve()
    base_path = Path(base).resolve()
    gt_components_path = Path(gt_components).resolve()

    directories = []
    seen = set()
    changed_paths = []

    for changed_path in changed:
        relative = Path(changed_path)
        if relative.is_absolute():
            continue

        normalized = os.path.normpath(str(relative))
        if normalized == os.pardir or normalized.startswith(os.pardir + os.sep):
            continue

        target = trial_path / normalized
        changed_paths.append(target)
        current = target if target.is_dir() else target.parent

        while True:
            if current not in seen:
                seen.add(current)
                directories.append(current)
            if current == trial_path:
                break
            current = current.parent

    rewritten = []

    for directory in directories:
        manifest = directory / "MANIFEST.json"
        if not manifest.is_file():
            continue

        listed = set()
        relative_directory = directory.relative_to(trial_path)
        for manifest_path in (
            manifest,
            base_path / relative_directory / "MANIFEST.json",
        ):
            try:
                with manifest_path.open(encoding="utf-8") as stream:
                    contents = json.load(stream)
            except (OSError, ValueError):
                continue

            files = contents.get("files", [])
            if isinstance(files, list):
                for entry in files:
                    if isinstance(entry, str):
                        listed.add(os.path.normpath(entry))

        if not any(
            os.path.normpath(str(changed_path.relative_to(directory))) in listed
            for changed_path in changed_paths
            if changed_path.is_relative_to(directory)
        ):
            continue

        for action in ("manifest", "verify-source"):
            result = subprocess.run(
                [
                    "python3",
                    "-I",
                    str(gt_components_path),
                    action,
                    str(directory),
                ],
                cwd=str(directory),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                timeout=120,
            )
            if result.returncode != 0:
                return [], "manifest does not verify: " + (result.stdout or "")[:300]

        rewritten.append(str(manifest.relative_to(trial_path)))

    return rewritten, ""
