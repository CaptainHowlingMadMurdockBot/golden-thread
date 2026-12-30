- **Fixed: a reply of many blank lines stalled the farm's claim count** (cubic). It counts the same claims, in linear time.
- **Fixed: the pipeline reply check raised on deeply nested JSON and was quadratic in blank lines.** It refuses the first
  ("nested too deeply", the ladder's rule) and is linear now.
- **Fixed: an integer of a million digits in a reply stalled parsing** on a Python without the int limit. Over 4300 digits
  the reply's JSON is refused, and an over-long line number is skipped.
