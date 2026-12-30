- **BREAKING (gt-farm 0.21.5): the broker now enforces each engine's `trusted` and `cleared` marks when it releases
  anything.** A new engine, and any engine whose row is not marked, is untrusted: it takes only public (L0) work of a
  class whose `farm-ladder.tsv` row says `untrusted` `yes`, with no override and no approval. This stops vault
  answers, farm jobs, farm packets, Quick Ask, hosted agent runs and a local engine's vault answers for every engine
  you have not marked (calibration stays open: its own entry). A hosted engine needs a row of its name in your farm service
  table with the same address and model as the signed row. Mark each engine at your own terminal:
  `gt_farm_table_write.py set-cells --vault VAULT --services TABLE --engine NAME --trusted yes`.
- Above an engine's `cleared` level (empty is L3) nothing goes by a standing permission, a window, an unattended
  grant or approval-off: a request that names the engine is held for your approval of its exact bytes and logged; the
  class route, a local engine's chat, grading and agent runs refuse instead. L4 to L6 are never held, and a local
  engine cleared below L3 takes none of them. A local engine's vault answers need it cleared L3, because the pages
  they carry are not levelled there. An approved request is checked again when it is sent.
