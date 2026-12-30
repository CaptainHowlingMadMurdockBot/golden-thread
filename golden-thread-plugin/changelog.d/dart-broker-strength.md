- gt-farm 0.21.5: a farm packet submitted by class may ask for a strength: `gt_farm_broker.py submit REF --class C
  --strength small|mid|top`. Exactly that strength or a refusal; an unknown word is refused as unknown. On the broker's
  routes DART now reads each engine's `maker` and `strength` from your own (owner-written) service table row, and
  leaves out an untrusted or uncleared engine with the same rule and reason the release uses. Naming an engine of
  another strength than the one asked is held for your approval. The gt-vault `farm_packet_submit` tool and
  `gt_farm_send.py` cannot ask for a strength yet.
