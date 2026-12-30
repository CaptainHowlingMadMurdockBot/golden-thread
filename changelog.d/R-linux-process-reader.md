### Linux: process reader and test fixtures

- `gt_confined` reads processes through `/proc` on Linux (it called macOS `sysctl` there). The macOS path is unchanged.
- Sandbox routes added for `gt_drone.py`, `gt_test_run.py` and `gt_file_read.py`.
