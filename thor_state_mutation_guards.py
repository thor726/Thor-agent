"""``thor_state_mutation_guards`` moved to ``persistence.sqlite.state.mutation_guards``; this alias keeps the old name the same module object."""

import importlib as _importlib
import sys as _sys

_module = _importlib.import_module("persistence.sqlite.state.mutation_guards")
_sys.modules[__name__] = _module
globals().update({k: v for k, v in vars(_module).items() if not k.startswith("__")})
