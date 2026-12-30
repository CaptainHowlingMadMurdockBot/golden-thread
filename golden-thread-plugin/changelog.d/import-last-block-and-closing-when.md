- **Fixed: a ```` ```json ```` block in a workflow's description no longer breaks `import`.** The workflow is read from
  the note's last such block, which is where `export` writes it.
- **Fixed: a guide's closing note follows `when`.** After a terminal step, the console showed every later info text,
  including those whose step, page or field condition did not hold.
