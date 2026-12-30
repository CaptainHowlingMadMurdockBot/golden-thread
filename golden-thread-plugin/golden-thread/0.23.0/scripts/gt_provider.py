#!/usr/bin/env python3
"""gt_provider.py -- start one process on another model provider (gt 0.23.0). Standard library only.

    gt_provider.py list [--all]                  the providers whose module is on (--all: also the hidden ones);
                                                 `run` is what refuses when a provider's key variable is unset
    gt_provider.py list --json                   the same as one JSON line, for the console's wizard
    gt_provider.py models NAME                   one JSON line: the models this provider offers this key (names only;
                                                 a translator provider; the key is read from the key store by the
                                                 checked translator and never printed). translator-openrouter: the
                                                 models of the OpenRouter rows of your farm services table (read as
                                                 data; no key is read and nothing is contacted). translator-localengine:
                                                 the names of that table's local engines on this machine
    gt_provider.py check NAME                    the setting names `run` would set and unset
    gt_provider.py run NAME [--] [COMMAND [ARGS...]]
                                                 run COMMAND (default: claude) on that provider
    gt_provider.py --help | COMMAND --help       this text

Session only: nothing is written. The child gets the environment this picker process started with, plus the entry's
keys (base URL, model names, an `env` block limited to ENV_OK), minus its unsets (every key another entry sets and this
one does not, and ANTHROPIC_BASE_URL and ANTHROPIC_AUTH_TOKEN unless it sets them); the picker reads no credential. The Python interpreter itself may add or change a few variables before
the picker runs (stock macOS python3 adds SDKROOT, CPATH, LIBRARY_PATH, MANPATH, a CommandLineTools python adds
__PYVENV_LAUNCHER__; locale coercion may add LC_CTYPE); use a Python from a venv or Homebrew if that matters. Run the
script itself, not a symlink to it: the release is read from the folder above scripts/, and through a link an optional
module is refused (fail closed). CLAUDE_CONFIG_DIR is ignored, as install.sh ignores it: modules live under
~/.claude. An entry in PROVIDERS that breaks a rule is an internal error; one that needs an optional module is hidden
unless it is installed, on and admits this release. An entry with a `translator` runs COMMAND under the
gt-ai-translator module's proxy.js, only after gt core's verify_translator (gt_translator_check.py from gt's hooks
folder, never this folder) accepted node and proxy.js: `proxy.js session` through the translator daemon when
`proxy.js daemon status` proves it is ours (on Windows only with daemon.json's windows_session), else `proxy.js run`, a
translator of its own, handed this interpreter (check_interpreter) for the Windows key store and the ChatGPT-plan
refresh (gt_chatgpt_login.py token, which `proxy.js models` is handed too). The translator reads the key from the key
store, sets the base URL, a session token bound to that one provider and the models, and builds the child's environment
from its own allow-list; the picker hands it only an allow-list too (CHILD_ENV), so no key or credential of this shell
reaches it. Translator entries refuse to start while a settings file Claude Code may read (the user's, each project
.claude/ from the current folder up, the managed file) or a --settings value in COMMAND sets an ANTHROPIC_*,
CLAUDE_CODE_USE_*, CLAUDE_CONFIG_DIR or proxy variable, or apiKeyHelper; an unreadable one refuses too. Every entry
clears the cloud switches (CLAUDE_CODE_USE_BEDROCK, _VERTEX, _FOUNDRY and any other CLAUDE_CODE_USE_*), which would
send the child to a cloud provider instead of the one picked.
translator-openrouter and translator-localengine always run a translator of their own (`run`; the daemon serves
neither). translator-openrouter has no built-in model: the caller names one in GT_AI_OPENROUTER_MODEL (the console's
model dialog sets it; a Claude, router or preset id is refused: Claude runs direct, never through OpenRouter or a
proxy). The translator is always handed the owner's blocked-provider list (--ignore-providers), read as data from where
gt-farm keeps it (gt_farm_egress.py ALWAYS_BLOCK, parsed and never run, only while that file matches gt-farm's
MANIFEST.json); when the list cannot be read nothing starts. The translator also sends provider.data_collection "deny"
with every OpenRouter request. translator-localengine has no address, key or model of its own: the caller names one of
the owner's farm local engines in GT_AI_LOCAL_ENGINE, and its address and model are read from the farm services table
at the start (untrusted data: gt_main_models.py). Only an engine on this machine is started (http or https to
127.0.0.1, localhost or [::1], with a port: url_ok's own rule for plain http; localhost is handed on as 127.0.0.1),
with no key; an engine elsewhere on the network is refused. The picker writes nothing; a translator session writes its
token's hash to the daemon's clients.json. Output names providers, setting
NAMES, files and counts, never a value. Exit: 0 | 1 refused or internal error | 2 usage or unknown provider | 126/127 command.
"""
import sys
sys.dont_write_bytecode = True                           # first, so no import below leaves a .pyc anywhere
import os                                                # noqa: E402
ENV0 = dict(os.environ)                                  # the child's environment comes only from this snapshot
import functools, glob, hashlib, hmac, json, pathlib, re, shutil, stat, subprocess   # noqa: E401,E402

HERE = os.path.dirname(os.path.abspath(__file__))
RELEASE = os.path.basename(os.path.dirname(HERE))       # the folder above scripts/ is this release's version
sys.path.insert(0, HERE)

