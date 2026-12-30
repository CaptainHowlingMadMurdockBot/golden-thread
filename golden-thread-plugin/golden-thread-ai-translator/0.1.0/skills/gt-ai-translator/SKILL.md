---
name: gt-ai-translator
description: "Explain how to run a Claude Code session on OpenAI, Gemini, OpenRouter, a local engine or a provider described in a template, via gt's loopback translator (a daemon, or one of its own per session): session, run, daemon install, daemon status, clients, templates. Use when the user says: run Claude Code on Gemini, run Claude Code on OpenAI, add a provider template, install the ai translator, is the translator running."
plain:
  - cmd: "/gt-ai-translator:gt-ai-translator"
    does: "Explains how to run a Claude Code session on OpenAI, Gemini or a provider you describe in a template, through gt's translator on 127.0.0.1."
    how: "gt_provider.py run translator-openai (or translator-gemini) starts claude through the translator daemon when it is installed and proves itself (node proxy.js session), else through a translator of its own for that session (node proxy.js run). The provider key comes from the OS key store, never from the environment."
    detail: "one provider per session, fixed by its token; the daemon proves itself before anything secret-derived is sent, and a session's whole process tree pauses if it vanishes (at most 10 minutes, then it ends); Claude models are refused in templates and in every request; gt checks proxy.js against its MANIFEST before running it."
    when: "You want OpenAI, Gemini or another provider as the main provider of a session."
    next: "/gt:gt-settings"
    hear: "run claude code on gemini|run claude code on openai|add a provider template|install the ai translator|is the translator running|translator daemon status"
model_intent: fast
---

# Golden Thread AI translator

Anthropic Messages in, OpenAI chat completions or native Gemini out, on 127.0.0.1 only. One file,
`<root>/scripts/proxy.js` (Node 18 or newer, no dependencies), where `<root>` is the folder two levels above this
skill's base directory. Each provider is a template: `openai`, `gemini`, `chatgpt` (ChatGPT plan sign-in, no API key),
`openrouter` and `localengine` ship in `<root>/templates/`; any other OpenAI- or Gemini-shaped provider needs a template
you write (below). A provider that speaks neither shape goes through gt-farm. It needs Node 18 or newer.

gt never runs a proxy.js it has not checked: gt core's `gt_translator_check.py` (in `~/.claude/golden-thread/hooks`)
finds the module under gt's plugin root and compares `proxy.js` and every template with the module's MANIFEST before
any caller runs it (`python3 -I ~/.claude/golden-thread/hooks/gt_translator_check.py verify` prints the node and
proxy.js it accepts). Below, `node proxy.js` means that pair.

## Keys

A provider key is read only from a key store: service `gt-aiproxy` (the name is kept, so keys stored earlier still
work), account = the template's `keyVar`. Tell the user to store it in their own terminal; never ask for, print or store its value:

| Platform | Store it with (it asks for the value) |
|---|---|
| macOS | `security add-generic-password -s gt-aiproxy -a OPENAI_API_KEY -w` |
| Linux | `secret-tool store --label=gt-aiproxy service gt-aiproxy account OPENAI_API_KEY` |
| Windows | `python -I %USERPROFILE%\.claude\golden-thread\hooks\gt_keystore.py put OPENAI_API_KEY` (a DPAPI file) |

On macOS and Linux a mode-600 file `~/.config/gt-aiproxy/keys/NAME` is the last resort, used with a warning. The old
`~/.claude/gt-aiproxy/keys` is never read (BREAKING in 0.23). A key in the environment is ignored and named in a
warning. A Keychain or Secret Service that hangs makes that provider unusable; the file is then not read.

## Use

In the user's own terminal (it starts a new `claude`; it replaces nothing in this session). The picker's entries,
besides `anthropic-direct`:

