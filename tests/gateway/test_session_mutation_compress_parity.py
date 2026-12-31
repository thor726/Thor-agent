"""Mutation compress parity with the agent/worker rotation and memory doors.

A rotation child committed by ``session.mutate(compress)`` carries the title,
goal/heartbeat/loop automation, system prompt and model_config (init keys,
yolo, rejected-thinking) an agent/worker rotation child keeps; a cold session
loads its memory provider for the pre-compress checkpoint (and preview stays
read-only while ``checkpoint_required`` is armed); the post-boundary memory
notification is ``on_session_switch(reason="compression")``, not a session end.
"""
import json
from types import SimpleNamespace

import pytest

from agent.memory_provider import PRE_COMPRESS_CHECKPOINT_API_VERSION, MemoryProvider
from gateway.session_authority import SessionAuthority
from gateway.session_controls import AuthorityConnection
from gateway.session_local import create_local_session
from persistence.sqlite.state import runtime as rt


class CheckpointProvider(MemoryProvider):
    pre_compress_checkpoint_api_version = PRE_COMPRESS_CHECKPOINT_API_VERSION

    def __init__(self, events):
        self.events = events

    @property
    def name(self):
        return 'parity-checkpoint'

    def is_available(self):
        return True

    def initialize(self, session_id, **kwargs):
        self.events.append(('initialize', session_id))

    def get_tool_schemas(self):
        return []

    def on_pre_compress(self, messages, *, require_checkpoint=False, **kwargs):
        self.events.append(('pre_compress', require_checkpoint, [m['content'] for m in messages]))
        return 'PROVIDER_INSIGHT'

    def on_session_switch(self, new_session_id, *, parent_session_id='', reset=False, **kwargs):
        self.events.append(('switch', new_session_id, parent_session_id, reset, kwargs.get('reason')))

    def on_session_end(self, messages):
        self.events.append(('end',))

    def shutdown(self):
        self.events.append(('shutdown',))


def _harness(tmp_path, monkeypatch, config, *, resident=None, evicted=None):
    from gateway import run
    from gateway.config import GatewayConfig
    from gateway.session import SessionStore
    from agent.context_compressor import ContextCompressor

    monkeypatch.setattr(run, '_load_gateway_config',
                        lambda *a, **k: json.loads(json.dumps(config)))
    store = SessionStore(tmp_path / 'sessions', GatewayConfig())
    db = store._db
    epoch = rt.begin_runtime_epoch(db, instance_id='owner')
    summarized = []

    def compress(self, messages, **kw):
        summarized.append(kw.get('memory_context'))
        return [{'role': 'user', 'content': 'summary', '_compressed_summary': True}]

    monkeypatch.setattr(ContextCompressor, '__init__', lambda self, *a, **k: None)
    monkeypatch.setattr(ContextCompressor, 'compress', compress)
    evicted = evicted if evicted is not None else {'plain': [], 'boundary': []}
    runner = SimpleNamespace(
        session_store=store, _session_db=db, adapters={}, _draining=False,
        _evict_cached_agent=lambda route: evicted['plain'].append(route),
        _evict_cached_agent_at_boundary=lambda route: evicted['boundary'].append(route),
        _cached_agent_for=lambda route: resident,
        _resolve_session_agent_runtime=lambda **k: ('frozen', {}))
    authority = SessionAuthority(runner, profile_id=str(tmp_path), instance_id='owner', db=db, epoch=epoch)
    owner = AuthorityConnection(authority, object(), {'user_id': 'human'})
    ref = create_local_session(authority, owner.actor, dict(
        request_id='parity', source='cli', cwd=str(tmp_path), model='frozen', toolsets=[]))
    for i in range(4):
        db.append_message(ref.session_id, 'user', f'question {i}')
        db.append_message(ref.session_id, 'assistant', f'answer {i}')
    return authority, owner, ref, db, summarized, evicted


