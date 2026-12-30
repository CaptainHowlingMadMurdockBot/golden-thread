- **Changed (BREAKING for a workflow that does this): a model's answer that a later model reads must have a schema.**
  In a saved workflow, a `claude` or `agent` step whose prompt reads `{{steps.ID.output...}}` of another `claude` or
  `agent` step is refused at check time unless that earlier step declares a `schema`. Without one the reply is free
  text, and free text read by the next prompt is the one path by which one step's answer can steer another model. A
  schema may now also carry `maxLength` (a whole number from 1 to 100000) on a string, and a reply over it is refused
  like any other schema miss. The two saved workflows that ship (`build-with-escalation`, `fix-and-attack`) are
  unaffected; a workflow of your own that chains two model steps needs a schema on the first. [tests: test_workflow_hardening]