| Entry | Key | Model and address |
|---|---|---|
| `translator-chatgpt` | none (ChatGPT plan sign-in) | the template's default and `map` |
| `translator-openai` | `OPENAI_API_KEY` | the template's |
| `translator-gemini` | `GEMINI_API_KEY` | the template's |
| `translator-openrouter` | `GT_AI_OPENROUTER_KEY` | the model named in `GT_AI_OPENROUTER_MODEL` |
| `translator-localengine` | none | a farm local engine named in `GT_AI_LOCAL_ENGINE` |

```bash
python3 <gt>/scripts/gt_provider.py run translator-gemini      # or translator-openai; add -- <command> for another
```

`<gt>` is the core gt release folder. The picker verifies the translator, then runs the session through the daemon
when it is installed and proves itself, else through `run` (on Windows always `run`, unless daemon.json sets
`windows_session`: Windows cannot pause a session). It refuses when a settings file would override the session.
Every picker entry, `anthropic-direct` included, clears the cloud switches (`CLAUDE_CODE_USE_BEDROCK`, `_VERTEX`,
`_FOUNDRY` and every other `CLAUDE_CODE_USE_*`) for the child, so "direct" really goes to Anthropic and a translator
entry really goes to its one provider, never to a cloud provider a variable in the shell named.

By hand, the same two ways:

- `node proxy.js session <provider> -- claude ...` runs through the daemon. It mints a token for this session and
  provider (only its sha256 goes to `~/.config/gt-ai-translator/clients.json`), makes the daemon prove itself, takes a
  lease and starts the child. It refuses, naming `run`, when the daemon is down or does not prove itself; it never
  falls back. When the child exits, its row is removed and the exit code is the child's. While the session lives,
  its launcher re-stamps the row every 12 hours: the 48-hour limit on a row (every writer of `clients.json` drops rows
  older than that) is for a session whose launcher died without removing its row (killed with -9), never for a live
  one, so a session may run for days.
- `node proxy.js run [--handoff-fd N | --handoff-path PYTHON] <provider> -- claude ...` is a translator of its own
  for one session: an ephemeral port, a token in memory, the key read by this process; it ends with the child. It needs
  no daemon.json. On Windows the DPAPI store needs the interpreter a gt caller hands over, so `run` by hand refuses
  there: "no interpreter handed over: start it through gt".

