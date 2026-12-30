- **Fixed: the gt-demo farm act expected a dry run that send enforcement now refuses.** The act shows the refusal as it is: the
  sample packet is refused because nobody has marked the demo's engine trusted, then the command the owner would run to mark it
  is shown and not run. The demo marks no engine and writes no owner record. The two demo tests expect the refusal in place of
  the dry-run line. Enforcement is unchanged. [tests: test_demo_module_acts, test_demo_feature_acts]
- **Docs:** MANUAL.md says a named engine is sent without approval when it is inside DART's comparable set, not only when it is
  DART's own pick. [tests: test_farm_override_docs]
