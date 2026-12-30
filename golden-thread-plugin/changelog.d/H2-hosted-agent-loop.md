- **Added: the loop of a hosted agent run (hosted agent runs, phase H2; gt-farm 0.21.5).** New
  `gt_farm_agent_hosted.py` (`run_snapshot`). It copies the snapshot H1 opened and hashes the files again on that
  copy; any difference refuses before anything is sent. The first turn is the descriptor's and there is no restore
  map. Before every send the whole conversation is checked against the never-send list (a hit stops the run) and
  scrubbed. Commands and the acceptance tests run walled: a read-only copy, no home folder, no network. Nothing
  calls it yet: no broker ops, approval, spend cap or real send (H3 to H5).
- **Changed:** the agent's tool loop is now `gt_farm_agent.drive`, shared with the local loop, whose behaviour is
  unchanged. `gt_farm_accept.evaluate` takes an optional command runner. The broker opens a packet with
  `O_NONBLOCK`, so a named pipe cannot block it.
- Tests: test_farm_agent_hosted.py 19 (new).
