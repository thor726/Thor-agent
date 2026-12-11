"""``thor_state_mutation_chat_pick`` moved to ``persistence.sqlite.state.mutation_chat_pick``; this alias keeps the old name the same module object."""

import importlib as _importlib
import sys as _sys

_module = _importlib.import_module("persistence.sqlite.state.mutation_chat_pick")
_sys.modules[__name__] = _module
globals().update({k: v for k, v in vars(_module).items() if not k.startswith("__")})
