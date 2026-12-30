### gt-farm: farm jobs, one shipped class over one reviewed file (variant V)

- **New: `farm_job`, a gt-vault tool that runs one farm job through gt-farm's broker.** It takes a `class` and a
  `file`, and nothing else. The class is one of the six farm job classes gt-farm ships: quote-extract, extract,
  classify, generalize, log-triage and review. Each class is a fixed contract, with its own instructions,
  temperature and answer length, and nothing in it is filled in from the request. The file is a vault-relative path
  in your signed farm manifest. The broker sends the copy of that file you reviewed, whole. If the file is very long,
  the broker keeps whole lines from the top up to a fixed size; the session cannot choose the cut. The model is the
  signed row's. The tool runs the installed `gt_farm_broker.py job CLASS FILE` with no GT_* or PYTHON* variable. A
  stronger engine is a new request, never an automatic climb. [tests: test_gt_farm_broker, test_gt_vault_mcp]
- **A job runs on its own only for a file you wrote, on the engine you signed for unattended use.** It runs
  unattended when all of these hold: the file is owner-written; your manifest's unattended grant is live and names
  the class's engine; the file is still exactly the bytes you reviewed. It counts against the same daily cap U, and
  the same one-a-minute limit, as the hosted vault-answer questions. Anything else waits for you: a file a session
  wrote, a class bound to another engine, or a job past today's U. You approve its exact bytes in the window
  `farm_approve_open` opens, or it goes inside a window you opened for that engine. A file holding a secret is
  refused and never held. [tests: test_gt_farm_broker]
- **New: the review terminal binds job classes to engines.** After the unattended question,
  `gt_farm_corpus.py review` asks for the job classes: Enter keeps them, `-` removes them all, or type
  `CLASS=ROW, ...`. Only a shipped class (or `default`, the class farm packets use) and a signed row are accepted,
  each class once. Each class has one engine, and the signing summary lists them. [tests: test_gt_farm_corpus,
  test_gt_farm_corpus_lib]
- **Not run for this entry:** no test counts are claimed here; the release's own "How this release was tested"
  section carries them.
