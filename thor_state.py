"""Deprecated alias: ``thor_state`` moved to ``persistence.sqlite.state.session_db``.

Kept for plugins and older processes that still import the old name; the
alias is the same module object, so patching either name patches both.
New code imports ``persistence.sqlite.state.session_db`` (or, better, the
repository surface from ``persistence_assembly``).
"""

import importlib as _importlib
import sys as _sys
import warnings as _warnings

_warnings.warn(
    "thor_state is deprecated; import persistence.sqlite.state.session_db instead",
    DeprecationWarning, stacklevel=2)
_module = _importlib.import_module("persistence.sqlite.state.session_db")
_sys.modules[__name__] = _module
globals().update({k: v for k, v in vars(_module).items() if not k.startswith("__")})
