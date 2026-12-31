"""Commit a prepared summary, physical target, generation and receipt atomically.

One publish body for both mutation stores (the state store and the authority
store validate their snapshot with their own refusal type, then land here), so
a rotation child carries the same conversation state whichever door committed
it: the title, goal/heartbeat/loop automation, the stored system prompt and
the model_config keys an agent/worker rotation child keeps (init keys, a live
``/yolo`` and the rejected-thinking fingerprints). Archive, watermark, fence
and receipt semantics are the shared publish body's, unchanged.
"""
import json
import uuid

from persistence.sqlite.state.mutation_prepared import validate_prepared

# The model_config keys a compression child inherits from its parent on the
# agent/worker path: the session-init keys the agent republishes
# (``_session_init_model_config``), the provider a model pick recorded, a
# persisted ``/yolo`` and the rejected-thinking ledger the retained tail still
# needs suppressed. Per-segment keys (usage anchors, prune rearm) stay behind,
# as they do there; conversation keys are carried by the publish body itself.
_CARRIED_MODEL_CONFIG_KEYS = (
    'max_iterations', 'reasoning_config', 'max_tokens', 'provider',
    'yolo_mode', '_anthropic_rejected_thinking', '_compression_count',
)


def _parent_carry(conn, target):
    """``(system_prompt, model_config)`` the rotation child inherits from *target*."""
    row = conn.execute(
        'SELECT COALESCE(sp.prompt, s.system_prompt) AS prompt, s.model_config '
        'FROM sessions s LEFT JOIN system_prompts sp ON sp.hash = s.system_prompt_hash '
        'WHERE s.id = ?', (target,)).fetchone()
    if row is None:
        return None, {}
    try:
        parent_config = json.loads(row['model_config'] or '{}')
    except (TypeError, ValueError):
        parent_config = {}
    if not isinstance(parent_config, dict):
        parent_config = {}
    carried = {key: parent_config[key] for key in _CARRIED_MODEL_CONFIG_KEYS if key in parent_config}
    return row['prompt'], carried


def _count_value(config):
    value = config.get('_compression_count')
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _bump_compression_count(conn, session_id):
    """One more committed compaction on *session_id*'s row, in this transaction.

    The mutation door summarises on a fresh, unbound compressor, so nothing else
    increments the durable count for it; doing it here keeps the count atomic
    with the commit (an exact retry never re-publishes, so it never re-counts).
    """
    row = conn.execute('SELECT model_config FROM sessions WHERE id = ?', (session_id,)).fetchone()
    if row is None:
        return
    try:
        config = json.loads(row['model_config'] or '{}')
    except (TypeError, ValueError):
        config = {}
    if not isinstance(config, dict):
        config = {}
    config['_compression_count'] = _count_value(config) + 1
    conn.execute('UPDATE sessions SET model_config = ? WHERE id = ?', (json.dumps(config), session_id))


def publish_compress(db, conn, session_id, snapshot, prepared):
    """Publish *prepared* against an already-validated *snapshot* in this transaction."""
    policy = snapshot['receipt']['policy']
    target = snapshot['target']
    from persistence.sqlite.state.worker_compression import (
        _migrate_worker_automation, archive_on_connection, publish_on_connection)
    # No worker/turn/compactor can be active: validate_prepared checks those
    # obligations on this exact connection. No separate legacy transaction runs.
    if prepared['in_place']:
        child = target
        archive_on_connection(db, conn, target, prepared['messages'])
        _bump_compression_count(conn, target)
        affected = {session_id, target}
    else:
        child = uuid.uuid4().hex
        system_prompt, carried = _parent_carry(conn, target)
        publish_on_connection(db, conn, parent_session_id=target, child_session_id=child,
            source=policy['source'], model=policy['model'], messages=prepared['messages'],
            model_config={**carried, '_compressed_from': target,
                          '_compression_count': _count_value(carried) + 1},
            system_prompt=system_prompt, cwd=policy['cwd'], require_compression_lease=False)
        # The conversation's name moves to the live segment, as an automatic
        # rotation's does. The physical target holds it; a name still on the
        # logical owner (an earlier segment) follows only into an untitled child.
        from persistence.sqlite.state.local import _title_follows_head
        _title_follows_head(conn, target, child)
        if session_id != target:
            _title_follows_head(conn, session_id, child)
        # Goal/heartbeat/loop state is keyed by the physical row with no lineage
        # walk, so it moves in this transaction, as the worker publish moves it.
        # The logical owner is only a fallback source: the target's own state wins.
        _migrate_worker_automation(db, conn, target, child)
        if session_id != target:
            _migrate_worker_automation(db, conn, session_id, child)
        affected = set()  # Rotation publication already advances the logical revision.
    conn.execute('UPDATE sessions SET runtime_generation=runtime_generation+1 WHERE id=?', (session_id,))
    generation = conn.execute('SELECT runtime_generation FROM sessions WHERE id=?', (session_id,)).fetchone()[0]
    return affected, {'target_session_id': child, 'previous_target_session_id': target,
                   'execution_generation': generation, 'message_count': len(prepared['messages']),
                   'summary': prepared.get('summary')}


def compress_in_transaction(db, conn, session_id, payload, prepared):
    snapshot = validate_prepared(db, conn, session_id, prepared)
    return publish_compress(db, conn, session_id, snapshot, prepared)
