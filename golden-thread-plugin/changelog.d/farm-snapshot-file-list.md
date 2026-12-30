- **Added: an agent snapshot can hold a listed set of files only** (`pack(repo_dir, name, only=[...])` in
  `gt_farm_agent_snapshot.py`). The files are still read from the real folder, so its data-level rules apply. A listed
  path that is absolute, leaves the folder, is a link, is missing or is skipped by the usual rules refuses the pack.
  Every cap and refusal is as before.
