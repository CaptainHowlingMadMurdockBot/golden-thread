---
name: core_programmatic_over_agentic
description: "CORE rule — in every project, turn agentic processes into programmatic ones wherever possible and practical: a script does each step a script can do, and a model is used only for judgment. Reminder tier: whether a step could have been scripted is not mechanically checkable."
metadata:
  node_type: memory
  type: core
  level: core
  enforcement: reminder
  promoted: 2026-12-12
imperative: "Turn agentic processes into programmatic ones in all places where possible and practical: script every step a script can do, and use a model only where judgment is needed."
---

# Programmatic over agentic

**Turn agentic processes into programmatic ones in all places where possible and practical.**

(Owner's wording; put in place on the owner's request, 2026-12-12.)

## How to apply

- Before doing a step by hand or with a model, ask whether a script can do it. If it can, write or run the script.
- A sequence you have done twice is a script to write, not a habit to repeat.
- Use a model for judgment: design, review, reading something unstructured. Not for fetching, counting, moving, checking a condition or running fixed steps.
- When a tool refuses something for a mechanical reason, make the refusal checkable in one command rather than retrying by hand.

**Why `reminder` and not `validated`:** no hook can tell from a finished turn that a step could have been scripted. Claiming `validated` where nothing validates is the failure this tier exists to close. See [[core_rule_priority_model]].
