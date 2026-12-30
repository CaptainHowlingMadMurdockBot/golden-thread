- **The Console's start dialog lists every model a session can start on** (owner request, 2026-11-29). One list, in the
  dialog that comes up before a new session (`ui_session_model` on `ask`, the default): the Claude models, the launcher's
  local models, then every provider the "Other model" wizard can start (the ChatGPT plan, OpenAI, Gemini), each with its
  models in a select and, where the provider's live list is not available, a box for a typed name. A provider that cannot
  be used now is still listed, greyed, with the reason and what fixes it: the module that is off (and the step that turns
  it on), or the key that is not stored (and the command that stores it). A provider pick starts exactly as the wizard's
  does (`provider` and `provider_model` on `POST /api/session/start`).
  - **Fable can be picked.** `haiku`, `sonnet`, `opus` and now `fable` start a session, always direct (no base URL, no
    proxy, no translator). Fable is chosen per session: the `ui_session_model` setting still refuses it, so it cannot be
    saved as the default, and the dialog and the Session menu grey "Make it my default" for it. Quick Ask and the phone
    keep haiku, sonnet and opus.
  - `GET /api/session/models` adds `no_default` (the Claude models that are per session only); a row of
    `GET /api/session/providers` that cannot run adds `reason` and `how`.
  - No data-level block or warning is shown for a model outside Claude (owner ruling): the pick is the owner's.
  - [tests: tests/test_gt_ui_model_dialog.py (new; three of its tests drive the built page in a headless Chrome with
    GT_TEST_BROWSER=1), tests/test_gt_ui_session_model.py]
- **Added: OpenRouter models as a session's main model, through gt-aiproxy** (`aiproxy-openrouter`). The start dialog,
  the "Other model" wizard and the Session menu list the models of the OpenRouter rows of your farm services table (a
  row is an OpenRouter row when its base_url is https://openrouter.ai: the host decides, never the `provider` label),
  and the dialog and the wizard also take a name typed by hand. The table is read as untrusted data by the new
  `gt_main_models.py` (no key file is opened, nothing is contacted). `gt_provider.py run aiproxy-openrouter` has no
  built-in model: the model is the one named in `GT_AIPROXY_MODEL`.
  - **Every request carries the owner's blocked-provider list** as OpenRouter's `provider.ignore`. The list is read
    from where gt-farm keeps it (`ALWAYS_BLOCK` in gt-farm's `gt_farm_egress.py`, parsed as data and never run, only
    while that file matches gt-farm's MANIFEST.json; gt-farm must be installed, it need not be switched on) and handed
    to the proxy as `--ignore-providers`. Fail closed at each step: the picker starts nothing when the list cannot be
    read; the proxy refuses to start for an openrouter.ai upstream without the flag; and it refuses to send to
    OpenRouter without the list however it was started. The session cannot set or clear the field.
  - **Every request refuses data collection** (owner decision 2026-11-30): `provider.data_collection` "deny" goes beside
    `provider.ignore` on every OpenRouter request, so no host that keeps or trains on prompts serves the session. The
    session cannot set or clear it. When no host for the model passes both, the turn ends with an error that says so
    (OpenRouter's 404 or 503 is passed on as a 400, so it is shown at once and not retried). A row's own `block:` and
    `zero-retention` tokens are not carried yet.
  - **Claude never goes this way.** A model id that names Claude or Anthropic, a bare tier word (haiku, sonnet, opus,
    fable), a router (`openrouter/...`, `auto`) or a preset (`@preset/`) is refused by the console, the picker and the
    proxy (the proxy refuses the tier words for an OpenRouter upstream); the page itself refuses a typed name with
    claude or anthropic in it. Claude models run direct only.
  - **The key.** The proxy reads the OpenRouter key from the OS key store as `GT_AI_OPENROUTER_KEY` (macOS: the
    Keychain, service `gt-aiproxy`; store it with `gt_key_put.py GT_AI_OPENROUTER_KEY`). It is not the farm's
    `key_file`, which nothing here opens. Without it the session does not start and says which key is missing.
  - One provider per session, as before; such a session has no dollar budget and no data-level warning (owner ruling).
    **An OpenRouter session has no spend cap**: set a credit limit on the key. The dialog and the wizard say so.
    Continue in terminal gives `GT_AIPROXY_MODEL=<model> python3 gt_provider.py run aiproxy-openrouter -- claude
    --resume <id>`.
  - gt-aiproxy: new `--ignore-providers A,B,...` (OpenRouter upstreams only). `gt_provider.py list --json` rows add
    `needs` and `picks`; `gt_provider.py models aiproxy-openrouter` prints the farm rows' models.
  - Checked against fakes only: no request was sent to OpenRouter, and no real key was read. Which status OpenRouter
    answers with when no host qualifies (404 or 503) is from its documentation as remembered, not seen.
  - [tests: tests/test_gt_main_models.py (new), tests/test_gt_ui_main_model_routes.py (new),
    tests/test_gt_provider.py (OpenRouter), tests/test_gt_aiproxy.py (OpenRouterBlockList)]
- **Added: your farm's local engines as local main models, through gt-aiproxy** (`aiproxy-local`). The start dialog,
  the wizard and the Session menu list the engines of your farm services table that say `local: yes`, speak
  chat-completions, are on THIS machine (http or https to 127.0.0.1, localhost or [::1], with a port), name no key file
  and answer `GET <base_url>/models` when the list is drawn (one short loopback request per engine, from the console).
  The session names the engine, never an address: `gt_provider.py run aiproxy-local` reads the row named in
  `GT_AIPROXY_ENGINE` from the table again at the start and runs the proxy on that address with the row's model.
  - **No address rule was loosened.** Plain http still goes only to this machine. A row that says it is local and is
    elsewhere on your network (a LAN address, a `.local` name, https to another machine) is listed greyed with that
    reason and is refused by the picker: serving it means changing the proxy's address rule, which is an owner
    decision that has not been made. A keyed local engine, a row with no model, and a model id the proxy never takes
    (one naming Claude, a router) are listed greyed too, each with its reason; a stopped engine says "did not answer".
  - gt-aiproxy: new `--no-key`, in place of `--key-name`, for an upstream on this machine only: no key store is asked
    and no Authorization header is sent. A remote upstream always needs `--key-name`.
  - Nothing to store for this route: no key. The engine must be running; the dialog shows which are.
  - Checked against a fake engine on loopback only: no real engine served a session.
  - [tests: tests/test_gt_main_models.py (LocalEngines), tests/test_gt_provider.py (LocalEngine),
    tests/test_gt_aiproxy.py (NoKeyOnThisMachine), tests/test_gt_ui_main_model_routes.py (ManagerLocalEngine,
    LocalEngineRoutes, and one headless Chrome test with GT_TEST_BROWSER=1), tests/test_main_model_picker.py (the
    picker's entry list names both new routes)]