PROVIDERS = [
    {"name": "anthropic-direct", "label": "Anthropic, direct (the default: no base URL)"},
    {"name": "translator-chatgpt", "label": "OpenAI models on your ChatGPT plan, no API key (translator)",
     "needs": "gt-ai-translator", "translator": "chatgpt"},
    {"name": "translator-openai", "label": "OpenAI models through the gt-ai-translator", "needs": "gt-ai-translator",
     "translator": "openai", "key_name": "OPENAI_API_KEY", "offer": ["gpt-5"]},
    # calibrated 2026-11-21 (templates/calibration): 2.5-flash is listed but 404s
    {"name": "translator-gemini", "label": "Gemini models through the gt-ai-translator", "needs": "gt-ai-translator",
     "translator": "gemini", "key_name": "GEMINI_API_KEY",
     "offer": ["gemini-3.8-flash", "gemini-3.5-flash-lite", "gemini-3.1-pro-preview"]},
    {"name": "translator-openrouter", "label": "OpenRouter models through the gt-ai-translator",
     "needs": "gt-ai-translator", "translator": "openrouter", "key_name": "GT_AI_OPENROUTER_KEY",
     "model_env": "GT_AI_OPENROUTER_MODEL", "block": "openrouter"},
    {"name": "translator-localengine", "label": "Your farm's local engines through the gt-ai-translator",
     "needs": "gt-ai-translator", "translator": "localengine", "engine_env": "GT_AI_LOCAL_ENGINE"},
]

URL_KEY, MODEL_KEY = "ANTHROPIC_BASE_URL", "ANTHROPIC_MODEL"
# always cleared unless the entry sets them: a shell left by a proxied session holds a dead URL and its session token;
# and the cloud switches, which would send the child to Bedrock, Vertex or Foundry instead of the provider picked
CLOUD = ("CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY")
CLOUD_RX = re.compile(r"\ACLAUDE_CODE_USE_[A-Z0-9_]+\Z")
MANAGED = frozenset((URL_KEY, "ANTHROPIC_AUTH_TOKEN") + CLOUD)
ALIAS_KEYS = {"haiku_model": "ANTHROPIC_DEFAULT_HAIKU_MODEL", "sonnet_model": "ANTHROPIC_DEFAULT_SONNET_MODEL",
              "opus_model": "ANTHROPIC_DEFAULT_OPUS_MODEL"}
# what a translator entry hands proxy.js from this environment (proxy.js narrows it again for its child; a test holds
# that every name proxy.js passes on is one of these), so no key or credential reaches the translator or its child
CHILD_ENV = re.compile(r"\A(?:PATH|HOME|USER|LOGNAME|SHELL|TERM|COLORTERM|TERM_PROGRAM|TERM_PROGRAM_VERSION|LANG|TMPDIR|TZ"
                       r"|SSL_CERT_FILE|SSL_CERT_DIR|NODE_EXTRA_CA_CERTS|EDITOR|VISUAL|CLAUDE_CONFIG_DIR"
                       r"|__CF_USER_TEXT_ENCODING|SYSTEMROOT|SYSTEMDRIVE|WINDIR|COMSPEC|PATHEXT|USERPROFILE|APPDATA"
                       r"|LOCALAPPDATA|PROGRAMDATA|TEMP|TMP|USERNAME|LC_[A-Z_]+)\Z")
# what the translator (never its child) also gets: the Secret Service helper's two variables (Linux key store), and its
# settings (GT_AI_<P>_MODEL and GT_AI_UPSTREAM_TIMEOUT_SECONDS, which `run` and `session` honour)
PROXY_ONLY = re.compile(r"\A(?:DBUS_SESSION_BUS_ADDRESS|XDG_RUNTIME_DIR)\Z")
TRANSLATOR_SETTINGS = re.compile(r"\A(?:GT_AI_[A-Z0-9_]{1,40}_MODEL|GT_AI_UPSTREAM_TIMEOUT_SECONDS)\Z")
# what an entry's env block may set, and the shape of each value: only keys an entry above uses
ENV_OK = {"CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS": re.compile(r"\A[01]\Z")}
ALLOWED = frozenset((URL_KEY, MODEL_KEY) + tuple(ALIAS_KEYS.values()) + tuple(ENV_OK))
SESSION_KEYS = ALLOWED                       # what a proxied session sets (proxy.js's settingsEnv): `direct` clears them

NAME = re.compile(r"\A[a-z0-9][a-z0-9-]{0,30}\Z")
VAR = re.compile(r"\A[A-Z][A-Z0-9_]{0,63}\Z")
MODEL = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:/@-]{0,79}\Z")
LABEL = re.compile(r"\A[A-Za-z0-9 ,.()'/:+-]{1,80}\Z")
CMD = re.compile(r"\A[A-Za-z0-9._/+-]{1,200}\Z")
if os.name == "nt":                                      # native Windows: a command path also has \ and a drive's :
    CMD = re.compile(r"\A[A-Za-z0-9._/\\:+-]{1,200}\Z")
