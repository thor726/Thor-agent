"""A person's Stop holds the queued FIFO (``session.interrupt hold_queue``): the successor
does not run after the stopped turn settles until ``prompt.resume_queue`` or their next
``prompt.submit`` releases it, and pending snapshots report ``queue_held`` throughout."""
import asyncio
from types import SimpleNamespace

import pytest

from gateway.session_contract import Submission
from persistence.sqlite.state.runtime import list_session_admissions
from tests.gateway.test_session_authority_cancel_settlement import ACTOR, REF, _authority, _submit


class Agent:
    def __init__(self):
        self.steers, self.interrupts = [], []

    def steer(self, text):
        self.steers.append(text)
        return True

    def hard_interrupt(self, message=None):
        self.interrupts.append(message)

    def clear_interrupt(self, *args, **kwargs):
        pass


class Turn:
    """Every claimed turn adopts one agent and runs until ``release``."""

    def __init__(self, monkeypatch):
        from gateway import session_finite
        self.agent, self.claimed, self.release, self.ran = Agent(), asyncio.Event(), asyncio.Event(), []

        async def execute(authority, ref, row):
            self.ran.append(row['payload']['text'])
            authority.adopt_agent(ref.session_id, row['generation'], self.agent)
            self.claimed.set()
            await asyncio.wait_for(self.release.wait(), 30)
            return 'done'
        monkeypatch.setattr(session_finite, 'execute_finite_admission', execute)


def interactive(db, sid='s'):
    db._execute_write(lambda conn: conn.execute('UPDATE sessions SET source=? WHERE id=?', ('gui', sid)))


def _connection(authority, attached=True, identity=None):
    from gateway.session_controls import AuthorityConnection
    conn = AuthorityConnection(authority, object(), identity or {'user_id': 'human'})
    if attached:
        conn.subscriptions['s'] = 'attached'
    return conn


async def _call(conn, method, **params):
    return await conn.dispatch({'id': 1, 'method': method, 'params': {'session_id': 's', **params}})


def _ledger(db):
    return [(row['request_id'], row['status'], row['outcome'])
            for row in list_session_admissions(db, session_id='s', pending_only=False)]


def _held_frames(frames):
    """The ``queue_held`` transitions a viewer saw in pending fanout, compressed."""
    values = [f['params']['payload']['queue_held'] for f in frames
              if f['params']['type'] == 'session.info' and 'queue_held' in f['params']['payload']]
    return [value for index, value in enumerate(values) if index == 0 or value != values[index - 1]]


async def _stop(authority, conn, hold=True):
    generation = authority._handle(REF).execution_generation
    params = {'execution_generation': generation, **({'hold_queue': True} if hold else {})}
    reply = await _call(conn, 'session.interrupt', **params)
    assert 'error' not in reply, reply
    return reply


async def _drain_done(authority):
    await asyncio.wait_for(authority.sessions['s'].task, 30)


@pytest.mark.asyncio
async def test_stop_hold_queue_parks_the_successor_until_resume_queue(tmp_path, monkeypatch):
    db, authority = _authority(tmp_path, monkeypatch)
    turn, frames = Turn(monkeypatch), []
    authority.sessions['s'].event_stream.observers.add(frames.append)
    with db:
        await _submit(authority, 'running')
        await asyncio.wait_for(turn.claimed.wait(), 30)
        await _submit(authority, 'follow-up')
        conn = _connection(authority)

        snapshot = await _call(conn, 'session.resume')
        assert 'error' not in snapshot, snapshot
        assert snapshot['result']['queue_held'] is False, snapshot

        await _stop(authority, conn)
        assert turn.agent.interrupts, 'the Stop never reached the running agent'
        snapshot = await _call(conn, 'session.resume')
        assert 'error' not in snapshot, snapshot
        assert snapshot['result']['queue_held'] is True, snapshot
        assert [row['input_id'] for row in snapshot['result']['pending']] == ['running', 'follow-up']

        turn.release.set()
        await _drain_done(authority)
        assert turn.ran == ['running'], 'the held successor ran after the stopped turn settled'
        assert _ledger(db) == [('running', 'terminal', 'completed'), ('follow-up', 'queued', None)]

        reply = await _call(conn, 'prompt.resume_queue')
        assert reply['result'] == {'session_id': 's', 'queue_held': False}, reply
        await _drain_done(authority)
        assert turn.ran == ['running', 'follow-up']

        again = await _call(conn, 'prompt.resume_queue')  # idempotent when nothing is held
        assert again['result'] == {'session_id': 's', 'queue_held': False}, again
    assert _held_frames(frames) == [False, True, False]


