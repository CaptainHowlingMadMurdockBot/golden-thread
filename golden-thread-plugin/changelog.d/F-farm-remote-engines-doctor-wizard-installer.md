### gt-farm and gt: remote engines explained in the doctor, the setup wizard, the installer and the docs

- **The doctor shows the hosted gate profile.** `gt_doctor.py --only hosted-p4` now begins with a `hosted-gate` row
  (standard or strict) and a `hosted-engines` row giving each remote engine's calibration standing and trust level
  (1 to 5). The sandbox precondition (P1) has a row of its own, `p1-sandbox`. Under `hosted_gate standard` (the
  default) the P1 and P4 rows that do not pass are hardening ADVICE (a WARN, not counted). They say in plain words that,
  without the sandbox's keys-folder read-deny or a LOTR hub on another machine, a key held as a plain file can be read
  by a steered session. Under `strict` they are FAIL rows as before.
  [tests: test_gt_doctor_hosted_p4]
- **The hosted setup wizard says where the key will live.** `gt_farm_hosted_setup.py` (dry run, check and real run)
  names the profile in force, alerts you to turn sandbox mode on for the strongest setting (remote engines work
  without it), notes that native Windows has no OS sandbox (strict needs WSL2), and says where the key goes. That is
  LOTR's store on this machine, behind sandbox mode's read-deny or, with sandbox mode off, a plain file: the weakest
  case.
  [tests: test_farm_hosted_setup]
- **New install question: "Turn on gt unlock?"** (`--gt-unlock keep|on`, or `gt_unlock` in an `--answers` file). It
  comes right after paranoid and names the kind of check (Touch ID, Windows Hello or an authenticator code). `keep`,
  the default and what Return gives, changes nothing. `on` runs gt_unlock's own steps after the install, at a
  terminal only, each asking for you itself. `policy enable` runs without `--factors`, so K is never lowered
  silently. With no terminal nothing is turned on, and the summary lists it as not applied. The installer never turns
  unlock off: `off` is refused.
  [tests: test_install_questions, test_install_questions_tokens]
- **Docs.** The gt-farm skill and FARM-LOCAL-ENGINES.md section 16 explain remote engines in plain words:
  - the two profiles;
  - held packets and exit 8;
  - owner windows;
  - calibration through the broker;
  - pools and opinions;
  - trust 1 to 5;
  - what "untrusted" means.

  The README's Start here and the install summary carry a short prompt-injection notice. It says injection is a risk
  of every LLM and gt adds no new route for it, and it describes the optional cleaning and screening layers (off by
  default), with what each catches and misses.
  [tests: test_farm_docs]
