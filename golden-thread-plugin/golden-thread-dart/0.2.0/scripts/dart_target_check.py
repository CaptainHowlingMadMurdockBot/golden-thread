"""Check that a remedy targets a real, current step, file and entry point before it is applied."""

import os
import re


def check_targets(tree, targets):
    """Validate remedy targets without changing the supplied tree."""
    try:
        if not isinstance(tree, str) or not os.path.isdir(tree):
            return {
                "ok": False,
                "missing": [{"target": "tree", "reason": "tree is not a folder"}],
                "ambiguous": [],
            }
        if not isinstance(targets, dict):
            return {
                "ok": False,
                "missing": [
                    {"target": "targets", "reason": "targets is not a dict"}
                ],
                "ambiguous": [],
            }

        missing = []
        ambiguous = []
        root = os.path.realpath(tree)
        contents = {}
        search_files = set()
        file_was_named = False
        definition_start = re.compile(
            r"^[ \t]*(?:async[ \t]+def|def|class)[ \t]+"
        )

        def target_text(value):
            try:
                return str(value)
            except Exception:
                return "<unprintable>"

        def resolved_path(path):
            if os.path.isabs(path):
                return None, None, "outside the tree"
            if ".." in path.replace("\\", "/").split("/"):
                return None, None, "outside the tree"
            try:
                joined = os.path.join(tree, path)
                resolved = os.path.realpath(joined)
                if os.path.commonpath((root, resolved)) != root:
                    return None, None, "outside the tree"
            except Exception:
                return None, None, "outside the tree"
            return joined, resolved, None

        def read_file(path):
            if path in contents:
                return contents[path]
            try:
                with open(path, "r", encoding="utf-8") as handle:
                    contents[path] = handle.read()
            except (OSError, UnicodeError):
                contents[path] = None
            return contents[path]

        def check_file(path, target):
            joined, resolved, reason = resolved_path(path)
            if reason is not None:
                missing.append({"target": target, "reason": reason})
                return None
            try:
                exists = os.path.isfile(joined)
            except OSError:
                exists = False
            if not exists:
                missing.append({"target": target, "reason": "file not found"})
                return None
            if read_file(resolved) is None:
                missing.append({"target": target, "reason": "file not readable"})
                return None
            return resolved

        file_items = targets.get("files", [])
        if isinstance(file_items, list):
            for item in file_items:
                if not isinstance(item, str):
                    missing.append(
                        {"target": target_text(item), "reason": "not a string"}
                    )
                    continue
                file_was_named = True
                resolved = check_file(item, item)
                if resolved is not None:
                    search_files.add(resolved)

        entry_items = targets.get("entry_points", [])
        if isinstance(entry_items, list):
            for item in entry_items:
                if not isinstance(item, str):
                    missing.append(
                        {"target": target_text(item), "reason": "not a string"}
                    )
                    continue

                path, separator, name = item.partition(":")
                if not separator or not path or not name:
                    missing.append(
                        {"target": item, "reason": "not of the form path:name"}
                    )
                    continue

                file_was_named = True
                resolved = check_file(path, item)
                if resolved is None:
                    continue
                search_files.add(resolved)

                count = 0
                source = contents[resolved]
                for line in source.splitlines():
                    match = definition_start.match(line)
                    if match is None:
                        continue
                    remainder = line[match.end():]
                    if not remainder.startswith(name):
                        continue
                    if len(remainder) == len(name):
                        count += 1
                    else:
                        character = remainder[len(name)]
                        if not ("a" + character).isidentifier():
                            count += 1

                if count == 0:
                    missing.append(
                        {"target": item, "reason": "name not found in file"}
                    )
                elif count > 1:
                    ambiguous.append(
                        {
                            "target": item,
                            "reason": "name defined more than once",
                        }
                    )

        step = targets.get("step")
        if isinstance(step, str) and step:
            if not file_was_named:
                missing.append(
                    {"target": step, "reason": "no file to search for the step"}
                )
            elif not any(
                step in contents[path]
                for path in search_files
                if contents.get(path) is not None
            ):
                missing.append(
                    {
                        "target": step,
                        "reason": "step name not found in the listed files",
                    }
                )

        return {
            "ok": not missing and not ambiguous,
            "missing": missing,
            "ambiguous": ambiguous,
        }
    except Exception:
        return {
            "ok": False,
            "missing": [{"target": "tree", "reason": "tree is not a folder"}],
            "ambiguous": [],
        }
