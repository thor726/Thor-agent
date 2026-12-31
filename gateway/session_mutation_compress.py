"""Summary preparation has no canonical store; publication owns the only write."""
import asyncio
import json
import logging
from pathlib import Path
from types import SimpleNamespace

from persistence.sqlite.state.runtime import RuntimeStoreError

logger = logging.getLogger(__name__)


def compress_request(payload):
    """``session.mutate(compress)`` payload → the shared ``CompressRequest``.

    A ``focus``-only payload is the raw ``/compress`` argument string (Ink/Desktop send it that
    way, like ``session.compress`` always has), so it goes through the parser every native surface
    uses: ``--preview`` stays read-only and ``here [N]`` stays a boundary instead of becoming a
    focus topic. ``--aggressive`` has no canonical implementation and is refused before any write.
    """
    from agent.conversation_compression_manual import CompressRequest, parse_compress_args
    if set(payload) <= {'focus'}:
        request = parse_compress_args(payload.get('focus', ''))
    else:
        request = CompressRequest(preview=payload.get('preview', False), partial=payload.get('partial', False),
                                  keep_last=payload.get('keep_last', 2), focus_topic=payload.get('focus'))
    if request.aggressive:
        raise RuntimeStoreError('unsupported_compress_options')
    return request


async def prepare_compress(authority, live, payload, prepared):
    from gateway.session_policy import restore_policy, policy_scope
    from agent.context_compressor import ContextCompressor
    from agent.agent_init import _parse_config_int
    from agent.model_metadata import estimate_request_tokens_rough
    from thor_cli.partial_compress import (
        rejoin_compressed_head_and_tail, split_history_for_partial_compress, summarize_compress_preview)
    from utils import is_truthy_value
    request = compress_request(payload)
    snapshot = prepared['snapshot']
    policy = restore_policy(snapshot['receipt']['policy'])
    config = policy.config(authority)
    options = config.get('compression') or {}
    if not isinstance(options, dict):
        options = {}
    # Parsed like agent init and the hygiene/slash doors, so a truthy non-bool
    # (``checkpoint_required: "yes"``) arms the same fail-closed gate everywhere.
    checkpoint_required = is_truthy_value(options.get('checkpoint_required'), default=False)
    history = authority.db.get_messages_as_conversation(snapshot['target'])
    messages = [m for m in history if m.get('role') in {'user', 'assistant', 'tool'}]
    head, tail = messages, []
    if request.partial:
        head, tail = split_history_for_partial_compress(messages, request.keep_last)
        if not tail:  # degenerate split: nothing to keep verbatim → full compression
            head = messages
    if request.preview:
        # Read-only: the report is the whole result; the caller commits nothing.
        # A preview takes no checkpoint and loads no provider, so it stays allowed
        # while checkpoint_required is armed, before any runtime is resolved.
        report = summarize_compress_preview(messages, request.partial, request.keep_last, request.focus_topic,
                                            estimate_request_tokens_rough(messages))
        return {'status': 'preview', 'lines': report['lines'], 'head_count': report['head_count'],
                'tail_count': report['tail_count'], 'message_count': report['total']}
    model, runtime = authority.runner._resolve_session_agent_runtime(source=live.source, session_key=live.route)
    if runtime.get('api_mode') == 'codex_app_server':
        if checkpoint_required:
            raise _checkpoint_refusal(
                'compression.checkpoint_required is incompatible with the codex_app_server API mode: '
                'the codex agent compacts its own thread without a truthful pre-compression transcript '
                'boundary, so a required pre-compress checkpoint cannot be guaranteed. Disable '
                'compression.checkpoint_required or use a non-app-server API mode.')
        raise RuntimeStoreError('runtime_coordination_required')
    # The session's resident agent owns its memory providers; give them the same
    # pre-compress turn the in-process compressor does. A cold session (no resident
    # agent, or a managed worker that runs out of process) loads the configured
    # provider for this boundary instead, like the hygiene/slash doors load one so
    # a required checkpoint can actually be taken rather than refused outright.
    cached_agent = getattr(authority.runner, '_cached_agent_for', None)
    resident = cached_agent(live.route) if callable(cached_agent) else None

    def summarize():
        from gateway.run import _profile_runtime_scope
        # The owning profile's scope, as a turn runs: a memory provider loaded
        # here binds to that home, and its hooks refuse any other caller profile.
        with _profile_runtime_scope(Path(authority.profile_id)), policy_scope(policy, authority=authority):
            from agent.conversation_compression import _pre_compress_memory_context
            from agent.conversation_compression_checkpoint import CompressionCheckpointUnavailable
            memory_owner = _memory_owner(authority, policy, config, live, resident, snapshot['target'])
            try:
                try:
                    memory_context = _pre_compress_memory_context(memory_owner.holder, head, checkpoint_required)
                except CompressionCheckpointUnavailable as exc:
                    # One refusal copy at every gateway door: the checkpoint gate's
                    # own blocked text, under the mutation wire reason.
                    raise _checkpoint_refusal(str(exc)) from exc
                engine = _plugin_engine(authority, policy, config, model, runtime, resident, snapshot['target'])
                if engine is not None:
                    try:
                        return _engine_compress(engine, head, tail, messages, request, memory_context), engine, memory_owner
                    except BaseException:
                        if resident is None:
                            _end_engine(engine, snapshot['target'], messages)
                        raise
                compressor = ContextCompressor(model, base_url=runtime.get('base_url') or '',
                api_key=runtime.get('api_key') or '', provider=runtime.get('provider') or '',
                    api_mode=runtime.get('api_mode') or '', quiet_mode=True, abort_on_summary_failure=True,
                    protect_first_n=options.get('protect_first_n', 3), protect_last_n=options.get('protect_last_n', 20),
                    min_tail_user_messages=max(1, _parse_config_int(options.get('min_tail_user_messages', 1), 1)),
                    custom_providers=config.get('custom_providers'))
                compressed = compressor.compress(json.loads(json.dumps(head)), force=True,
                                                   focus_topic=request.focus_topic, memory_context=memory_context)
                if not any(m.get('_compressed_summary') for m in compressed):
                    return None, compressor, memory_owner
                return rejoin_compressed_head_and_tail(compressed, tail), compressor, memory_owner
            except BaseException:
                # A provider loaded for this boundary alone does not outlive a
                # failed preparation; the resident agent's manager is untouched.
                if memory_owner.owned:
                    _shutdown_memory(memory_owner.manager)
                raise
    compressed, compressor, memory_owner = await asyncio.to_thread(summarize)
    # The same report every native /compress prints ("Compressed: N → M messages").
    from agent.manual_compression_feedback import summarize_manual_compression
    if compressed is None:
        if memory_owner.owned:
            await asyncio.to_thread(_shutdown_memory, memory_owner.manager)
        if resident is None and not isinstance(compressor, ContextCompressor):
            await asyncio.to_thread(_end_engine, compressor, snapshot['target'], messages)
        # Nothing removable (a short session keeps every message): main's read-only
        # "No changes from compression" report, estimated like main's (system prompt + tools).
        row = None if resident is not None else authority.db.get_session(snapshot['target'])  # resident: row unused
        tokens = _request_tokens(resident, messages, row)
        return {'status': 'noop', 'summary': summarize_manual_compression(
            messages, messages, tokens, tokens, compression_state=compressor)}
    summary = summarize_manual_compression(messages, compressed, estimate_request_tokens_rough(messages),
                                           estimate_request_tokens_rough(compressed), compression_state=compressor)
    from agent.model_metadata import estimate_messages_tokens_rough
    hook = None if policy.safe_mode else {  # same rough basis as the agent path's compaction record
        'before_tokens': estimate_messages_tokens_rough(messages),
        'after_tokens': estimate_messages_tokens_rough(compressed), 'messages_removed': len(messages) - len(compressed)}
    # The committed boundary is announced to the engine that compressed (``on_session_start``
    # with boundary_reason="compression"), as the agent path does after its own commit.
    engine_owner = SimpleNamespace(context_compressor=compressor, platform=_platform(live.source),
                                   _gateway_session_key=live.route,
                                   owned=resident is None and not isinstance(compressor, ContextCompressor))
    return dict(prepared, messages=compressed, summary=summary, post_compaction=hook, engine_owner=engine_owner,
                memory_owner=memory_owner,
                in_place=is_truthy_value(options.get('in_place'), default=True))

