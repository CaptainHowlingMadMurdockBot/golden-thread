### The release gate and gt_tick (dev/, design-27 D7 RG)

- **New `dev/release_gate.py`**: a release as a hash-chained stage log (freeze, platform passes, counts, agent and owner
  stages, the Mac install, a 24 h soak, the push gate), its inputs copied and hashed at `begin`. A platform result whose
  fingerprint is not the freeze's is refused; a failure not on the expected-failures list, or listed past its `clears_at`,
  fails its pass; a VM larger than its host's free memory minus 2 GB is never started; the Mac install waits while a review
  item is mid-round or merging; an owner stage parks only itself and closes only at the owner's terminal. [tests: test_release_gate]
- **gt_tick**, one launchd job every 5 minutes, runs a sealed copy of the script with an explicit PATH (Docker Desktop's
  folder included): the review loop's journal and tick, a docker check, then at most one release stage. It reads no vault
  path and never starts a drone. `ship-check` refuses any file in a module folder its MANIFEST.json does not list. [tests: test_release_gate]
- **Not tested:** launchd loading the plist for real, the real full passes on Linux and Windows. [no-test: a statement of what was not tested]
