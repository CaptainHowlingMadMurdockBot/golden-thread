- **Fix: a hosted engine whose row sets an `effort` is no longer skipped for "no bug check on file" after it was
  checked.** `gt_farm_bugcheck.py NAME` files each run under the services table row's model, effort and host. The
  broker builds a hosted engine from the signed row, which has no effort cell, so its gate looked for a record with
  no effort and found none, on every send. The gate now reads the effort from the signed row's extras, the ones the
  request carries. Nothing else about the gate changed: an engine with no record for its model, effort and host is
  still refused, and a security, release, prod or deploy class still needs 4 of the last 5.
