- **Added: a signed hosted farm row can be sent through a gt-lotr connection** (setting `farm_lotr_route =
  ROW=CONNECTION[,ROW=CONNECTION]`, empty by default, which changes nothing). The broker sends that row's request through
  the local LOTR daemon only when the connection's pinned address is exactly the row's signed one; otherwise nothing is
  sent, and it never falls back to the direct route by itself. Every farm send check applies as before. A reply LOTR
  withholds is its own outcome (`reply_withheld`; `withheld` in the gateway audit): the spend reserve stands and no other
  engine is tried. `gt_farm_broker.py submit REF --class CLASS --direct` sends such a job again on the direct route.
  Openai-chat text rows only. Through LOTR a 400's error text is not returned, so the automatic max_output_tokens retry
  does not happen there.