def _checkpoint_refusal(detail):
    """The uniform checkpoint refusal: the gate's blocked copy under the wire reason."""
    return RuntimeStoreError('compression_checkpoint_required', detail=detail)


def _memory_owner(authority, policy, config, live, resident, target):
    """Who answers ``on_pre_compress`` / ``on_session_switch`` for this boundary.

    A resident agent's manager is borrowed (``owned=False``: eviction releases it,
    this path never shuts it down). A cold session loads the configured provider
    the way agent init does, bound to the physical target, and owns it: the caller
    shuts it down after the boundary switch, a no-op, or a failed preparation.
    Safe/ignore-rules sessions load nothing, as their turns run without a provider;
    a core/no provider also loads nothing, and the checkpoint gate then refuses
    with its uniform copy instead of compacting uncheckpointed.
    """
    if resident is not None:
        return SimpleNamespace(holder=resident, manager=getattr(resident, '_memory_manager', None), owned=False)
    manager = _load_memory_manager(authority, policy, config, live, target)
    holder = SimpleNamespace(_memory_manager=manager, _persist_disabled=False,
                             _session_db=authority.db, session_id=target)
    return SimpleNamespace(holder=holder, manager=manager, owned=manager is not None)


def _load_memory_manager(authority, policy, config, live, target):
    """The configured external memory provider, initialized for *target*, or None."""
    if policy.safe_mode or policy.ignore_rules:
        return None
    try:
        from agent.agent_init_memory_provider import resolve_memory_provider
        from agent.memory_manager import MemoryManager
        from agent.memory_provider import is_core_memory_provider
        from tools.memory_tool import get_builtin_memory_config
        name = get_builtin_memory_config(config).get('provider', '')
        if is_core_memory_provider(name):
            return None
        provider = resolve_memory_provider(name)
        if provider is None:
            return None
        manager = MemoryManager()
        manager.add_provider(provider)
        if not manager.providers or not manager.initialize_for_agent(
                **_memory_init_kwargs(authority, policy, live, target)):
            _shutdown_memory(manager)
            return None
        return manager
    except Exception:  # health: allow BLE001 -- agent init's contract: a broken provider must not break the session
        logger.warning('memory provider load for mutation compress failed', exc_info=True)
        return None


