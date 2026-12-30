- **Approval factor under `standard`:** where there is no Touch ID or Windows Hello, an enrolled authenticator code approves a
  hosted packet or opens a window (the prompt names the check). `strict` accepts a platform factor only.
- **Per-engine approval settings** (service-table cells, written only through the owner's table write path,
  `gt_farm_table_write.py set-approval --engine NAME --mode each|window|off`): a default window length and byte budget, and
  an "off" that applies only to packets at L1 or lower. Today the broker treats every packet as L2 or higher, so "off" has no
  effect until the 23.1 public-material proof.
