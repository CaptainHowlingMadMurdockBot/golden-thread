- **Fixed (dev): selftest.sh no longer pipes a command into `grep -q`** under pipefail. The provider check read a
  present line as absent 10 of 10 times (the next flushed line hit the closed pipe) and failed the package dry-run on
  3.12 and 3.14; the Core-rules hook check had the same shape. Both capture the output first, and
  test_no_sigpipe_grep_q.py now refuses any `| grep -q` in selftest.sh. Same shape, not changed here: install.sh:4731,
  dev/presence-release.sh:71, golden-thread-demo/0.21.6/scripts/gt_demo.sh:983.