def _memory_init_kwargs(authority, policy, live, target):
    """``MemoryProvider.initialize`` kwargs for a cold boundary, mirroring agent init's."""
    platform = _platform(live.source)
    kwargs = {
        'session_id': target,
        'platform': platform,
        # The authority's profile home is the provider's bound home, matching
        # the scope the boundary hooks run under, never the ambient process home.
        'thor_home': str(authority.profile_id),
        'agent_context': platform if platform in ('cron', 'subagent') else 'primary',
        'gateway_session_key': live.route,
        'cwd': policy.cwd,
    }
    source = live.source
    for field in ('user_id', 'user_id_alt', 'user_name', 'chat_id', 'chat_name', 'chat_type', 'thread_id'):
        value = getattr(source, field, None)
        if value:
            kwargs[field] = value
    try:
        row = authority.db.get_session(target) or {}
        count = int(row.get('message_count') or 0)
        kwargs['message_count'] = count
        kwargs['resumed'] = count > 0
        if row.get('title'):
            kwargs['session_title'] = row['title']
            if row.get('title_source'):
                kwargs['session_title_source'] = row['title_source']
    except Exception:  # health: allow BLE001 -- title/count are provider hints, never a gate
        logger.debug('memory provider init hints unavailable', exc_info=True)
    try:
        from thor_cli.profiles import get_active_profile_name
        kwargs['agent_identity'] = get_active_profile_name()
        kwargs['agent_workspace'] = 'thor'
    except Exception:  # health: allow BLE001 -- profile identity is a provider hint
        logger.debug('memory provider profile identity unavailable', exc_info=True)
    return kwargs


