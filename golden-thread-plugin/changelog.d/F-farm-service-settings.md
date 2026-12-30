### gt-farm: the farm service's safety limits are locked settings

- **Added: eight settings that override the farm service's defaults.** `farm_require_cap` (on),
  `farm_lock_secret_hits` (5), `farm_lock_spend_multiple` (2), `farm_lock_sends_minute` (240),
  `farm_lock_sends_day` (4000), `farm_lock_unknown_engines` (10), `farm_on_needs_check` (off) and
  `farm_keys_via_lotr` (on). For each number, 0 turns that trigger off. All are locked: only a person at a terminal
  can change one, in either direction; a Claude session and the console page cannot. This change registers them
  only; the broker and the service do not read them yet. [tests: test_farm_service_settings]
