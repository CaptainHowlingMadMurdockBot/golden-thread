- **Changed:** `gt_unlock.py daemon start` now checks the whole import closure before it runs the installed hooks copy of
  `gt_unlockd.py`, not only the modules the authority imports directly. Every module those pull in when imported (found
  at module level, down all levels; imports inside a function are not followed) must be in the hooks folder with the
  same bytes as the client's own copy. If one is missing, differs, or a file cannot be read, the client's own copy
  runs, as before. This only makes the choice stricter: the set of copies the client trusts (`server_scripts`) is
  unchanged. Fixes the ADR-31 limit "only DIRECT imports are checked".
- Tests: test_unlock_server_scripts.py 23 (was 19): three of the four new tests fail on the old code.
