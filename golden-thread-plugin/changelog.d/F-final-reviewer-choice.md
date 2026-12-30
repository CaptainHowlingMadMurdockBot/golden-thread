- **Farm: no vendor is required for the final review** (`gt_farm_final_reviewer.py`). The user's own choice wins and is
  never swapped; with none, the best measured security reviewer that did not write the code is picked. Run it with
  `gt_farm_final_reviewer.py --vault V [--builder X] [--pin NAME]`. The release gate does not read it yet.
