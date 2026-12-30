- **Fixed (gt-farm): a hosted agent run no longer tells DART its data is public.** It now says L2 (private), so
  DART's pick log shows L2. Known gap: a folder holding your own code (L3) is also reported as L2, because DART
  does not yet take a hosted engine for L3 while hosted agent runs allow it. Which runs are refused or held for
  your approval does not change.
