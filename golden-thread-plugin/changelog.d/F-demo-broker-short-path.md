- **Fixed: the gt-demo "local answers" act failed under a long home folder name.** The farm broker's Unix socket path may be at
  most 100 bytes, and the demo put the broker folder at `<demo sandbox home>/.claude/golden-thread/broker`, which passed that with
  a nine-letter user name on Linux or a deep test sandbox. The act printed "broker_unavailable" instead of "no_engine". The demo
  now keeps the broker folder short, at `/tmp/gt-demo-broker-<hash of the demo vault path>`, one per demo vault, and
  `/gt-demo:gt-demo remove` deletes it with the vault. [tests: test_demo_feature_acts]
