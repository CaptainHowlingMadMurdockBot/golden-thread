### Reading test output in the acceptance check is linear

- Hostile test output could stall `gt_farm_accept` for a long time. The pytest summary lines and the check tests'
  failure messages are now read in linear time, with the same verdicts. A summary count too long to read now marks the
  result as tampered instead of raising an error.
