"""Private-reply foundation: a reply asked for privately reaches only its asker.

A private slash command is answered through a lane only the receiving process
holds (Slack's ``response_url``). The durable admission therefore records THAT
the answer is private (``private_reply`` on the native envelope, never the URL
itself), so a later process -- after a restart, or draining a queued row --
asks the adapter for another lane to the same person instead of posting the
answer to the channel. Without a lane the row does not run and nothing is sent.

Work a private turn leaves behind (a background process, a subagent, a hook
wake) names its asker when it starts (``private_to``, beside the route it
already stores); the result turn carries the same mark across retry, automatic
resume and restart, and its answer goes to the asker's DM. Nothing is stored
on the session: the next public message in the same chat stays public.
"""
from contextlib import contextmanager
from contextvars import ContextVar
import logging

logger = logging.getLogger(__name__)

# The asker of the private turn running in this context, else None. Bound per
# turn (never on the session), so work started by the turn can name its asker
# and the next public turn starts clean.
_private_asker: ContextVar = ContextVar('private_reply_asker', default=None)


def private_asker():
    """Who asked the running private turn, or None for a public turn."""
    return _private_asker.get()


@contextmanager
def bind_private_asker(asker):
    token = _private_asker.set(str(asker) if asker else None)
    try:
        yield
    finally:
        _private_asker.reset(token)


@contextmanager
def resumed_private_turn(private_to):
    """Bind the asker while an automatically resumed subagent is dispatched, so
    the work it leaves behind still names the original asker."""
    with bind_private_asker(private_to):
        yield


def _explicit_asker(event):
    asker = getattr(event, '_private_to', None)
    if not asker and isinstance(getattr(event, 'metadata', None), dict):
        asker = event.metadata.get('private_to')
    return str(asker) if asker else None


def result_asker(event, adapter=None):
    """The person a result must reach: the named ``private_to``, else the
    sender of a turn explicitly marked private (or judged private as a legacy
    row when *adapter* can judge it)."""
    asker = _explicit_asker(event)
    if asker:
        return asker
    if getattr(event, '_private_reply', False) or (adapter is not None and asked_privately(adapter, event)):
        source = getattr(event, 'source', None)
        user_id = getattr(source, 'user_id', None)
        return str(user_id) if user_id else None
    return None


def asked_privately(adapter, event):
    """Whether *event*'s answer belongs to its asker alone. An explicit mark
    wins; a legacy row without one (a slash command admitted before the mark
    existed: no message id, not internal) is judged by the adapter from its
    text, exactly as it was judged when it arrived."""
    if getattr(event, '_private_reply', False) or _explicit_asker(event):
        return True
    reply_is_private = getattr(adapter, 'reply_is_private', None)
    if callable(reply_is_private) and reply_is_private(event):
        return True
    queued_text_is_private = getattr(adapter, 'queued_text_is_private', None)
    if (callable(queued_text_is_private) and not getattr(event, 'internal', False)
            and not getattr(event, 'message_id', None)):
        return bool(queued_text_is_private(getattr(event, 'text', '') or ''))
    return False


def audience_key(adapter, event):
    """The grouping key that keeps two audiences out of one turn: the
    private/public verdict plus who a private result belongs to."""
    private = asked_privately(adapter, event)
    return (private, result_asker(event, adapter) if private else None)


def mark_private(event, envelope, adapter=None):
    """Stamp the private mark on *envelope* at admission (never a reply URL).
    True when the row is private. The event is marked too, so the admitting
    process and every later one agree."""
    private_to = _explicit_asker(event)
    if not (private_to or getattr(event, '_private_reply', False)
            or (adapter is not None and asked_privately(adapter, event))):
        return False
    envelope['private_reply'] = True
    if private_to:
        envelope['private_to'] = private_to
    event._private_reply = True
    if private_to:
        event._private_to = private_to
    return True


def restore_private_reply(envelope, event):
    """Re-arm the mark a durable envelope carries onto its restored event."""
    if envelope.get('private_reply') is True:
        event._private_reply = True
    private_to = envelope.get('private_to')
    if private_to:
        event._private_reply = True
        event._private_to = str(private_to)
        event._private_late = True
    automation = envelope.get('automation')
    if isinstance(automation, dict) and automation.get('private_to'):
        event._private_reply = True
        event._private_to = str(automation['private_to'])
        event._private_late = True


def mark_private_result(event, private_to=None):
    """Mark *event* as the late result of work *private_to* asked for: its
    answer goes to that person's DM, however much later it lands."""
    asker = str(private_to) if private_to else _explicit_asker(event)
    if not asker:
        return event
    event._private_reply = True
    event._private_to = asker
    event._private_late = True
    if isinstance(getattr(event, 'metadata', None), dict):
        event.metadata['private_to'] = asker
    return event


@contextmanager
def bind_later_lane(adapter, event):
    """Bind the private lane for a row executing now; yields whether it may run.

    A public row always may. A private row may only with a lane to its asker
    (``adapter.private_reply_lane(event)``): an adapter without one, or a lane
    that cannot name the asker, fails closed -- the row does not run and
    nothing is sent to the channel."""
    if not asked_privately(adapter, event):
        with bind_private_asker(None):
            yield True
        return
    lane_fn = getattr(adapter, 'private_reply_lane', None)
    lane = lane_fn(event) if callable(lane_fn) else None
    if lane is None:
        logger.warning('Private reply for %s has no lane to its asker; the row does not run',
                       getattr(getattr(event, 'source', None), 'chat_id', None))
        yield False
        return
    with lane, bind_private_asker(result_asker(event, adapter)):
        yield True


@contextmanager
def private_turn_scope(adapter, event):
    """Bind the running turn's asker (or clear it) for work the turn starts."""
    with bind_private_asker(result_asker(event, adapter) if asked_privately(adapter, event) else None):
        yield


async def send_result_notice(adapter, event, content, metadata=None):
    """Send a notice with no turn of its own to the audience it belongs to:
    the asker's DM for private work, the channel otherwise. A private notice
    whose adapter has no private lane is dropped, never posted publicly."""
    asker = _explicit_asker(event) or (
        result_asker(event, adapter) if asked_privately(adapter, event) else None)
    if not asker:
        source = getattr(event, 'source', None)
        return await adapter.send(getattr(source, 'chat_id', None), content, metadata=metadata)
    send_private = getattr(adapter, 'send_private_result', None)
    if not callable(send_private):
        logger.warning('Private notice for %s dropped: the adapter has no private lane', asker)
        return None
    source = getattr(event, 'source', None)
    return await send_private(getattr(source, 'chat_id', None), asker, content, metadata=metadata)
