- **Fixed: a number too large for a float is no longer a number in forms.** `gt_form` refused NaN and infinity but
  accepted an int like 10**400 for a number field, a `min`/`max`, a source argument or `cost_cap_usd`; it is now
  refused, as `gt_judge.safe_number` refuses it. Every ordinary int and float is accepted as before.
- **Fixed: the run window's number checks.** `gt_anchor` accepted NaN, infinity and 10**400 in a window, its caps, a
  slot's spend and a settled cost; each is now refused (a damaged or forged window file is not trusted).
- **Fixed: a Claude model name spelled with separators or digits.** `claude_model` (gt-farm) now also refuses
  'c-l-a-u-d-e', 'cl.aude', 'cla_ude' and digit look-alikes such as 'c1aude', 'cl4ude' and 'claud3' (1, 4 and 3 are
  read as l, a and e), so such an id is never used as a farm engine. Names without that letter run, such as
  'philanthropic-7b' and 'anthropic-hh-sft', and every engine model in the farm and price tables still pass.