async def _mutate(owner, ref, db, payload, request_id='compress'):
    before = db.get_session(ref.session_id)
    return await owner.dispatch({'id': 1, 'method': 'session.mutate', 'params': {
        'session_id': ref.session_id, 'request_id': request_id,
        'expected_revision': before['runtime_revision'],
        'expected_generation': before['runtime_generation'],
        'operation': 'compress', 'payload': payload}})


@pytest.mark.asyncio
async def test_rotation_child_carries_conversation_state_and_checkpoint_provider(tmp_path, monkeypatch):
    from thor_cli.goals import GoalState
    from thor_cli.heartbeat import HeartbeatState
    from thor_cli.loops import LoopState

    events = []
    provider = CheckpointProvider(events)
    loads = []
    monkeypatch.setattr('agent.agent_init_memory_provider.resolve_memory_provider',
                        lambda name, say=None: loads.append(name) or provider)
    config = {'compression': {'in_place': False, 'checkpoint_required': 'yes'},
              'memory': {'provider': 'parity-checkpoint'}}
    _authority, owner, ref, db, summarized, evicted = _harness(tmp_path, monkeypatch, config)
    sid = ref.session_id
    try:
        db.set_session_title(sid, 'Parity title')
        db.update_system_prompt(sid, 'SYSTEM PROMPT PARITY')
        db.patch_session_model_config(sid, {
            'max_iterations': 42, 'reasoning_config': {'effort': 'high'}, 'max_tokens': 1234,
            'provider': 'frozen-provider', 'yolo_mode': True,
            '_anthropic_rejected_thinking': ['fingerprint-1'], '_usage_anchor': {'tokens': 9},
            '_compression_count': 2})
        db.set_meta(f'goal:{sid}', GoalState(goal='ship it').to_json())
        db.set_meta(f'heartbeat:{sid}', HeartbeatState(prompt='ping', interval_seconds=60).to_json())
        db.set_meta(f'loop:{sid}', LoopState(prompt='tick').to_json())

        reply = await _mutate(owner, ref, db, {})
        result = reply.get('result') or {}
        child = result.get('target_session_id')
        assert child and child != sid, reply
        assert result['previous_target_session_id'] == sid

        row = db.get_session(child)
        assert row['parent_session_id'] == sid
        assert row['title'] == 'Parity title'
        assert db.get_session(sid)['title'] is None
        assert row['system_prompt'] == 'SYSTEM PROMPT PARITY'
        model_config = json.loads(row['model_config'])
        assert model_config['_compressed_from'] == sid
        assert model_config['max_iterations'] == 42
        assert model_config['reasoning_config'] == {'effort': 'high'}
        assert model_config['max_tokens'] == 1234
        assert model_config['provider'] == 'frozen-provider'
        assert model_config['yolo_mode'] is True
        assert model_config['_anthropic_rejected_thinking'] == ['fingerprint-1']
        assert '_usage_anchor' not in model_config  # per-segment state stays behind
        # Conversation-cumulative count: carried from the parent, plus this boundary.
        assert model_config['_compression_count'] == 3
        assert db.get_session(sid)['end_reason'] == 'compression'

        for family, state_type, field, value in (
                ('goal', GoalState, 'goal', 'ship it'),
                ('heartbeat', HeartbeatState, 'prompt', 'ping'),
                ('loop', LoopState, 'prompt', 'tick')):
            moved = state_type.from_json(db.get_meta(f'{family}:{child}'))
            assert getattr(moved, field) == value and moved.status == 'active'
            assert state_type.from_json(db.get_meta(f'{family}:{sid}')).status == 'cleared'

        # Cold session: the provider was loaded, checkpointed with the gate armed,
        # switched at the boundary and shut down; never session-ended.
        assert loads == ['parity-checkpoint']
        assert summarized and 'PROVIDER_INSIGHT' in summarized[0]
        assert events[0] == ('initialize', sid)
        assert events[1][0] == 'pre_compress' and events[1][1] is True
        assert events[1][2][0] == 'question 0'
        assert ('switch', child, sid, False, 'compression') in events
        assert ('end',) not in events
        assert events[-1] == ('shutdown',)
        assert evicted['boundary'] == [] and len(evicted['plain']) == 1
    finally:
        await owner.close()