@pytest.mark.asyncio
async def test_interrupt_without_hold_queue_lets_the_successor_run(tmp_path, monkeypatch):
    db, authority = _authority(tmp_path, monkeypatch)
    interactive(db)
    turn, frames = Turn(monkeypatch), []
    authority.sessions['s'].event_stream.observers.add(frames.append)
    with db:
        await _submit(authority, 'running')
        await asyncio.wait_for(turn.claimed.wait(), 30)
        await _submit(authority, 'follow-up')
        await _stop(authority, _connection(authority), hold=False)
        assert authority.held_queues == set()
        turn.release.set()
        await _drain_done(authority)
    assert turn.ran == ['running', 'follow-up']
    assert _held_frames(frames) == [False]


@pytest.mark.asyncio
async def test_a_claim_racing_the_stop_still_parks_the_head(tmp_path, monkeypatch):
    """The hold lands after the claim's preflight read, inside its write transaction:
    the claim guard refuses, the row stays queued and its waiters are not released."""
    from gateway import session_authority as authority_module
    db, authority = _authority(tmp_path, monkeypatch)
    interactive(db)
    turn = Turn(monkeypatch)
    turn.release.set()
    monkeypatch.setattr(authority, '_schedule', lambda ref: None)
    with db:
        await _submit(authority, 'follow-up')
        del authority.__dict__['_schedule']
        claim = authority_module.claim_session_input

        def racing_claim(*args, **kwargs):
            authority.held_queues.add('s')  # the Stop lands mid-claim
            return claim(*args, **kwargs)
        monkeypatch.setattr(authority_module, 'claim_session_input', racing_claim)
        authority._schedule(REF)
        await _drain_done(authority)
        assert turn.ran == []
        assert _ledger(db) == [('follow-up', 'queued', None)]

        monkeypatch.setattr(authority_module, 'claim_session_input', claim)
        await authority.resume_queue(ACTOR, REF)
        await _drain_done(authority)
    assert turn.ran == ['follow-up']


@pytest.mark.asyncio
async def test_person_submit_releases_the_hold_machine_and_edit_do_not(tmp_path, monkeypatch):
    db, authority = _authority(tmp_path, monkeypatch)
    interactive(db)
    turn, frames = Turn(monkeypatch), []
    authority.sessions['s'].event_stream.observers.add(frames.append)
    with db:
        await _submit(authority, 'running')
        await asyncio.wait_for(turn.claimed.wait(), 30)
        follow = await _submit(authority, 'follow-up')
        conn = _connection(authority)
        await _stop(authority, conn)
        turn.release.set()
        await _drain_done(authority)
        assert turn.ran == ['running']

        # A machine producer's submit (no release flag) queues behind the hold.
        await authority.submit(ACTOR, Submission(request_id='machine', ref=REF,
                                                 payload={'text': 'machine'}, intent='queue'))
        await _drain_done(authority)
        assert turn.ran == ['running'] and 's' in authority.held_queues

        # Editing the held row replaces it at the back; the hold stays.
        edit = await _call(conn, 'prompt.replace_queued', admission_id=follow.admission_id,
                           submission_id='follow-edited', text='follow-up, edited')
        assert 'error' not in edit, edit
        await _drain_done(authority)
        assert turn.ran == ['running'] and 's' in authority.held_queues

        # The person's next prompt.submit releases it; the whole FIFO runs in order.
        reply = await _call(conn, 'prompt.submit', submission_id='person', text='person')
        assert 'error' not in reply, reply
        await _drain_done(authority)
    assert turn.ran == ['running', 'machine', 'follow-up, edited', 'person']
    assert _held_frames(frames) == [False, True, False]


@pytest.mark.asyncio
async def test_queued_rows_stay_steerable_and_cancellable_while_held(tmp_path, monkeypatch):
    db, authority = _authority(tmp_path, monkeypatch)
    interactive(db)
    turn = Turn(monkeypatch)
    with db:
        await _submit(authority, 'running')
        await asyncio.wait_for(turn.claimed.wait(), 30)
        steered = await _submit(authority, 'steer-me')
        cancelled = await _submit(authority, 'cancel-me')
        conn = _connection(authority)
        await _stop(authority, conn)

        reply = await _call(conn, 'prompt.steer_queued', admission_id=steered.admission_id)
        assert 'error' not in reply, reply
        assert turn.agent.steers == ['steer-me']
        reply = await _call(conn, 'prompt.cancel', admission_id=cancelled.admission_id)
        assert 'error' not in reply, reply
        assert 's' in authority.held_queues

        turn.release.set()
        await _drain_done(authority)
    assert turn.ran == ['running']
    assert _ledger(db) == [('running', 'terminal', 'completed'), ('steer-me', 'terminal', 'steered'),
                           ('cancel-me', 'terminal', 'cancelled')]