def _shutdown_memory(manager):
    try:
        manager.shutdown_all()
    except Exception:  # health: allow BLE001 -- releasing a one-off provider must not fail /compress
        logger.warning('memory provider shutdown failed', exc_info=True)



def _engine_compress(engine, head, tail, messages, request, memory_context):
    """One forced ``compress()`` on a plugin engine; None when it changed nothing or would grow the
    conversation (the agent path refuses a growing result the same way)."""
    from agent.conversation_compression import _supported_compression_kwargs
    from agent.model_metadata import estimate_messages_tokens_rough, estimate_request_tokens_rough
    from thor_cli.partial_compress import rejoin_compressed_head_and_tail
    engine._last_compress_refused_would_grow = False
    compressed = engine.compress(json.loads(json.dumps(head)), **_supported_compression_kwargs(
        engine.compress, current_tokens=estimate_request_tokens_rough(head),
        focus_topic=request.focus_topic, force=True, memory_context=memory_context))
    if compressed == head:
        return None
    compressed = rejoin_compressed_head_and_tail(compressed, tail)
    if estimate_messages_tokens_rough(compressed) > estimate_messages_tokens_rough(messages):
        engine._last_compress_refused_would_grow = True  # read by the /compress report
        return None
    return compressed


def _end_engine(engine, session_id, messages):
    try:
        engine.on_session_end(session_id, messages)
    except Exception:  # health: allow BLE001 -- releasing a one-off engine must not fail /compress
        logger.warning('context engine on_session_end failed', exc_info=True)


def _configured_context_length(config, model, provider, base_url, custom_providers):
    """The configured window agent init hands a plugin engine: ``model.context_length`` when it
    describes this runtime, else the matching custom provider's entry."""
    from agent.agent_init import _scope_context_length_to_default_runtime
    from thor_cli.config import get_custom_provider_context_length
    model_cfg = config.get('model') if isinstance(config.get('model'), dict) else {}
    try:
        configured = int(model_cfg['context_length']) if model_cfg.get('context_length') is not None else None
    except (TypeError, ValueError):
        configured = None
    if configured is not None:
        route = SimpleNamespace(model=model, provider=provider, base_url=base_url)
        configured = _scope_context_length_to_default_runtime(
            route, config, model_cfg, custom_providers, configured, base_url)
    if configured is None and custom_providers:
        configured = get_custom_provider_context_length(
            model=model, base_url=base_url, custom_providers=custom_providers)
    return int(configured) if configured else None


def _plugin_engine(authority, policy, config, model, runtime, resident, target):
    """The session's configured plugin context engine, or None for the built-in compressor.

    A resident agent's engine is the one bound to this session. A cold or managed-worker session
    gets the engine its frozen policy names, selected and bound the way agent init does, so a
    plugin engine compresses its own history instead of having it rewritten underneath it."""
    from agent.context_compressor import ContextCompressor
    if resident is not None:
        engine = getattr(resident, 'context_compressor', None)
        return None if engine is None or isinstance(engine, ContextCompressor) else engine
    if policy.safe_mode:
        return None
    from agent.agent_init import _select_context_engine
    engine = _select_context_engine(config)
    if engine is None:
        return None
    from agent.model_metadata import get_model_context_length
    thresholds = (config.get('compression') or {}).get('model_thresholds')
    if isinstance(thresholds, dict) and thresholds:  # before update_model, like agent init
        engine.model_thresholds = {str(k): float(v) for k, v in thresholds.items()}
    from thor_cli.config import get_compatible_custom_providers
    base_url, api_key = runtime.get('base_url') or '', runtime.get('api_key') or ''
    provider = runtime.get('provider') or ''
    providers = get_compatible_custom_providers(config)
    context_length = get_model_context_length(
        model, base_url=base_url, api_key=api_key, provider=provider, custom_providers=providers,
        config_context_length=_configured_context_length(config, model, provider, base_url, providers))
    engine.update_model(model=model, context_length=context_length, base_url=base_url, api_key=api_key,
                        provider=provider, api_mode=runtime.get('api_mode') or '')
    bind = getattr(engine, 'bind_session_state', None)
    if callable(bind):
        bind(session_db=authority.db, session_id=target)
    return engine


