### gt-farm: calibrating a picture engine

- `gt_farm_calibrate.py NAME --kind media` calibrates a picture engine with three shipped pictures. The estimate is
  printed first (`--dry-run` sends nothing; `--yes-spend` sends), a row with no per-picture price is refused, and the
  run needs a terminal: you judge each picture with y or n.
- Three confirmed pictures give `can-take` and DART then offers the engine `image-gen` work; any failure gives
  `not-suitable`. The verdict is judged by its own media probe version, not by the text probe set.
- Audio and video have no probes yet.
