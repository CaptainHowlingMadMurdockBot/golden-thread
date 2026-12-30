### gt-workflow: the file reader no longer opens developer folders by default

- **Changed: `gt_file_read.py` reads only the vault, gt's own workflow folders and the folders you list** in
  `~/.claude/golden-thread/workflow/read-roots.json`. Two folders of the author's machine are no longer built in.
