- **Fix (gt-farm): hosted engines can be tested again.** The bug check and the security-review calibration still sent
  directly to a hosted engine, which has been refused since only the broker may send: every new hosted engine recorded
  `HTTP 0` and could never qualify for review work, and no security-review test could be rerun.
  - Both now go through the broker. A hosted calibration of any kind of these reaches any row of the signed manifest,
    not only the default one.
  - Only gt's shipped, invented test packets, byte for byte, may name an engine; a packet with a class still never does.
  - A send that is refused or held is no longer recorded as a failed test, and old `HTTP 0` records are ignored.
  - Inside a send, the bug-check gate never runs a test on a hosted engine: it names `gt_farm_bugcheck.py` instead.
  - Test packets get a 16,000-token answer limit and at least 600 s; real work keeps 4,096 and the owner's timeout.
  - Not covered: `--kind agent-code` and the orchestration grading of a hosted engine.
  - A test packet approved by the owner keeps the 600 s minimum.
  - A packet or job sent with no timeout now waits as long as the broker does (it gave up at about 135 s; the gt-vault
    tool at 300 s).