@pytest.mark.asyncio
async def test_resume_queue_takes_the_queued_controls_authorization(tmp_path, monkeypatch):
    db, authority = _authority(tmp_path, monkeypatch)
    interactive(db)
    monkeypatch.setattr(authority, '_schedule', lambda ref: None)
    with db:
        await _submit(authority, 'follow-up')
        authority.held_queues.add('s')

        stranger = await _call(_connection(authority, attached=False), 'prompt.resume_queue')
        assert stranger['error']['data']['reason'] == 'permission_denied', stranger

        reader = _connection(authority, identity={'user_id': 'human',
                                                  'capabilities': ['session:read', 'session:submit']})
        refused = await _call(reader, 'prompt.resume_queue')
        assert refused['error']['data']['reason'] == 'permission_denied', refused
        assert 's' in authority.held_queues, 'a refused resume released the hold'

        malformed = await _call(_connection(authority), 'prompt.resume_queue', admission_id='x')
        assert malformed['error']['data']['reason'] == 'invalid_params', malformed
        assert 's' in authority.held_queues

        reply = await _call(_connection(authority), 'prompt.resume_queue')
        assert reply['result'] == {'session_id': 's', 'queue_held': False}, reply
        assert authority.held_queues == set()
    from gateway.session_presence import INPUT_METHODS
    assert 'prompt.resume_queue' in INPUT_METHODS


@pytest.mark.asyncio
async def test_a_managed_worker_stop_holds_the_same_fifo(tmp_path, monkeypatch):
    from gateway.session_managed_worker import interrupt_managed
    db, authority = _authority(tmp_path, monkeypatch)
    interactive(db)
    turn = Turn(monkeypatch)
    worker = SimpleNamespace(controls=[])
    worker.control = worker.controls.append
    with db:
        await _submit(authority, 'running')
        await asyncio.wait_for(turn.claimed.wait(), 30)
        await _submit(authority, 'follow-up')
        authority._managed_workers = {'s': worker}
        generation = authority._handle(REF).execution_generation
        assert interrupt_managed(authority, ACTOR, REF, generation, hold_queue=True) is True
        assert worker.controls == [{'type': 'stop'}]
        assert 's' in authority.held_queues

        turn.release.set()
        await _drain_done(authority)
        assert turn.ran == ['running'], 'the held successor ran behind the managed worker'
        await authority.resume_queue(ACTOR, REF)
        await _drain_done(authority)
    assert turn.ran == ['running', 'follow-up']


@pytest.mark.asyncio
async def test_close_delete_and_retire_drop_the_hold(tmp_path, monkeypatch):
    from gateway.config import Platform
    from gateway.session_authority import LiveSession
    from gateway.session_mutations import retire_live_sessions
    from gateway.session_retirement import retire_idle
    from gateway.session_viewer_close import _PendingClose, settle_viewer_close
    db, authority = _authority(tmp_path, monkeypatch)
    interactive(db)
    authority.runner.adapters = {}
    scheduled = []
    monkeypatch.setattr(authority, '_schedule', scheduled.append)
    with db:
        await _submit(authority, 'follow-up')
        scheduled.clear()
        authority.held_queues.add('s')

        # An orphan reap (nobody closed it) leaves the hold parked for their return.
        authority.pending_closes['s'] = _PendingClose('ws_orphan_reap')
        await settle_viewer_close(authority, 's')
        assert 's' in authority.held_queues and scheduled == []

        # The viewer's own close releases it and reschedules the FIFO.
        authority.pending_closes['s'] = _PendingClose('cli_close')
        await settle_viewer_close(authority, 's')
        assert authority.held_queues == set() and scheduled == [REF]

        # Idle retirement (its FIFO empty) and delete drop a leftover hold too.
        db.create_session('t', source='gui')
        idle = LiveSession(SimpleNamespace(platform=Platform.LOCAL, user_id='human'), 'route-t')
        authority.sessions['t'] = idle
        authority.held_queues.update({'s', 't'})
        assert retire_idle(authority, 't', idle, 't') is True
        assert authority.held_queues == {'s'} and 't' not in authority.sessions
        retire_live_sessions(authority, ['s'])
        assert authority.held_queues == set() and 's' not in authority.sessions
