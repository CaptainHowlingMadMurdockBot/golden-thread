- **Fixed: `mirror pull` checks the export file before it says "unchanged".** It compared only `--sha` with the stored
  mirror, so a different or unreadable `--file` passed. The file's workflow name and run_sha are now checked first.
- **Fixed: a ```` ```json ```` block in a workflow's description no longer breaks `mirror pull`.** The workflow is read
  from the note's last such block, which is where `export` writes it.
