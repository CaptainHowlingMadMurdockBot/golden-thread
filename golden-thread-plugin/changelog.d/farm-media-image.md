- **gt-farm: A signed row with api `gemini-image` makes pictures (`image-gen`), through the broker only.** The
  prompt is the text under `### INPUTS`; the PNG is checked, stripped and written to `~/.gt-scratch/farm/out/`.
  Media is off until `broker_media_daily_cap_usd` is set above 0 and the row has a per-unit price. No picture
  engine can be calibrated yet, so one is reached only by naming it and approving the request. Not yet tried
  against a live endpoint. Audio and video are refused.
