- **BREAKING: gt-farm: where your machine can sign, trust lives in the signed farm manifest.** With gt unlock on and
  Touch ID or Windows Hello enrolled, every engine's trust, clearance and flagged-packet mark (local engines too) is
  read from the owner-signed manifest only. The service table's `trusted`, `cleared` and `secrets_trust` cells count
  for nothing there, `set-trust` and `set-cells` of `trusted` or `cleared` are refused, and every engine is untrusted
  until you sign its mark: run `gt_farm_send.py setup` at your own terminal. Each mark is shown before you sign.
  Change or take back a mark with `gt_farm_corpus.py settings`. Where nothing can sign, the table is used as before.
  The manifest format gained a `marks` list: a gt unlock service from before the update refuses to sign it.
- **gt-farm: `setup` says when the table cannot be read again after your answer, and exits 1.**
- **gt-farm: an engine name that is signed holds only letters, digits and `. _ - : [ ]`.** A row named otherwise is
  not asked about; the signing step names it and what to rename, signs the others and ends with an error.
