- **Security fix (gt-farm, BREAKING): the code test no longer runs engine-written code outside the sandbox.**
  - The agent session has no shell. Its only way to run code is a `run` tool that goes through the sandbox, with the
    project read-only, no network and no home folder; the grader and the fixture check use the same wall.
  - The session starts with `--restricted --strict-mcp-config`; the harness keeps its git directory out of the
    session's reach.
  - Where no sandbox can run code (Windows; Linux without bubblewrap) the code test is refused with the reason.
  - Code-test verdicts from before are shown as not measured; run the test again.
