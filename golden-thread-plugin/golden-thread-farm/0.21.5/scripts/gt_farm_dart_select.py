"""Pure, deterministic selection of test types for changed paths."""

from fnmatch import fnmatchcase


def _is_plain(name):
    """Tell whether a name is a plain relative path that is safe to match."""
    return (
        isinstance(name, str)
        and "\\" not in name
        and "\0" not in name
        # Empty names and leading slashes both produce an empty component.
        and all(part not in ("", ".", "..") for part in name.split("/"))
    )


def select(types, component_map, changes, flags):
    """Return selected types, their current paths, and selection stop reasons.

    Rename source paths participate in matching, but only current paths are
    included in the returned file lists. Inputs are never modified.
    """
    if not changes:
        return {"types": [], "files": {}, "stop": ["no changes"]}

    files = {}
    stop = set()
    flag_types = set()

    if flags.get("fix", False):
        flag_types.add("bug-fix")
    if flags.get("refactor", False):
        flag_types.add("refactor")
    if len(flag_types) == 2:
        stop.add("conflict: fix and refactor")

    for change in changes:
        path = change.get("path")
        candidates = [path]
        if change.get("old_path") is not None:
            candidates.append(change["old_path"])

        change_types = set()
        for name in candidates:
            if not _is_plain(name):
                stop.add("bad path: " + repr(name))
                continue
            matched = False
            name_types = set()
            for rule in component_map:
                if fnmatchcase(name, rule["glob"]):
                    matched = True
                    name_types.update(rule["types"])
            if not matched:
                stop.add("unplaced: " + name)
            elif not name_types:
                name_types.add("functional")
            change_types.update(name_types)

        # Without a plain current path there is nothing to list types under.
        if not _is_plain(path):
            continue

        change_types.update(flag_types)
        for type_name in change_types:
            files.setdefault(type_name, set()).add(path)

    selected = sorted(files)
    for type_name in selected:
        if types.get(type_name) != "on":
            stop.add("type not on: " + type_name)

    return {
        "types": selected,
        "files": {type_name: sorted(files[type_name]) for type_name in selected},
        "stop": sorted(stop),
    }
