"""``thor_state_runtime_workers`` moved to ``persistence.sqlite.state.runtime_workers``; this alias keeps the old name the same module object."""

import importlib as _importlib
import sys as _sys

_module = _importlib.import_module("persistence.sqlite.state.runtime_workers")
_sys.modules[__name__] = _module
globals().update({k: v for k, v in vars(_module).items() if not k.startswith("__")})
