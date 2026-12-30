#!/usr/bin/env python3
"""gt_claude.py: start `claude` the way setup recorded (gt 0.23.0). Standard library only.

    gt_claude.py [CLAUDE ARGS...]         start claude on the route setup recorded
    gt_claude.py --route                  say which route that is; start nothing

The route comes from LOCKED settings (they change only at a terminal, never from a Claude session):
  model_provider chatgpt|openai|gemini   claude runs through the gt-ai-translator, as gt_provider.py's translator
                                 entries do (chatgpt: your ChatGPT plan sign-in, no API key)
  main_model NAME                the model that provider starts on; empty: its own default. A name the provider does not
                                 serve is refused, never replaced. Ignored with any other model_provider
  model_provider local           claude runs through the translator on the farm engine of YOURS named in main_model
  model_proxy_url ADDRESS        claude starts with ANTHROPIC_BASE_URL set to ADDRESS (https, or loopback with a port)
  neither                        claude starts as it would anyway
The gt_provider.py picker itself reads no setting; this launcher is the one place a recorded answer is read, and it
only reads the three keys above. It writes nothing and passes no credential. A user name or password in the address is
refused. Exit: whatever claude returns | 1 refused | 2 usage | 127 claude not found.
"""
import json
import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
CONFIG = os.path.join(os.path.expanduser("~"), ".claude", "vault-config.json")
TRANSLATED = ("chatgpt", "openai", "gemini")
MODEL = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:/@-]{0,79}\Z")


def recorded():
    """-> (model_proxy_url, model_provider, main_model); main_model None when unset, else whatever the file holds."""
    try:
        with open(CONFIG, encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        d = {}
    d = d if isinstance(d, dict) else {}
    url, prov = d.get("model_proxy_url"), d.get("model_provider")
    want = d.get("main_model")
    return ((url.strip() if isinstance(url, str) else ""),
            (prov if prov in ("anthropic", "other", "local") + TRANSLATED else "anthropic"),
            None if want is None or want == "" else want)


def template(provider):
    """-> (default model or None, owns globs or None) from the shipped template of the translator module that is on;
    (None, None) when there is no such module or the file cannot be read: the translator then decides at start."""
    import gt_provider as P
    try:
        m = P.module_on("gt-ai-translator")
        with open(os.path.join(m["version_dir"], "templates", provider + ".json"), encoding="utf-8") as fh:
            llm = json.load(fh)["llm"]
        return (next((e["default"] for e in llm if "default" in e), None), [g for e in llm for g in e["owns"]])
    except Exception:                                        # noqa: BLE001 -- unknown, not wrong
        return None, None


def model_refusal(provider, want):
    """-> why `want` cannot be this provider's main model, else None."""
    if not isinstance(want, str) or not MODEL.match(want) or "claude" in want.lower() or "anthropic" in want.lower():
        return "main_model is not a model name: set it again with gt_settings.py set main_model (or none)"
    owns = template(provider)[1]
    if owns is not None and not any(re.match(r"\A%s\Z" % ".*".join(map(re.escape, g.split("*"))), want) for g in owns):
        return "main_model %s is not a model the %s provider serves: change it, or set it to none" % (want, provider)
    return None


def route():
    """-> (kind, detail): ("translator", "openai") | ("local", engine name) | ("gateway", url) | ("direct", "") |
    ("refused", why)"""
    url, prov, want = recorded()
    if prov in TRANSLATED:
        why = None if want is None else model_refusal(prov, want)
        return ("refused", why) if why else ("translator", prov)
    if prov == "local":                                  # never falls back to another route: no engine, no start
        if not isinstance(want, str) or not MODEL.match(want):
            return "refused", "model_provider is local: set main_model to the name of an engine in your farm services table"
        import gt_main_models
        engine, why = gt_main_models.local_engine(os.path.expanduser("~"), want)
        return ("refused", why) if engine is None else ("local", want)
    if prov == "other":
        return "refused", "model_provider is other: start through gt_provider.py list / run with the provider you want"
    if url and url.lower() != "none":
        import gt_provider as P
        if "@" in url.split("//", 1)[-1].split("/", 1)[0] or not P.url_ok(url):
            return "refused", "model_proxy_url must be https (or a loopback address with a port), with no user name or password"
        return "gateway", url
    return "direct", ""


_FORCE_SUBPROCESS = False


def _replace_process(program, args, env=None):
    if os.name == "nt" or _FORCE_SUBPROCESS:
        raise SystemExit(subprocess.call(args, env=env))
    os.execve(program, args, env if env is not None else os.environ)


def main(argv):
    if argv[:1] == ["--route"] and len(argv) == 1:
        kind, detail = route()
        if kind == "translator":
            model = recorded()[2] or template(detail)[0]
            detail += (" " + model) if model else ""
        print("%s%s" % (kind, (": " + detail) if detail else ""))
        return 0 if kind != "refused" else 1
    kind, detail = route()
    if kind == "refused":
        sys.stderr.write("refused: %s\n" % detail)
        return 1
    claude = shutil.which("claude")
    if not claude:
        sys.stderr.write("claude is not on the path\n")
        return 127
    if kind == "translator":
        want = recorded()[2]
        if want is not None:                             # a variable set for this one start wins over the setting
            os.environ.setdefault("GT_AI_%s_MODEL" % detail.upper(), want)
        _replace_process(sys.executable, [sys.executable, os.path.join(HERE, "gt_provider.py"), "run", "translator-" + detail, "--", claude] + argv, None)
    if kind == "local":                                  # the recorded engine wins over a shell variable
        os.environ["GT_AI_LOCAL_ENGINE"] = detail
        _replace_process(sys.executable, [sys.executable, os.path.join(HERE, "gt_provider.py"), "run", "translator-localengine", "--", claude] + argv, None)
    env = dict(os.environ)
    if kind == "gateway":
        env["ANTHROPIC_BASE_URL"] = detail
    _replace_process(claude, [claude] + argv, env)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
