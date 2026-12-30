### Shadow farming settles quote disagreements without a model

- For `quote-extract`, a disagreement is now checked against the packet: a farm quote that is not in it is a dangerous
  miss, a real quote the farm left out is a miss, and anything else counts as agreement. Other classes, and
  differences in sources only, stay unsettled as before.