def _platform(source):
    platform = getattr(source, 'platform', None)
    return getattr(platform, 'value', platform) or 'cli'


async def finish_compress_boundary(authority, prepared, result):
    """After the receipt transaction: a committed ``/compress`` (``result``) gets the agent path's
    post-commit notifications, the engine's compression boundary plus the memory providers'
    ``on_session_switch(reason="compression")`` (the conversation continues; the resident
    agent's eviction afterwards is a plain release, not a session end). A cold session's
    engine/provider were built for this compression only, so they are ended/shut down here,
    committed or not. An exact retry (no owners in ``prepared``) notifies nothing."""
    from agent.conversation_compression import _notify_context_engine_compression_complete
    from gateway.run import _async_profile_runtime_scope
    owner = (prepared or {}).get('engine_owner')
    memory = (prepared or {}).get('memory_owner')
    if owner is None and memory is None:
        return
    if result is None and not (owner is not None and owner.owned) and not (memory is not None and memory.owned):
        return

    def notify():
        if result is not None and owner is not None:
            _notify_context_engine_compression_complete(owner, new_session_id=result['target_session_id'],
                                                        old_session_id=result['previous_target_session_id'])
        if result is not None and memory is not None and memory.manager is not None:
            try:
                memory.manager.on_session_switch(
                    result['target_session_id'], parent_session_id=result['previous_target_session_id'],
                    reset=False, reason='compression')
            except Exception:  # health: allow BLE001 -- committed; a provider failure must not fail the reply
                logger.warning('memory provider on_session_switch (compression) failed', exc_info=True)
        if owner is not None and owner.owned:
            target = result['target_session_id'] if result is not None else prepared['snapshot']['target']
            _end_engine(owner.context_compressor, target, prepared['messages'])
        if memory is not None and memory.owned:
            _shutdown_memory(memory.manager)
    try:
        async with _async_profile_runtime_scope(Path(authority.profile_id)):
            await asyncio.to_thread(notify)
    except Exception:  # health: allow BLE001 -- the compaction is committed; an engine failure must not fail the reply
        logger.warning('context engine compression notification failed', exc_info=True)


async def fire_post_compaction_hook(authority, prepared, result):
    """``post_compaction`` for a committed ``/compress``: this path summarizes outside the agent's
    ``compress_context``, so it fires here, after the commit, in the session's profile."""
    from agent.compaction_events import fire_post_compaction
    from gateway.run import _async_profile_runtime_scope
    target, previous = result['target_session_id'], result['previous_target_session_id']
    try:
        async with _async_profile_runtime_scope(Path(authority.profile_id)):
            await asyncio.to_thread(
                fire_post_compaction, session_id=target, old_session_id='' if previous == target else previous,
                kind='summarize', reason='manual', **prepared['post_compaction'])
    except Exception:  # the compaction is committed; a plugin-side failure must not fail the reply
        logger.warning('post_compaction hook delivery failed', exc_info=True)


def _request_tokens(agent, messages, row=None):
    """Main's /compress request estimate: the agent's system prompt and tool schemas plus the messages.
    No resident agent (a cold session): the prompt and tools[] pin the session row stores, which the
    next agent restores and sends, so the figure matches what main's resident agent reported."""
    from agent.model_metadata import estimate_request_tokens_rough
    prompt = getattr(agent, '_cached_system_prompt', '') or ''
    tools = getattr(agent, 'tools', None) or None
    if agent is None and isinstance(row, dict):
        prompt = row.get('system_prompt') or ''
        try:
            pin = json.loads(row.get('tool_names') or 'null')
        except (TypeError, ValueError):
            pin = None  # a pin hash whose row was swept resolves to itself
        from tools.mcp_tool_agent import pinned_tool_defs
        tools = pinned_tool_defs(pin) or None
    return estimate_request_tokens_rough(messages, system_prompt=prompt, tools=tools)
