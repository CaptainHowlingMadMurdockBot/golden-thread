- A handoff written with `gt_handoff.py` now loads by itself after your next `/clear` in the same window (6 hours,
  setting `expiry_guard.handoff_pickup`).
- The signed farm manifest can name standing engines: farm packets go to them with no approval, window, count or
  expiry. L3 is still refused and the scrub, secret scan, level rules, spend cap and send log stay. Sign a manifest
  without them to end it.
- A ChatGPT-plan sign-in row can now be signed, under the standard gate only (strict refuses it).
- Signing offers every hosted engine: a Keychain key or a `.key` file in the farm folder can be signed too (standard
  gate only), the list holds 32, and engines are picked by number (Enter = all), never typed by name.
- Signing (`review`) now asks only which engines to approve; they receive farm packets, and the other choices are
  changed later with `settings`. When the Touch ID sheet cannot hold every engine it shows a summary (count per
  host, the standing permission, fingerprint) and the terminal lists them all.
