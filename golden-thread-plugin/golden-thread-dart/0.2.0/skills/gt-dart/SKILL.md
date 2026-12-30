---
name: gt-dart
description: "Build a change with DART: refine, design, review, job table, failing test, engine build held for approval, apply. macOS preview. Use when the user says: build this with DART, DART build, plan and build this."
plain:
  - cmd: "/gt-dart:gt-dart"
    does: "Builds one change with DART: you agree the plan, a test fails first, an engine writes the code, and nothing lands without your yes."
    how: "Walks refine, design, review and plan with you, then DART picks an engine, which edits a copy that your tests check and holds for approval."
    when: "You want a change built and checked rather than typed into your tree by hand."
    next: "/gt:gt-list tasks mine"
    hear: "build this with DART|DART build|plan and build this"
model_intent: balanced
---

# DART build (preview, macOS)

Scripts are in `~/.claude/golden-thread/hooks/` (called `<hooks>`). The project must be a git repository with
`tests/` at its top (Python `unittest`), on a branch named `build/...`. Stop at each ★ for the user's yes.

1. **Refine ★** Ask one question at a time; write a one-page page: goal, in, out, done means.
2. **Design** Write what it does, the real interfaces by file and name, and what is left out.
3. **Design review** `python3 <hooks>/dart.py review PACKET` with the page and design in PACKET. A different maker
   than the author reviews. If it fails or refuses, say so; do not call the design reviewed.
4. **Plan ★** A table: job, behaviour, files, failing test, depends on. One job is one file or one behaviour.
5. **Test** Write the failing `tests/test_<name>.py`, run it, see it fail, commit it. A test for a file that does
   not exist yet cannot be committed first: put it in an empty folder and pass that folder as `--hidden`.
6. **Build** Write the brief to a file, then:
   `python3 <hooks>/prior_work.py --terms WORDS --files FILES --out REPORT` (a non-zero exit means it found
   something, not that it failed), then
   `python3 <hooks>/dart.py build NAME --brief-file BRIEF --edit FILES --tests test_<name> --tree PROJECT
   --prior-work REPORT --reuses "WHAT OR WHY NOT" --hold`
7. **Code review** Read the held patch; send it with the design to `dart.py review`.
8. **Apply ★** Run all the project's tests on a copy with the patch. Only when they pass and the user says yes:
   `DART_TREE=PROJECT python3 <hooks>/dart_step.py --apply PATCH-NAME.held`

A refusal prints why and nothing is sent. Report it; never work around it. Words that must never be sent go in
`~/.claude/golden-thread/dart-private.txt`, one regular expression per line.