URL = re.compile(r"\A(https?)://(\[::1\]|[a-z0-9.-]{1,253})(?::([0-9]{1,5}))?(?:/[a-z0-9._~-]+)*/?\Z")
HOST_LABEL = re.compile(r"\A[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
IPV4 = re.compile(r"\A(?:(?:25[0-5]|2[0-4][0-9]|1?[0-9]?[0-9])\.){3}(?:25[0-5]|2[0-4][0-9]|1?[0-9]?[0-9])\Z")
LOOPBACK = ("127.0.0.1", "localhost", "[::1]")
HIDDEN = "<hidden>"
REASON = re.compile(r"\A[\x20-\x7e]{1,400}\Z")          # a refusal's reason: paths and names, printable, short
# what a settings file Claude Code reads must not set for a proxied session (proxy.js holds the same list)
BLOCKED_VAR = re.compile(r"\A(?:ANTHROPIC_\w*|CLAUDE_CODE_USE_\w*|CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS|CLAUDE_CONFIG_DIR"
                         r"|(?:HTTPS?|ALL|NO)_PROXY)\Z", re.I)
BLOCKED_KEY = ("apiKeyHelper",)
MANAGED_SETTINGS = {"darwin": "/Library/Application Support/ClaudeCode/managed-settings.json",
                    "linux": "/etc/claude-code/managed-settings.json",
                    "win32": r"C:\Program Files\ClaudeCode\managed-settings.json"}.get(sys.platform)
# an entry with no built-in model: the variable the caller names the model in (`model_env`); proxy.js reads it
MODEL_ENVS = ("GT_AI_OPENROUTER_MODEL",)
# an entry with no address, key or model of its own (`engine_env`): the variable the caller names one of the owner's farm
# local engines in; the address and the model come from the farm services table at the start (resolve)
ENGINE_ENVS = ("GT_AI_LOCAL_ENGINE",)
# the owner's standing block list (2026-10-29: these providers never serve a request). `block` on an entry names the
# family; every entry of that translator provider must carry it (entry_problem; proxy.js sends nothing to openrouter.ai
# without it), and the list itself is read from where gt-farm keeps it: (module, file in its release, the table's name
# there). No copy of the names lives here.
BLOCK_SOURCE = {"openrouter": ("gt-farm", "scripts/gt_farm_egress.py", "ALWAYS_BLOCK")}
BLOCK_TRANSLATOR = {"openrouter": "openrouter"}             # the translator provider -> its block-list family
SLUG = re.compile(r"\A[a-z0-9][a-z0-9._-]{0,39}\Z")
MAX_BLOCK = 64
HELP = (["-h"], ["--help"])
HELP_TEXT = __doc__.strip()
USAGE = "usage: gt_provider.py list [--all|--json] | models NAME | check NAME | run NAME [--] [COMMAND ...]"


# -- the display layer: say() is the only place text leaves this program ---------------------------------
class Shown(str): pass                                   # noqa: E701 -- text that passed one of the helpers below


def _shape(rx, v): return Shown(v) if isinstance(v, str) and rx.match(v) else Shown(HIDDEN)      # noqa: E704


def name(v): return _shape(NAME, v)            # noqa: E704
def label(v): return _shape(LABEL, v)          # noqa: E704
def cmd_name(v): return _shape(CMD, v)         # noqa: E704
def num(n): return Shown(str(int(n)))          # noqa: E704
def reason(v): return _shape(REASON, v)        # noqa: E704
def names(ks): return Shown(", ".join(_shape(VAR, k) for k in ks) or "none")      # noqa: E704


def say(template, *parts, err=False):
    """template is a literal; a part that did not pass a helper prints as <hidden>."""
    text = template % tuple(p if isinstance(p, Shown) else HIDDEN for p in parts) if parts else template
    print(text, file=sys.stderr if err else sys.stdout, flush=True)


# -- rules -----------------------------------------------------------------------------------------------
def host_ok(host):
    """A remote host: a dotted IPv4 address, or lower-case labels ending in a word (the entry is the allow-list)."""
    if IPV4.match(host):
        return True
    labels = host.split(".")
    return (len(labels) >= 2 and all(HOST_LABEL.match(p) for p in labels)
            and bool(re.match(r"\A[a-z]{2,63}\Z", labels[-1])))


def url_ok(u):
    """https, or http to loopback with a port; a plain host; a plain lower-case path; nothing else."""
    m = URL.match(u) if isinstance(u, str) else None
    if not m:
        return False
    scheme, host, port = m.group(1), m.group(2), m.group(3)
    if port is not None and not 0 < int(port) < 65536:
        return False
    if host in LOOPBACK:
        return scheme == "https" or port is not None
    return scheme == "https" and host_ok(host)


def model_ok(v): return isinstance(v, str) and bool(MODEL.match(v))      # noqa: E704


def entry_problem(e):
    """-> None when the entry may be used, else the field at fault."""
    if not isinstance(e, dict) or not isinstance(e.get("name"), str) or not NAME.match(e["name"]):
        return "name"
    if e.get("needs") is not None and not (isinstance(e["needs"], str) and NAME.match(e["needs"])):
        return "needs"
    if e.get("base_url") and not url_ok(e["base_url"]):
        return "base_url"
    tr = e.get("translator")
    if "translator" in e and not (isinstance(tr, str) and re.match(r"\A[a-z][a-z0-9-]{0,30}\Z", tr)
                                  and e.get("needs") == "gt-ai-translator" and not e.get("base_url")
                                  and not e.get("env") and not any(e.get(f) for f in ("default_model",) + tuple(ALIAS_KEYS))):
        return "translator"
    # the openrouter provider names its model at start; localengine takes address and model from a named engine
    if (e.get("model_env") is not None or tr == "openrouter") and not (e.get("model_env") in MODEL_ENVS and tr == "openrouter"):
        return "model_env"
    if (e.get("engine_env") is not None or tr == "localengine") and not (
            e.get("engine_env") in ENGINE_ENVS and tr == "localengine" and "key_name" not in e):
        return "engine_env"
    if e.get("block") != BLOCK_TRANSLATOR.get(str(tr)):
        return "block"
    if "key_name" in e and not (tr and isinstance(e["key_name"], str) and VAR.match(e["key_name"])):
        return "key_name"
    if "offer" in e and not (tr and isinstance(e["offer"], list) and e["offer"] and all(model_ok(m) for m in e["offer"])):
        return "offer"
    env = e.get("env") or {}
    if not isinstance(env, dict) or any(k not in ENV_OK or not isinstance(v, str) or not ENV_OK[k].match(v)
                                        for k, v in env.items()):
        return "env"
    for f in ("default_model",) + tuple(ALIAS_KEYS):
        if e.get(f) and not model_ok(e[f]):
            return "model"
    return None


def provider_env(e):
    """-> the settings this entry sets ({key: value}); every key is in ALLOWED."""
    out = {URL_KEY: e.get("base_url"), MODEL_KEY: e.get("default_model")}
    out.update({k: e.get(f) for f, k in ALIAS_KEYS.items()})
    out.update(e.get("env") or {})
    return {k: v for k, v in out.items() if v and k in ALLOWED}


def unset_keys(e):
    """-> every key a proxied session sets (SESSION_KEYS and MANAGED) and every key another entry sets, minus the ones
    this entry sets: a child never keeps the last provider's settings (a translator entry gets its base URL, token and
    models from the translator)."""
    return sorted((MANAGED | SESSION_KEYS | {k for o in PROVIDERS if isinstance(o, dict) for k in provider_env(o)})
                  - set(provider_env(e)))


def child_env(e):
    """anthropic-direct: this environment minus the unsets and the cloud switches. A translator entry: the allow-list
    only, plus PROXY_ONLY and the translator's settings, plus the entry's keys and what `resolve` set: what proxy.js
    gets; it builds its child's environment from its own allow-list, so PROXY_ONLY never reaches the child."""
    if e.get("translator"):
        keep = lambda k: CHILD_ENV.match(k) or PROXY_ONLY.match(k) or TRANSLATOR_SETTINGS.match(k)  # noqa: E731
        return dict({k: v for k, v in ENV0.items() if keep(k)}, **dict(provider_env(e), **(e.get("set") or {})))
    unset = unset_keys(e)
    return dict({k: v for k, v in ENV0.items() if k not in unset and not CLOUD_RX.match(k)}, **provider_env(e))


def module_file(m, rel):
    """-> (path, bytes) of the module's file `rel` (scripts/NAME) when the release folder, scripts/, MANIFEST.json and
    the file pass gt_translator_check's file rules (this user's, not group- or other-writable, one link, no link at or
    below the release folder) and the SHA-256 of the bytes returned is the one MANIFEST.json records, else (None, None):
    the caller refuses."""
    vd = os.path.realpath(m["version_dir"])
    path = os.path.join(vd, *rel.split("/"))
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("gt_translator_check_for_provider", os.path.join(HERE, "gt_translator_check.py"))
        tc = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(tc)
        if os.path.islink(os.path.abspath(m["version_dir"])):
            return None, None                            # the release folder itself is a link (below it, _owned refuses)
        for d in (vd, os.path.dirname(path)):
            tc._owned(d, "folder", "dir")
        for f in (os.path.join(vd, "MANIFEST.json"), path):
            tc._owned(f, "file", "file")
        want = json.loads(pathlib.Path(vd, "MANIFEST.json").read_bytes())["files"][rel]["sha256"]
        data = pathlib.Path(path).read_bytes()
        got = hashlib.sha256(data).hexdigest()
        return (path, data) if isinstance(want, str) and hmac.compare_digest(want, got) else (None, None)
    except Exception:                                    # noqa: BLE001 -- anything unreadable, odd or refused: refused
        return None, None


# -- the blocked-provider list, and an entry made ready to run ---------------------------------------------
class Refusal(Exception): pass                           # noqa: E701 -- a run that must not start (args: why, in plain words)


def block_from_source(text, const, family):
    """-> [provider name] for `family` from the table named `const` in gt-farm's source text, read as DATA (parsed,
    never imported or run), or None unless it is exactly one such table, a literal, holding 1 to MAX_BLOCK plain names,
    each once."""
    import ast
    try:
        found = [n.value for n in ast.parse(text).body if isinstance(n, ast.Assign)
                 and any(isinstance(t, ast.Name) and t.id == const for t in n.targets)]
        table = ast.literal_eval(found[0]) if len(found) == 1 else None
        slugs = table.get(family) if isinstance(table, dict) else None
        if not isinstance(slugs, (list, tuple)) or not 1 <= len(slugs) <= MAX_BLOCK \
                or not all(isinstance(x, str) and SLUG.match(x) for x in slugs) or len(set(slugs)) != len(slugs):
            return None
        return list(slugs)
    except Exception:                                    # noqa: BLE001 -- not readable as that table: no list
        return None


def blocked_providers(family):
    """-> ([provider name], None): the owner's standing block list for `family`, from where gt-farm keeps it
    (BLOCK_SOURCE), or (None, why) when it cannot be read. gt-farm need not be switched on, only installed for this
    release; its file is used only while it matches gt-farm's MANIFEST.json (module_file). Fail closed: the caller
    starts nothing without the list."""
    module, rel, const = BLOCK_SOURCE[family]
    lead = "the blocked-provider list could not be read"
    m = module_on(module, False)
    if not m:
        return None, ("%s: gt-farm keeps it (gt_farm_egress.py) and is not installed for this release; no request goes "
                      "out without the list" % lead)
    data = module_file(m, rel)[1]
    if data is None:
        return None, ("%s: gt-farm's gt_farm_egress.py does not match its MANIFEST.json, or is reached through a link: "
                      "reinstall gt-farm" % lead)
    try:
        slugs = block_from_source(data.decode("utf-8"), const, family)
    except UnicodeDecodeError:
        slugs = None
    if slugs is None:
        return None, "%s: gt-farm's gt_farm_egress.py holds no usable %s table" % (lead, const)
    return slugs, None


def resolve(e):
    """-> the entry as it runs. An entry with a `model_env` has the model the caller named in that variable checked
    (proxy.js reads the variable itself); one with a `block` gets `ignore`, the block list the translator is handed; one
    with an `engine_env` gets the address (`base`) and model (`set`) of the farm local engine the caller named, read from
    the farm services table now (gt_main_models.local_engine: an engine on this machine with no key). Raises
    Refusal(why): nothing named, a model that may not go through a proxy (gt_main_models.model_problem: Claude, a router,
    a preset), an engine that is not on this machine, or a block list that cannot be read. The value is never in the
    message."""
    if not e.get("model_env") and not e.get("block") and not e.get("engine_env"):
        return e
    out = dict(e)
    if e.get("engine_env"):
        import gt_main_models as mm                      # beside this script; standard library only, reads no key
        v = ENV0.get(e["engine_env"]) or ""
        if not v:
            raise Refusal("the engine was not named for %s: %s is not set (the console's model dialog sets it; in a "
                          "terminal put %s=NAME before the command)" % (e["name"], e["engine_env"], e["engine_env"]))
        eng, why = mm.local_engine(os.path.expanduser("~"), v)
        if eng is None:
            raise Refusal(why)
        at = URL.match(eng["base_url"]) if url_ok(eng["base_url"]) else None     # this picker's own rules, held again
        if not (at and at.group(2) in LOOPBACK and at.group(3) and model_ok(eng["model"])):
            raise Refusal("the engine's address is not on this machine (loopback, with a port), or its model is not a model name")
        # proxy.js takes plain http to an address only, not to a name: localhost is this machine's 127.0.0.1
        out["base"] = re.sub(r"\A(https?://)localhost:", r"\g<1>127.0.0.1:", eng["base_url"]).rstrip("/")
        out["set"] = {"GT_AI_LOCALENGINE_MODEL": eng["model"]}
    if e.get("model_env"):
        import gt_main_models as mm                      # beside this script; standard library only, reads no key
        v = ENV0.get(e["model_env"]) or ""
        if not v:
            raise Refusal("no model was named for %s: %s is not set (the console's model dialog sets it; in a terminal "
                          "put %s=MODEL before the command)" % (e["name"], e["model_env"], e["model_env"]))
        why = mm.model_problem(v)
        if why:
            raise Refusal("the model named in %s cannot be used: %s" % (e["model_env"], why))
    if e.get("block"):
        slugs, why = blocked_providers(e["block"])
        if slugs is None:
            raise Refusal(why)
        out["ignore"] = slugs
    return out


# -- settings a proxied session must not have overridden -------------------------------------------------
def _read_settings(path):
    """-> the parsed settings file, None when there is none; raises ValueError(why) when it cannot be checked."""
    try:
        st = os.stat(path)                               # a FIFO or a device is refused before it is read
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError:
        raise ValueError("cannot be read, so it cannot be checked") from None
    if not stat.S_ISREG(st.st_mode) or st.st_size > 4 << 20:
        raise ValueError("is not a regular file of at most 4 MiB, so it cannot be checked")
    try:
        raw = pathlib.Path(path).read_bytes()
    except OSError:
        raise ValueError("cannot be read, so it cannot be checked") from None
    try:
        return json.loads(raw)
    except ValueError:
        raise ValueError("is not valid JSON, so it cannot be checked") from None


def _overrides(v):
    if not isinstance(v, dict):
        return ["is not a JSON object, so it cannot be checked"]
    why = ["sets %s" % k for k in BLOCKED_KEY if k in v]
    if isinstance(v.get("env"), dict):
        why += ["env sets %s" % k for k in v["env"] if isinstance(k, str) and BLOCKED_VAR.match(k)]
    return why


def settings_files(cwd):
    """Every settings file Claude Code may read: the user's two, each project .claude/ from cwd up, the managed file."""
    home = os.path.expanduser("~")
    out = [os.path.join(home, ".claude", n) for n in ("settings.json", "settings.local.json")]
    d = os.path.abspath(cwd)
    while True:
        out += [os.path.join(d, ".claude", n) for n in ("settings.json", "settings.local.json")]
        if os.path.dirname(d) == d:
            break
        d = os.path.dirname(d)
    return list(dict.fromkeys(out + ([MANAGED_SETTINGS] if MANAGED_SETTINGS else [])))


def settings_blocks(command, cwd=None):
    """-> why a proxied session must not start (file or argv, then the setting NAME; never a value), [] when none.
    The same rules as proxy.js's: settings files, each --settings value in COMMAND (a file or inline JSON), and an
    `env` in COMMAND that sets a session variable, changes folder, splits words or drops the environment."""
    cwd = cwd or os.getcwd()
    out = []
    for f in settings_files(cwd):
        try:
            v = _read_settings(f)
        except ValueError as w:
            out.append("%s %s" % (f, w))
            continue
        out += ["%s %s" % (f, w) for w in (_overrides(v) if v is not None else [])]
    env_at, i = -1, 0
    while i < len(command):
        a = str(command[i])
        if re.search(r"(^|[\\/])env\Z", a):
            env_at = i
        nv = re.match(r"\A([A-Za-z_][A-Za-z0-9_]*)=", a)
        if nv and BLOCKED_VAR.match(nv.group(1)):
            out.append("argv %s= sets a session variable for the child" % nv.group(1))
        elif env_at >= 0 and i > env_at and (re.match(r"\A-[a-zA-Z0-9]*[CSiu]", a) or a == "-" or
                                             re.match(r"\A--(chdir|split-string|unset|ignore-environment)(=|\Z)", a)):
            out.append("argv env option changes the folder, splits words or drops the session's settings")
        elif a == "--settings" or a.startswith("--settings="):
            x = (str(command[i + 1]) if i + 1 < len(command) else "") if a == "--settings" else a[len("--settings="):]
            i += a == "--settings"
            if x.strip().startswith("{"):
                try:
                    out += ["--settings (inline JSON) %s" % w for w in _overrides(json.loads(x))]
                except ValueError:
                    out.append("--settings (inline JSON) is not valid JSON, so it cannot be checked")
            else:
                f = os.path.join(cwd, x)
                try:
                    v = _read_settings(f) if x else None
                except ValueError as w:
                    out.append("--settings %s %s" % (f, w))
                else:
                    out += (["--settings %s is not there, so it cannot be checked" % f] if v is None else
                            ["--settings %s %s" % (f, w) for w in _overrides(v)])
        i += 1
    return out


def refuse_settings(command):
    """True (after saying why, names only) when a proxied session must not start."""
    blocked = settings_blocks(command)
    if blocked:
        say("refusing to start: Claude Code would let these settings override the session the proxy sets up (remove "
            "them, or use anthropic-direct):", err=True)
        for b in blocked:
            say("  %s", reason(b), err=True)
    return bool(blocked)


# -- the gt-ai-translator ----------------------------------------------------------------------------------
def translator_check():
    """gt core's gt_translator_check from gt's hooks folder (the sealed copy), loaded by path; None when it is missing."""
    p = os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "hooks", "gt_translator_check.py")
    if not os.path.isfile(p):
        return None
    import importlib.util
    spec = importlib.util.spec_from_file_location("gt_translator_check_hooks", p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _probe_env():
    return {k: v for k, v in ENV0.items() if k in ("PATH", "HOME", "USER", "LOGNAME", "LANG", "SYSTEMROOT", "SystemRoot",
                                                  "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP")}


def _windows_session():
    try:
        p = pathlib.Path(os.path.expanduser("~"), ".config", "gt-ai-translator", "daemon.json")
        return p.stat().st_size <= 1 << 16 and json.loads(p.read_bytes()).get("windows_session") is True
    except (OSError, ValueError, AttributeError):
        return False


def translator_argv(e, command):
    """-> (argv, fds to keep) for COMMAND under the checked translator, or (None, why). `session` when the daemon is
    ours (POSIX, or Windows with windows_session), else `run`, handed this interpreter for the Windows key store. An
    entry whose model or engine is named at start always runs `run`, with --base or --ignore-providers as resolve set
    them; one without what it needs starts nothing."""
    if e.get("block") and not e.get("ignore"):
        return None, "the blocked-provider list was not read for %s" % e["name"]
    if e.get("engine_env") and not e.get("base"):
        return None, "no engine was read for %s" % e["name"]
    tc = translator_check()
    if tc is None:
        return None, "gt_translator_check.py is not in gt's hooks folder (re-run gt's install.sh); the translator is not run unchecked"
    try:
        c = tc.verify_translator()
    except tc.Refused as r:
        return None, "the translator failed its check: %s" % r
    mode = "run"
    own = e.get("model_env") or e.get("engine_env")      # the daemon holds no block list and no engine's address
    if not own and (os.name != "nt" or _windows_session()):
        try:
            r = subprocess.run([c.node, c.proxy_js, "daemon", "status", "--quiet"], env=_probe_env(), cwd=os.path.expanduser("~"),
                               stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
            mode = "session" if r.returncode == 0 else "run"
        except (OSError, subprocess.SubprocessError):
            mode = "run"
    words, fds = [], ()
    if mode == "run":
        try:
            words, fds = tc.handoff(tc.check_interpreter(sys.executable))
        except tc.Refused as r:
            if os.name == "nt":                          # only the Windows key store needs it
                return None, "this interpreter cannot be handed to the translator: %s" % r
    flags = (["--base", e["base"]] if e.get("base") else []) + \
        (["--ignore-providers", ",".join(e["ignore"])] if e.get("block") else [])
    return [c.node, c.proxy_js, mode] + list(words) + flags + [e["translator"], "--"] + list(command), fds


def translator_models_argv(e):
    """-> (argv, fds) for `proxy.js models [--handoff-fd N] PROVIDER` under the checked translator, or (None, why). fds: the
    handoff pipe to pass and close after the spawn (empty when this interpreter could not be handed over: the plan provider
    then cannot refresh its sign-in, and says so). POSIX only: on Windows the key store needs the interpreter handed over by
    path, which `models` does not take in this release."""
    if os.name == "nt":
        return None, "the model list is not available on Windows in this release"
    tc = translator_check()
    if tc is None:
        return None, "gt_translator_check.py is not in gt's hooks folder (re-run gt's install.sh); the translator is not run unchecked"
    try:
        c = tc.verify_translator()
    except tc.Refused as r:
        return None, "the translator failed its check: %s" % r
    try:
        words, fds = tc.handoff(tc.check_interpreter(sys.executable))
    except tc.Refused:
        words, fds = [], ()
    return [c.node, c.proxy_js, "models"] + list(words) + [e["translator"]], fds


# -- the providers and optional modules ------------------------------------------------------------------
class Internal(Exception): pass                          # noqa: E701 -- a PROVIDERS entry breaks a rule (args: its name)


def entries():
    for e in PROVIDERS:
        if entry_problem(e):
            raise Internal(e.get("name") if isinstance(e, dict) else None)
    return {e["name"]: e for e in PROVIDERS}


@functools.lru_cache(maxsize=None)
def module_on(module, need_on=True):
    """Installed (beside this release or in the plugin cache), on, and admitting RELEASE? -> the discovered module
    (gt_components' dict), else None. Anything unknown: None. need_on=False: installed and admitting RELEASE is enough
    (a file of the module is read as data; nothing of it runs)."""
    bare = module.replace("gt-", "", 1); short = "gt_" + bare.replace("-", "_") + ".py"      # noqa: E702
    short = {"gt-ai-translator": "proxy.js", "gt-farm": "gt_farm_egress.py"}.get(module, short)  # the translator's one script is Node
    home = os.path.expanduser("~")
    own = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
    roots = [own] if glob.glob(os.path.join(own, "golden-thread-" + bare, "*", "scripts", short)) else []
    roots += [h.rsplit(os.sep, 4)[0] for h in
              glob.glob(os.path.join(home, ".claude", "plugins", "cache", "*", module, "*", "scripts", short))]
    try:
        import gt_components as gc                       # module.json and the recorded choice only: runs nothing
        for root in roots:
            for m in gc.discover_modules(root):
                if m["name"] == bare or m["data"].get("plugin") == module:
                    ok = (not m["reasons"]
                          and (not need_on or gc.read_choices(home).get(m["name"], m["data"].get("default")) == "on")
                          and gc.requires_gt_admits(m["data"].get("requires_gt"), RELEASE) is True)
                    return m if ok else None
    except Exception:                                    # noqa: BLE001
        return None
    return None


# -- commands --------------------------------------------------------------------------------------------
class Usage(Exception): pass                             # noqa: E701 -- bad arguments; Usage(True): help asked for


def pick(args, want_cmd):
    """NAME [--] [COMMAND ...] -> (entry, command, None), or (None, None, exit code) after saying why."""
    if not args or args[0].startswith("-") or args[1:2] in HELP:
        raise Usage(*([True] if args[:1] in HELP or args[1:2] in HELP else []))
    dashed = args[1:2] == ["--"]
    rest = args[2:] if dashed else args[1:]
    if (rest and not want_cmd) or (not dashed and rest[:1] and rest[0].startswith("-")):
        raise Usage()
    e = entries().get(args[0])
    if e is None:
        say("unknown provider: %s (gt_provider.py list shows them)", name(args[0]), err=True)
        return None, None, 2
    if e.get("needs") and not module_on(e["needs"]):
        say("refused: %s needs an optional module that is not installed or is switched off", name(args[0]), err=True)
        return None, None, 1
    return e, rest, None


MODEL_NAME = re.compile(r"\A[\x21-\x7e]{1,128}\Z")
HOW_MAX = 400


def _plain(v, n=300):
    """A one-line plain text of at most n characters, or ''."""
    return v if isinstance(v, str) and len(v) <= n and re.match(r"\A[\x20-\x7e]*\Z", v) else ""


def cmd_models(args):
    """NAME -> one JSON line {ok, provider, models, default} or {ok: false, error, how}; exit 0 only for ok."""
    e, _, rc = pick(args, want_cmd=False)
    if e is None:
        return rc
    if e.get("model_env"):
        return models_from_farm(e)
    if e.get("engine_env"):
        return engines_from_farm(e)
    if not e.get("translator"):
        say("%s", Shown(json.dumps({"ok": False, "error": "the model list is read through the gt-ai-translator, which this "
                                                         "provider does not use"})))
        return 1
    argv, fds = translator_models_argv(e)
    if argv is None:
        say("%s", Shown(json.dumps({"ok": False, "error": _plain(fds) or "the translator could not be run"})))
        return 1
    try:
        # 200 s: a plan sign-in refresh (gt_chatgpt_login.py, bounded by proxy.js at 150 s) may run before the list is read
        r = subprocess.run(argv, env=child_env(e), cwd=os.path.expanduser("~"), stdin=subprocess.DEVNULL,
                           capture_output=True, timeout=200, pass_fds=fds)
        raw = json.loads(r.stdout.decode("utf-8", "replace").strip().splitlines()[-1])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        say("%s", Shown(json.dumps({"ok": False, "error": "the translator gave no usable model list"})))
        return 1
    finally:
        for fd in fds:
            try:
                os.close(fd)
            except OSError:
                pass
    if isinstance(raw, dict) and raw.get("ok") is True and isinstance(raw.get("models"), list):
        out = {"ok": True, "provider": e["name"],
               "models": [m for m in raw["models"] if isinstance(m, str) and MODEL_NAME.match(m)][:500],
               "default": raw.get("default") if isinstance(raw.get("default"), str) and MODEL_NAME.match(raw["default"]) else None}
        say("%s", Shown(json.dumps(out)))
        return 0
    out = {"ok": False, "error": _plain(raw.get("error") if isinstance(raw, dict) else "") or "the provider gave no model list"}
    how = _plain(raw.get("how") if isinstance(raw, dict) else "", HOW_MAX)
    if how:
        out["how"] = how
    say("%s", Shown(json.dumps(out)))
    return 1


def models_from_farm(e):
    """`models` for an entry with no built-in model (translator-openrouter): one JSON line {ok, provider, models, labels,
    typed, need, need_how[, note]}, the model ids of the OpenRouter rows of the owner's farm services table
    (gt_main_models: the table is untrusted data; no key file is opened, nothing is contacted). `typed`: another name
    may be typed. `need`: what must be stored before a session can start, and `need_how` the command that stores it.
    {ok: false, error, how} when the block list cannot be read: then no session could start, so nothing is offered."""
    slugs, why = blocked_providers(e["block"]) if e.get("block") else ([], None)
    if slugs is None:
        say("%s", Shown(json.dumps({"ok": False, "error": _plain(why, HOW_MAX) or "the blocked-provider list could not be read",
                                    "how": "Install gt-farm for this release (gt's install.sh, or /gt:gt-setup): it keeps "
                                           "the list of providers a request is never routed to."})))
        return 1
    import gt_main_models as mm
    got = mm.openrouter_models(os.path.expanduser("~"))
    out = {"ok": True, "provider": e["name"], "models": [m for m in got["models"] if model_ok(m)][:200], "typed": True,
           "need": "Needs your OpenRouter key in the key store as %s. Every request refuses data collection and carries "
                   "gt-farm's block list (%d providers it is never routed to). There is no spend cap here: set a credit "
                   "limit on the key." % (e["key_name"], len(slugs)),
           "need_how": "python3 <gt scripts>/gt_key_put.py %s" % e["key_name"]}
    out["labels"] = {m: _plain(got["labels"].get(m) or m) or m for m in out["models"]}
    if got.get("why"):
        out["note"] = _plain("No model is listed (%s): type a model name." % got["why"]) or "No model is listed: type a model name."
    say("%s", Shown(json.dumps(out)))
    return 0


def engines_from_farm(e):
    """`models` for translator-localengine: one JSON line {ok, provider, models, labels, typed: false, off[, note]}. `models` are
    the NAMES of the owner's farm local engines that can be a main model now (on this machine, no key; gt_main_models,
    the table read as untrusted data), `labels` add each one's model, and `off` lists the rows that say they are local
    and cannot be used, each with the reason and what would change it. No address is printed and no engine is contacted."""
    import gt_main_models as mm
    got = mm.local_engines(os.path.expanduser("~"))
    engines = got["engines"][:200]
    out = {"ok": True, "provider": e["name"], "models": [x["name"] for x in engines], "typed": False,
           "labels": {x["name"]: "%s (%s, on this machine)" % (x["name"], x["model"]) for x in engines},
           "off": [{"name": x["name"], "reason": _plain(x["reason"], HOW_MAX), "how": _plain(x["how"], HOW_MAX)}
                   for x in got["off"][:60]]}
    if got.get("why"):
        out["note"] = _plain("No engine is listed (%s)." % got["why"]) or "No engine is listed."
    say("%s", Shown(json.dumps(out)))
    return 0


def cmd_list(args):
    if args == ["--json"]:
        rows = []
        for n, e in sorted(entries().items()):
            rows.append({"name": n, "label": _plain(e.get("label") or ""), "translator": bool(e.get("translator")),
                         "needs": e.get("needs"), "picks": bool(e.get("model_env") or e.get("engine_env")),
                         "available": not (e.get("needs") and not module_on(e["needs"]))})
        say("%s", Shown(json.dumps({"providers": rows})))
        return 0
    if args not in ([], ["--all"]):
        raise Usage(*([True] if args[:1] in HELP else []))
    good, hidden = entries(), 0
    for n, e in sorted(good.items()):
        off = bool(e.get("needs")) and not module_on(e["needs"])
        hidden += off
        if off and not args:
            continue
        say("  %-22s %s%s", name(n), label(e.get("label") or "-"), Shown("  (needs an optional module)" if off else ""))
    if hidden and not args:
        say("%s provider(s) hidden: they need an optional module (--all lists them)", num(hidden))
    return 0


def cmd_check(args):
    e, _, rc = pick(args, want_cmd=False)
    if e is None:
        return rc
    keys = sorted(provider_env(e))
    said = ""
    if e.get("engine_env"):
        said = ("; a translator of its own reads no key (an engine of yours on this machine, named in " +
                names([e["engine_env"]]) + " and read from your farm services table), sets the base URL, a token and the "
                "model, and gives the child only its allow-listed variables")
    elif e.get("model_env"):
        said = ("; a translator of its own reads " + names([e["key_name"]]) + " from the key store, takes the model named "
                "in " + names([e["model_env"]]) + " and gt-farm's blocked-provider list, sets the base URL, a token and "
                "the model, and gives the child only its allow-listed variables")
    elif e.get("translator"):
        said = ("; the translator (a daemon session when it is ours, else its own) reads the key from the key store, sets "
                "the base URL, a token for this provider and the models, and gives the child only its allow-listed "
                "variables")
    say("%s would set %s setting(s): %s; unset: %s%s", name(e["name"]), num(len(keys)), names(keys),
        names(unset_keys(e)), Shown(said))
    return 0


def cmd_run(args):
    e, command, rc = pick(args, want_cmd=True)
    if e is None:
        return rc
    command = command or ["claude"]
    try:
        e = resolve(e)                                   # the caller's model, the block list: or nothing starts
    except Refusal as r:
        say("refused: %s", reason(r.args[0]), err=True)
        return 1
    if e.get("translator") and refuse_settings(command):
        return 1
    if e.get("key_name") and ENV0.get(e["key_name"]):
        say("warning: %s is set in this shell; the translator does not use it (it reads the key store), and any process "
            "of yours can read it from this shell: unset it", names([e["key_name"]]), err=True)
    if os.name == "nt":                                  # native Windows has no exec that keeps the exit code
        return run_nt(e, command)
    if e.get("translator"):                              # the checked gt-ai-translator: a daemon session, or run
        argv, why = translator_argv(e, command)
        if argv is None:
            say("refused: %s", reason(why), err=True)
            return 1
        try:
            os.execve(argv[0], argv, child_env(e))       # the handoff pipe (run) is inheritable and stays open
        except ValueError:                               # a NUL in the command
            raise Usage()
        except OSError:
            say("cannot run node for the translator", err=True)
            return 126
    try:
        os.execvpe(command[0], command, child_env(e))
    except ValueError:                                   # an empty command, or one with a NUL in it
        raise Usage()
    except OSError as x:
        gone = isinstance(x, FileNotFoundError)          # ENOENT: no such command, or its #! interpreter is missing
        if gone and not (os.path.exists(command[0]) if os.sep in command[0] else
                         shutil.which(command[0], path=ENV0.get("PATH"))):
            say("command not found: %s", cmd_name(command[0]), err=True)
            return 127
        say("cannot run %s%s", cmd_name(command[0]), Shown(": interpreter missing" if gone else ""), err=True)
        return 126


if os.name == "nt":
    def find_nt(bare):
        """A bare command name on the child's PATH, as execvp finds one: never in the current folder (shutil.which
        looks there first on Windows), NAME as given if it has an extension, then NAME plus each PATHEXT one
        (claude.exe, or npm's claude.cmd). -> the path, or None."""
        exts = ([""] if os.path.splitext(bare)[1] else []) + [
            x for x in ENV0.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(os.pathsep) if x]
        for d in ENV0.get("PATH", "").split(os.pathsep):
            for x in exts if d else ():
                if os.path.isfile(os.path.join(d, bare + x)):
                    return os.path.join(d, bare + x)
        return None

    def run_nt(e, command):
        """cmd_run on native Windows. os.exec* there starts a new process and ends this one at once, so whoever
        started the picker would see its exit and lose the child's code; here the child runs, the picker waits and
        exits with its code. CreateProcess finds only NAME.exe, on the picker's PATH: a bare name is looked up first
        (find_nt). Same exits as on POSIX: 2 for an empty command or a NUL, 127 not found, 126 cannot run."""
        import subprocess
        if not command[0] or any("\0" in a for a in command):
            raise Usage()
        shown = cmd_name(command[0])
        found = None if os.path.dirname(command[0]) else find_nt(command[0])
        command = [found or command[0]] + command[1:]
        if e.get("translator"):                          # the checked translator, handed this interpreter by path
            command, why = translator_argv(e, command)
            if command is None:
                say("refused: %s", reason(why), err=True)
                return 1
        try:
            child = subprocess.Popen(command, env=child_env(e))
        except OSError as x:
            if isinstance(x, FileNotFoundError) and not os.path.exists(command[0]):
                say("command not found: %s", shown, err=True)
                return 127
            say("cannot run %s", shown, err=True)
            return 126
        while True:
            try:
                return child.wait()
            except KeyboardInterrupt:                    # Ctrl-C reaches the child too: its exit decides
                continue


COMMANDS = {"list": cmd_list, "models": cmd_models, "check": cmd_check, "run": cmd_run}


def main(argv=None):
    a = list(sys.argv[1:] if argv is None else argv)
    try:
        if a[:1] in HELP or not a or a[0] not in COMMANDS:
            raise Usage(*([True] if a[:1] in HELP else []))
        return COMMANDS[a[0]](a[1:])
    except Usage as u:
        say(HELP_TEXT if u.args else USAGE, err=not u.args)
        return 0 if u.args else 2
    except Internal as i:
        say("internal error: a built-in provider entry breaks a rule (%s)", name(i.args[0] if i.args else None),
            err=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
