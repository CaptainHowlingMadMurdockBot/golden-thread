"""Find the installed gt's scripts and load gt's own modules from there, at run time only.

gt-hermes owns no vault logic. The vault location (gt_paths), the Core rules (gt_paths), the write
queue and broker (gt_write_queue), the private-file writer (gt_private), the credential shapes
(gt_secret_shapes), the hidden-character rule (gt_accept_preview) and the settings (gt_settings)
are loaded from the gt that is installed, so a fix there is a fix here and nothing is vendored.

Search order, first hit wins (the same order gt-watch uses):
  1. $GT_CORE_SCRIPTS
  2. the newest gt beside this plugin: <plugins>/gt-hermes/<v>/scripts -> <plugins>/gt/<newest>/scripts,
     or in a source checkout <repo>/golden-thread-hermes/<v> -> <repo>/golden-thread/<newest>/scripts
  3. ~/.claude/golden-thread/hooks
  4. the newest gt in ~/.claude/plugins/cache/golden-thread-plugin/gt
Nothing found: the provider reports itself unavailable.

Loading is by FILE LOCATION under a private module name (`_gt_hermes_core_<name>`). gt's scripts
folder is never put first on the host's sys.path: it ships generic names (qrcodegen.py,
vault_init.py) that would shadow the host's own modules. It goes on the END of sys.path, only so
gt's modules can import each other, and is moved back there if one of them puts it first.

A same-named file earlier on sys.path cannot stand in for a gt module: gt's own `import gt_x`
statements are answered by a finder that serves a `gt_*` name from gt's folder before sys.path is
looked at (it touches only names starting `gt_`, so the host's own generic module names are never
affected), and a `gt_*` module already imported from anywhere else is refused, not trusted.
"""
import importlib.abc
import importlib.machinery
import importlib.util
import os
import re
import sys

PKG_DIR = os.path.dirname(os.path.abspath(__file__))
SCRIPTS_DIR = os.path.dirname(PKG_DIR)
MARKER = "gt_write_queue.py"
PRIVATE = "_gt_hermes_core_"
NAME = re.compile(r"^gt_[a-z0-9_]+$")


def _newest(root):
    try:
        vs = [d for d in os.listdir(root) if re.fullmatch(r"\d+\.\d+\.\d+", d)
              and os.path.isfile(os.path.join(root, d, "scripts", MARKER))]
    except OSError:
        return None
    if not vs:
        return None
    return os.path.join(root, max(vs, key=lambda s: tuple(int(x) for x in s.split("."))), "scripts")


def core_scripts():
    """-> the installed gt's scripts folder, or None."""
    env = os.environ.get("GT_CORE_SCRIPTS")
    if env and os.path.isfile(os.path.join(env, MARKER)):
        return env
    plugins = os.path.dirname(os.path.dirname(os.path.dirname(SCRIPTS_DIR)))
    for cand in (_newest(os.path.join(plugins, "gt")), _newest(os.path.join(plugins, "golden-thread"))):
        if cand:
            return cand
    hooks = os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "hooks")
    if os.path.isfile(os.path.join(hooks, MARKER)):
        return hooks
    return _newest(os.path.join(os.path.expanduser("~"), ".claude", "plugins", "cache",
                                "golden-thread-plugin", "gt"))


class CoreMissing(RuntimeError):
    pass


class _GtFinder(importlib.abc.MetaPathFinder):
    """Serves `gt_*` module names from ONE gt folder (the one load() used, fixed at creation, so a
    later change of GT_CORE_SCRIPTS or an upgrade beside the plugin cannot move it), ahead of
    everything on sys.path. It is removed by remove_finder() (the provider's shutdown).
    A host module whose name is also a file in gt's folder is answered by gt's file: the host's
    module of that name would be a different thing from what gt expects. Names gt's folder does not
    hold, and every name not starting `gt_`, are never touched."""
    _gt_hermes_finder = True

    def __init__(self, where):
        self.where = where

    def find_spec(self, name, path=None, target=None):
        if path is not None or not NAME.match(name):
            return None
        file = os.path.join(self.where, name + ".py")
        if not os.path.isfile(file):
            return None
        return importlib.util.spec_from_file_location(name, file)


def _install_finder(where):
    remove_finder()
    sys.meta_path.insert(0, _GtFinder(where))


def remove_finder():
    """Take this module's finder out of sys.meta_path (idempotent)."""
    sys.meta_path[:] = [f for f in sys.meta_path if not getattr(f, "_gt_hermes_finder", False)]


def _same_folder(file, where):
    try:
        return os.path.realpath(os.path.dirname(os.path.abspath(file))) == os.path.realpath(where)
    except (OSError, TypeError):
        return False


def _check_plain_names(where):
    """Refuse when a `gt_*` module that gt's folder holds is already imported from somewhere else."""
    try:
        names = [f[:-3] for f in os.listdir(where) if f.endswith(".py") and NAME.match(f[:-3])]
    except OSError:
        return
    for name in names:
        mod = sys.modules.get(name)
        if mod is not None and not _same_folder(getattr(mod, "__file__", None) or "", where):
            raise CoreMissing("%s is already imported from somewhere other than gt's own folder; "
                              "refusing to run gt on top of it" % name)


def _keep_last(where):
    """gt's folder (both spellings) on the END of sys.path, nowhere else."""
    spellings = {where, os.path.realpath(where)}
    sys.path[:] = [p for p in sys.path if p not in spellings] + sorted(spellings)


def load(name):
    """Load gt's module `name` from the installed gt. Raises CoreMissing when there is none."""
    if not NAME.match(name):
        raise CoreMissing("not a gt module name: %r" % name)
    where = core_scripts()
    if not where or not os.path.isfile(os.path.join(where, name + ".py")):
        raise CoreMissing("no installed gt found with %s (set GT_CORE_SCRIPTS or install gt)" % name)
    key = PRIVATE + name
    mod = sys.modules.get(key)
    if mod is not None and os.path.dirname(os.path.abspath(getattr(mod, "__file__", ""))) \
            == os.path.abspath(where):
        if not any(getattr(f, "_gt_hermes_finder", False) for f in sys.meta_path):
            _install_finder(where)           # back after a shutdown()
        return mod
    _check_plain_names(where)
    _install_finder(where)
    _keep_last(where)
    spec = importlib.util.spec_from_file_location(key, os.path.join(where, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[key] = mod
    try:
        spec.loader.exec_module(mod)
    except BaseException:
        sys.modules.pop(key, None)
        raise
    finally:
        _keep_last(where)
    try:
        _check_plain_names(where)
    except CoreMissing:
        sys.modules.pop(key, None)
        raise
    return mod


def try_load(name):
    try:
        return load(name)
    except Exception:                                   # noqa: BLE001  a missing optional piece
        return None
