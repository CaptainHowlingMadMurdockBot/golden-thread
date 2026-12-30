- **Fixed (BREAKING: re-sign the farm manifest): signed hosted engines could not send.** The broker built each hosted
  engine from the signed row alone, which held no `origin` or `hf_repo`, so the Hugging Face check refused every row
  ("refused by the farm's hf_scan check"), first-party Gemini and the ChatGPT plan included. Each signed row now carries
  `origin`, `hf_repo`, `api` and `provider`, taken from the services row when you sign and read by the broker only
  from the signed row, never from the services table when it sends. `provider` lets the price table find the row, so
  the spend cap, Quick Ask's per-call cap and DART's allowance weights work for hosted rows. The rules stay as they were: Google's or OpenAI's own model on its
  listed host needs no scan (ADR-49), and every other row needs a clean scan of its repo. The terminal lists each
  row's api, origin and repo before you sign. The Touch ID sheet shows them per row, or counts them when it can only
  show a summary. A manifest signed before this change is not used ("re-sign the farm manifest"), and `review`
  starts the row choice over instead of telling you to delete it.
- **Fixed: the ChatGPT-plan row is sent with its own adapter.** The broker used to send every hosted row as
  openai-chat. A signed row with `api: chatgpt-plan` (key `chatgpt-plan`, the two always together) now goes to
  `/responses` with the plan adapter's body. It uses the sign-in token from `gt_chatgpt_login.py` and reads the
  event stream under the same size cap and deadline. Callers get one openai-chat-shaped reply. The scrub, secret
  scan, Releasable gate, level, wire and egress gate, spend cap and reply-model check all run as before. No other api
  can be signed.
- **Known limits.** A plan row takes no response schema, so a vault answer (which has one) is refused for it rather
  than sent without its schema. The plan request carries no token limit or temperature (the adapter sends none). A
  hosted row with no recorded context is refused by the context check until `gt_farm_calibrate.py NAME
  --context-only` records one. A row whose provider has no price row (the ChatGPT plan, some Gemini models) is
  still refused by Quick Ask and by a `broker_daily_cap_usd` above 0.
- **Added: farm packets by task class, picked by DART.** `farm_packet_submit` takes `{ref}` or `{ref, class}`; the
  sender never names an engine. With a class, the broker offers DART (`gt_farm_next.py`) the owner's signed standing
  engines, or only the one the manifest binds to that class, that are calibrated for the class. DART picks by its
  usual weights and the broker runs every check on the engine it chose. An engine refused before any contact is
  skipped for the next one, and the answer names it. Once an engine has been contacted no other engine is tried.
  Uncalibrated engines never get a turn: when none qualifies the answer is `not_calibrated` with one list of the
  engines that would need a calibration, and nothing is calibrated on its own. The ladder's rung 3 and second
  opinions submit with the ladder's class.
- **Changed (BREAKING): only calibrated engines get real work.** A farm packet must name its task class
  (`farm_packet_submit` requires it); without one the broker takes only gt-farm's own calibration probe packets, byte
  for byte, which is how a calibration you ask for still reaches an engine that is not calibrated yet. Ordinary
  packets are no longer held for approval, carried by a window or sent with approval off: they go to a calibrated
  standing engine or not at all. A farm_job needs its engine calibrated for its class, and a vault answer (local or
  hosted) needs its engine calibrated for quote extraction; otherwise the answer is `not_calibrated` naming it.
  Quick Ask is unchanged: you type it and approve every ask.
- **Changed: the gt-farm skill answers "I have other engines, calibrate them".** It lists every engine with its
  verdict per kind of work, names the uncalibrated ones in one list, and measures only the engines you name. This is
  your farm engines, not `/gt:gt-calibrate` (which picks Claude models for gt's own steps). Install asks nothing new.
