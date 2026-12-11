"""Old module name -> current module name.

A key is added when a module moves and is never removed; when the target moves again, only its
value changes. Plain dicts and no imports, because a process from an older release reads this file.
"""

MOVES: dict[str, str] = {
    "thor_state_common": "persistence.sqlite.state.common",
    "thor_state_identity": "persistence.sqlite.state.identity",
    "thor_state_keys": "persistence.sqlite.state.keys",
    "thor_state_ids": "persistence.sqlite.state.ids",
    "thor_state_errors": "persistence.sqlite.state.errors",
    "tools.plugin_guard": "thor_cli.plugins_install_scan",
}
