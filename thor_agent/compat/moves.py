"""Old module name -> current module name.

A key is added when a module moves and is never removed; when the target moves again, only its
value changes. Plain dicts and no imports, because a process from an older release reads this file.
"""

MOVES: dict[str, str] = {
    "thor_state_legacy_refusal": "persistence.sqlite.state.legacy_refusal",
    "thor_state_holders": "persistence.sqlite.state.holders",
    "thor_state_health": "persistence.sqlite.state.health",
    "thor_state_guard": "persistence.sqlite.state.guard",
    "thor_state_gateway": "persistence.sqlite.state.gateway",
    "thor_state_fts": "persistence.sqlite.state.fts",
    "thor_state_detached_results": "persistence.sqlite.state.detached_results",
    "thor_state_delegate_children": "persistence.sqlite.state.delegate_children",
    "thor_state_dbfile": "persistence.sqlite.state.dbfile",
    "thor_state_coverage": "persistence.sqlite.state.coverage",
    "thor_state_compression": "persistence.sqlite.state.compression",
    "thor_state_compaction_display": "persistence.sqlite.state.compaction_display",
    "thor_state_api_content": "persistence.sqlite.state.api_content",
    "thor_state_common": "persistence.sqlite.state.common",
    "thor_state_identity": "persistence.sqlite.state.identity",
    "thor_state_keys": "persistence.sqlite.state.keys",
    "thor_state_ids": "persistence.sqlite.state.ids",
    "thor_state_errors": "persistence.sqlite.state.errors",
    "tools.plugin_guard": "thor_cli.plugins_install_scan",
}