@pytest.mark.asyncio
async def test_preview_allowed_under_checkpoint_required_without_loading_provider(tmp_path, monkeypatch):
    loads = []
    monkeypatch.setattr('agent.agent_init_memory_provider.resolve_memory_provider',
                        lambda name, say=None: loads.append(name))
    config = {'compression': {'checkpoint_required': 'yes'}, 'memory': {'provider': 'parity-checkpoint'}}
    _authority, owner, ref, db, summarized, _evicted = _harness(tmp_path, monkeypatch, config)
    try:
        before = db.get_session(ref.session_id)
        reply = await _mutate(owner, ref, db, {'preview': True}, request_id='preview')
        assert reply.get('result', {}).get('status') == 'preview', reply
        assert loads == [] and summarized == []
        after = db.get_session(ref.session_id)
        assert (after['runtime_revision'], after['runtime_generation']) == (
            before['runtime_revision'], before['runtime_generation'])
        assert not db.list_meta_prefix('gateway.mutation.v1.')
    finally:
        await owner.close()


@pytest.mark.asyncio
async def test_checkpoint_refusal_is_uniform_when_provider_cannot_load(tmp_path, monkeypatch):
    monkeypatch.setattr('agent.agent_init_memory_provider.resolve_memory_provider',
                        lambda name, say=None: None)
    config = {'compression': {'checkpoint_required': 'yes'}, 'memory': {'provider': 'parity-checkpoint'}}
    _authority, owner, ref, db, summarized, _evicted = _harness(tmp_path, monkeypatch, config)
    try:
        before = db.get_session(ref.session_id)
        reply = await _mutate(owner, ref, db, {})
        error = reply.get('error') or {}
        assert error.get('message') == 'compression_checkpoint_required', reply
        assert 'BLOCKED_MISSING_PREREQUISITE' in ((error.get('data') or {}).get('detail') or ''), reply
        assert 'checkpoint API v' in ((error.get('data') or {}).get('detail') or ''), reply
        assert summarized == [], 'a refused checkpoint still summarized'
        after = db.get_session(ref.session_id)
        assert (after['runtime_revision'], after['runtime_generation']) == (
            before['runtime_revision'], before['runtime_generation'])
        assert not db.list_meta_prefix('gateway.mutation.v1.')
    finally:
        await owner.close()


@pytest.mark.asyncio
async def test_resident_memory_switches_at_boundary_without_session_end(tmp_path, monkeypatch):
    events = []

    class Manager:
        def on_pre_compress(self, messages, **kwargs):
            events.append(('pre_compress', [m['content'] for m in messages]))
            return 'RESIDENT_INSIGHT'

        def on_session_switch(self, new_session_id, *, parent_session_id='', reset=False, **kwargs):
            events.append(('switch', new_session_id, parent_session_id, reset, kwargs.get('reason')))

        def on_session_end(self, messages):
            events.append(('end',))

    loads = []
    monkeypatch.setattr('agent.agent_init_memory_provider.resolve_memory_provider',
                        lambda name, say=None: loads.append(name))
    resident = SimpleNamespace(_memory_manager=Manager())
    config = {'compression': {'in_place': False}, 'memory': {'provider': 'parity-checkpoint'}}
    _authority, owner, ref, db, summarized, evicted = _harness(
        tmp_path, monkeypatch, config, resident=resident)
    try:
        reply = await _mutate(owner, ref, db, {})
        result = reply.get('result') or {}
        child = result.get('target_session_id')
        assert child and child != ref.session_id, reply
        assert loads == [], 'a resident manager was replaced by a fresh provider load'
        assert summarized and 'RESIDENT_INSIGHT' in summarized[0]
        assert events[0][0] == 'pre_compress'
        assert ('switch', child, ref.session_id, False, 'compression') in events
        assert ('end',) not in events
        assert evicted['boundary'] == [] and len(evicted['plain']) == 1
    finally:
        await owner.close()
