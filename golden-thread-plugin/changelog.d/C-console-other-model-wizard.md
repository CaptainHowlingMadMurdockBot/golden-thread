- **Added: "Other model…" in the console, to run a session on another provider's model.** A button before the first message
  opens a short wizard: pick a provider (OpenAI, Gemini; shown only when the gt-ai-translator module is installed and on),
  then pick from that provider's live model list, then start. The list comes from the provider itself through the checked
  translator: new `node proxy.js models <provider>` (names only, never the provider's own text, cut to models the translator's
  templates accept, Claude names never offered, at most 500) behind new `gt_provider.py models NAME` and `gt_provider.py
  list --json`; the key is read by the translator from the key store and never reaches the console, the page or a log. With no
  key stored the wizard says so and shows the exact one-line command that stores it, which you run in a terminal. The console
  routes are `GET /api/session/providers` and `GET /api/session/provider-models?provider=`, and `POST /api/session/start` takes
  `"provider"` and `"provider_model"` together (not with `"model"`). The session's claude runs under `gt_provider.py run
  <provider> --`, so each session has its own translator (the sanctioned start path), with the chosen model as the
  translator's own model setting; such a session has no dollar budget (its price is unknown) and tells the model it is not a
  Claude model. It keeps its conversation, so Continue in terminal works: the command is `GT_AI_<P>_MODEL=<model> python3
  gt_provider.py run <provider> -- claude --resume <id>`. When the live list is not available (Windows in this release, or a provider that is down) the wizard shows common names
  for that provider, labelled as not checked against your key, and a box to type any other name (the translator refuses a name
  its templates do not own). Known gaps: the live list is not yet available on Windows; the page does not yet mark which models passed calibration; Claude models still run direct only.
- **Added: `gt_key_put.py NAME [--from-file PATH]`, to put a provider key where the translator reads it.** It reads the key from a
  file you already have (the bare key, `NAME=key` or `export NAME="key"`) or asks for it with no echo, and stores it in the
  macOS Keychain under the translator's own service (`gt-aiproxy`) by handing it to `security -i` on standard input, never on a
  command line; elsewhere, or with `--store file`, it writes the translator's mode-600 file store. It never prints the key, reads
  it back to check the store, and leaves your file alone. The wizard's "no key stored" step now shows this command.
- **Added: the other providers' models in the Session menu's Model select**, in one group per provider (live list when the key
  is stored, else common names, else a line saying what is missing). Choosing one sets the next session's provider and model; it
  cannot be saved as the default model yet.
- **Added: `@` file mentions, project word completions and hover meanings.** `@` in the prompt lists files under the session's
  folder; plain words complete from the loaded project's list (its `console-terms.md` with `word | meaning` lines, the vault's
  vocabulary pack, and the names of the project's own files); a term with a meaning gets a tooltip at its first mention in each
  answer paragraph. The loaded project follows `/gt:gt-open NAME` (the folder name, a unique prefix or unique initials) or
  `/project NAME`. File links in answers now prefer the loaded project's own file, so `README.md` means that project's README.
- **Changed: the Gemini model list leaves out models that cannot chat** (text-to-speech, image, transcription, embedding, robotics and
  computer-use models). **Fixed: `install.sh` registers its own folder by its physical path**; with a link in the path (a folder reached
  through a symlink) the registered path made `gt_provider.py` refuse the translator ("reached through a link").
