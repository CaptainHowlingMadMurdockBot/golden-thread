### The credential-assignment secret check no longer stalls on a long line

- One extra secret pattern in gt_farm_egress took cubic time on a long line of names with no assignment (about 14
  seconds for 4,000 characters), which could stall a snapshot scan or a hosted agent's tool result. It is now linear
  and flags the same lines.