Both give the child `ANTHROPIC_BASE_URL` (`/<provider>` on the translator's port), `ANTHROPIC_AUTH_TOKEN`, the
template's default model for every Claude Code model slot (or its `map` alias for opus, sonnet, haiku) and
`CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS=1`, plus only PATH, HOME, USER, LOGNAME, SHELL, TERM, COLORTERM, TERM_PROGRAM,
TERM_PROGRAM_VERSION, LANG, LC_*, TMPDIR, TZ, SSL_CERT_FILE and NODE_EXTRA_CA_CERTS (on Windows also the system
variables). Nothing else reaches the child: no key, no `ANTHROPIC_API_KEY`, no `HTTPS_PROXY` or `NO_PROXY`, no
`SSH_AUTH_SOCK`, no `XDG_*`, no `GH_TOKEN`. Behind a corporate proxy the child's own WebFetch and remote MCP servers
therefore fail. The child keeps HOME and its Claude login, so a plain `claude` outside the translator still works.

Both refuse to start while any settings file Claude Code may read (the user's, every project `.claude/` from the
current folder up, the managed file) or any `--settings` value in the child's command sets an `ANTHROPIC_*`,
`CLAUDE_CODE_USE_*`, `CLAUDE_CONFIG_DIR` or proxy variable, or `apiKeyHelper`; an unreadable settings file refuses too.
The message names the file and the key, never the value. Settings inside an `sh -c` string are not seen.

## OpenRouter and local engines

Two shipped providers have no model of their own; the caller names it at start. Both work with `run` only: the daemon
serves neither. A session owns only the named model (another name is a 400), and a Claude, tier-word, router or preset
id is refused before any key is read. A user template named `openrouter` or `localengine` is refused as taken.

- `openrouter`: the model comes from `GT_AI_OPENROUTER_MODEL`. It needs `--ignore-providers` (the picker reads
  gt-farm's blocked-provider list), sent as `provider.ignore` with `provider.data_collection` "deny" on every request.
  Without the list nothing starts and nothing is sent. No request or template can set or clear either value, and only
  the shipped template may use openrouter.ai.
- `localengine`: the model comes from `GT_AI_LOCALENGINE_MODEL` and the address from `--base`, http or https on 127.x
  or [::1] with a port. It takes no key. The picker fills both from the engine named in `GT_AI_LOCAL_ENGINE`.

## The daemon

```bash
node proxy.js daemon install         # the service: a launchd agent, a systemd --user unit, or a Windows logon task
node proxy.js daemon status          # ours (and which providers are usable), nothing listening, or something else
node proxy.js daemon reload          # read the keys again after storing one (Windows: a restart)
node proxy.js daemon restart | uninstall
node proxy.js clients list | clients revoke <id> | clients revoke --all
```

- `install` runs gt's recorded interpreter (`~/.claude/golden-thread/interpreter.json`) on `gt_translator_check.py`,
  writes the unit with that interpreter's path (not its realpath, so an upgrade of Python does not break it) running
  `gt_translator_exec.py daemon` from gt's hooks folder, loads it, proves it (a temporary row, hello, `/health`), and
  puts the old unit back if the proof fails. The supervisor verifies proxy.js again at every start, holds the instance
  lock and stays node's parent; a refusal is printed by `daemon status`. gt's install.sh runs `daemon install
  --refresh` after an upgrade when a unit exists.
- `~/.config/gt-ai-translator/daemon.json` (mode 600, written by `install`, unknown fields refused): `port` (6660),
  `upstream_proxy` (`http://host:port` or null), `ca_file`, `models` (`{"<provider>": "<model>"}`),
  `upstream_timeout_seconds` (600), `windows_session` (false), `socket` (false; Linux socket activation),
  `pause_limit_minutes` (10). `run` reads it too when it is there.
- `node proxy.js daemon` itself runs only under `gt_translator_exec.py`, which the unit starts: it holds the instance
  lock and the parent pipe the daemon needs. Started by hand, it refuses and names `gt_translator_exec.py`.
- The daemon serves every provider whose key it found; a provider with no key is named unusable and the others serve.
  It writes nothing but its log (`daemon.log`, cut to 5 MiB at start) and never holds a key, a token or upstream text
  in it. A second start exits; a held port is retried by the service.
- A session's token works only for its provider (another provider's path is a 403) and only while its launcher holds
  its lease: it is dead within a second of the launcher dying or of `clients revoke`. If the daemon vanishes, the
  launcher stops the child and every descendant (SIGSTOP), so nothing sends the token while another process could hold
  the port, and continues after the daemon proves itself again. After `pause_limit_minutes` without it, or Ctrl-C,
  the session ends cleanly ("translator did not return within N min: session ended"). A descendant that detached from
  the tree is not paused. Windows sessions are not paused.

## Add a provider with a template

Create the folders once with `mkdir -p -m 700 ~/.config/gt-ai-translator ~/.config/gt-ai-translator/templates`, then
put one JSON file per provider in it (folder mode 700; files of this user, not group- or other-writable, not symlinks
or hard links, at most 16 KiB, at most 16 files). Templates are read once, at the start of `run`, `session` or the
daemon: after a change, start a new session (or `daemon restart`). `node proxy.js templates` shows what would load and
why a file was refused; a bad file is skipped whole. Two files with the same `name` are both refused. The top level is
exactly `{"provider": {...}, "llm": [...]}`; an unknown, missing or misplaced field refuses the file.

| `provider` (how to reach it) | `llm` (a list of 1 to 32 entries, the models it serves) |
|---|---|
| `name`: `^[a-z][a-z0-9-]{0,30}$`, unique; `openai` and `gemini` are taken | `owns`: model globs of `[A-Za-z0-9_.:/*-]`, `*` the only wildcard (at most 4 runs of `*`), anchored, e.g. `["qwen/*"]` |
| `base`: https URL, http only on 127.x or [::1] with `keyVar` null; no user, query, fragment or trailing slash; not on anthropic.com or claude.ai | `supports.tools` (bool), `supports.maxTools` (1..256) |
| `shape`: `openai` or `gemini` (the wire format) | `supports.parallelToolCalls` (bool; required for both shapes) |
| `keyVar`: exactly `GT_AI_<NAME>_KEY`, the name upper-cased with `-` as `_`: the key store account; `null` only on a loopback base | `supports.images` (bool; false turns images into placeholder text) |
| `auth` (optional): `{"header": name, "scheme": "Bearer" or ""}` | `supports.tokenParam`: `max_tokens` or `max_completion_tokens` (openai shape only) |
| `headers` (optional): up to 8 fixed headers; never the auth header or a transport header, never a key | `map` (optional): `{"opus"|"sonnet"|"haiku": model}`, each owned by its own entry |
| `spki_sha256` (optional): 1 to 8 base64 SHA-256 pins of the upstream's public key (inspection proxies break them) | `default`: on exactly one entry, a model that entry owns |
| `exclude.body`: object merged into every request (4 KiB, depth 4); keys only from: openai `provider`, `reasoning_effort`, `metadata`, `seed`, `user`; gemini `safetySettings` | |
| `exclude.features`: any of `images`, `documents` | |

No `owns` glob, `map` value or `default` may contain `claude` or `anthropic` or match a Claude probe name (so `*`,
`a*` and `C*` are refused): Claude never goes through the translator. A request's model is matched against the `llm`
entries in order; the first that owns it supplies `supports`. `GT_AI_<NAME>_MODEL` replaces the default for `run` and
`session` (daemon.json's `models` next) only with a model the template owns. An example sits beside the shipped templates:
`ollama.json.example` (a keyless local server). A template names the host that receives its key: read `base` before you
use one from anyone else.

## Your own proxy or gateway

If your own gateway already speaks the Anthropic Messages format, no translator is needed: set `ANTHROPIC_BASE_URL` and
`ANTHROPIC_AUTH_TOKEN` for Claude Code and run plain `claude`.

If it speaks OpenAI chat completions on this machine with no key, put this template in
`~/.config/gt-ai-translator/templates/mygw.json` (mode 600, edit the port and model names) and run
`node proxy.js run mygw -- claude`:

```json
{
  "provider": {
    "name": "mygw",
    "base": "http://127.0.0.1:4000/v1",
    "shape": "openai",
    "keyVar": null,
    "exclude": { "body": {}, "features": ["documents"] }
  },
  "llm": [
    {
      "default": "gpt-5",
      "map": { "haiku": "gemini-3.5-flash-lite" },
      "owns": ["gpt-*", "gemini-*"],
      "supports": { "tools": true, "maxTools": 128, "parallelToolCalls": true, "images": true, "tokenParam": "max_completion_tokens" }
    }
  ]
}
```

`base` is the address up to, and without, `/chat/completions`. Use 127.0.0.1, not `localhost`. If the gateway rejects
`max_completion_tokens`, set `tokenParam` to `max_tokens`. `default` and every `map` value must match `owns`. Plain http
without a key is loopback only. A template with a key needs an https base; a local gateway that needs a key must serve
https, with its certificate named in daemon.json's `ca_file`.

## Supported subset

The upstream request is built from named fields only. This applies to every provider.

| Request | What is in it |
|---|---|
| Accepted | `model`, `messages`, `max_tokens`, `system`, `stream`, `temperature`, `top_p`, `stop_sequences`, `tools`, `tool_choice` (`auto`, `any`, `tool`, `none`); text, base64 png/jpeg/gif/webp images, `tool_use`, `tool_result` (with `is_error`) |
| Accepted, never sent | `metadata`, `thinking`, `context_management`, `output_config`, `cache_control`, assistant thinking blocks |
| Replaced | a document, or an image inside a tool result, becomes placeholder text |
| Refused with a 400 | any other field or block, server tools such as web search, image URLs |

An answer must hold exactly one choice, a known `finish_reason` and only calls of offered tools with JSON-object
arguments; anything else is a 502. A call must also be one the turn allowed: `tool_choice` `none` allows no call, a
named choice that tool only.

## Rules it keeps

- Listens on 127.0.0.1 only; refuses a request with an Origin header or a Host other than `127.0.0.1:<port>` or
  `localhost:<port>` before anything else; without a valid token, one fixed 401 that names nothing. `/health` needs
  the session's token (`run`) or a proof (the daemon). Only `POST /<provider>/v1/messages` is served.
- Each request's model is refused (400, the upstream never called) when it contains `claude` or `anthropic` or is a
  router model (`openrouter/auto` and the like), whatever the template owns.
- A key goes only to its own template's host, over TLS checked against the bundled roots plus daemon.json's `ca_file`
  (no environment variable changes trust), never through a redirect. An explicit `upstream_proxy` carries a
  non-loopback upstream as CONNECT then TLS to the template host; its credential, if any, is the key store's
  `GT_AI_UPSTREAM_PROXY_AUTH` and goes only on the CONNECT. Environment proxy variables are never read.
- A provider's 429 (a limit) is passed on as a 429, so the session waits and tries again; gt sets no cap of its own.
- The upstream's error text is never passed on: a 4xx shows as a 400 "the upstream answered with status N", a 5xx,
  timeout or no answer as a 502. Requests, upstream answers and the built answer are each capped at 32 MiB.
- A command that cannot run exits 126; one that is not found, 127.
- Caps: `run` takes 32 connections, the daemon 48; 16 sessions with a lease, a header must arrive within 10 s and a request within 30 s. Memory:
  each request reserves 8 times its body (at least 16 MiB) from a 1 GiB budget and waits up to 30 s for it (then a
  503); a large answer is charged to that budget too (a 502 when it does not fit).

## Known limits

- Answers are buffered, then sent as one synthetic stream, so there is no live text. Up to `maxTools` tools are sent (shipped: 128 OpenAI, 64 Gemini).
  Over the cap, gt-vault and LOTR tools are kept first, then Claude Code's own, then other MCP tools; the model and
  the log are told which were left out. If the gt tools alone do not fit, the request is refused. A provider set to
  take no tools at all gets none, gt's included, with the same notice.
- Gemini tool schemas are cut down before sending. Not working against the real Gemini API: a Claude Code 2.1.332
  session was refused with 400 INVALID_ARGUMENT (2026-11-30, with the translator build installed that day; cause not
  yet known).
- Gemini behind an OpenAI-shaped gateway: thought signatures are not carried, so a gateway that requires them can
  refuse the turn after a tool call. Use `translator-gemini` (the native shape) for tool work.
- Provider-side aliases (a preset or gateway name mapped to Claude) are invisible to the model-name rule.
- Processes of the same user can read the translator's memory or the Keychain item (macOS's ACL lets
  `/usr/bin/security` read it); anything holding a live token can spend through it.
- Tested only against fake upstreams on loopback. Untested: a real OpenAI or Gemini key; the systemd unit and the
  Windows task on a real machine; Windows exclusive port binding.

| What the session shows | Why | What to do |
|---|---|---|
| 400 "check the <KEY> key in its key store" | the upstream answered 401 or 403 | Store the right key, then `daemon reload` (or a new `run`). |
| 400 "<KEY> is in no key store" | no key for that provider | Store it (above). |
| 503 "the translator is busy" | the memory budget was full for 30 s | Claude Code retries; fewer parallel sessions or agents. |
| 502 "unexpected shape" | the provider changed its answer format | Check `daemon.log`, report it. |
| "translator lost: session paused until it returns" | the daemon stopped | It restarts on its own (`daemon status`); the session continues. |
| `session` refuses: "is not running or did not prove itself" | no daemon, or something else on the port | `daemon status`; `daemon install`; or use `run`. |
