"""Durable dispatch receipts for ``delegate_task`` spawns.

A spawn's reply can be lost after its children were admitted (crash or
restart before the tool result persisted, or a caller retry). Resending
the same call must not start a second run.

The request identity is the id the caller already has for the call: the
model's tool_call_id. One durable record per (owner, request id) lives
under ``<profile home>/subagents/dispatch_receipts/``, claimed atomically
(O_EXCL) before any child is built. Only digests of the owner, request
id and payload are stored, never the goal or context themselves.

- exact resend (same owner + payload), after completion or restart: the
  original receipt, marked ``replayed``; nothing new starts
- concurrent resend: waits for the original's receipt
- same id with other arguments, or from another owner: refused
- a claim whose process died before settling: refused as unconfirmed
  (``tools_may_have_run``), never silently re-run
- an admission that started nothing (tool error) is released by the
  caller so a retry runs
- no request id (internal callers such as /review): unchanged

A tool call id is unique only among the ids its owner can still see:
providers reuse ids (``call_0`` every turn) and Thor synthesizes
content-derived ones when a provider omits them, and the emission-time
uniquify repairs a collision only against the visible history. Once
compression, a rewind or resume pruning drops the original call, a fresh
call can arrive under the same id and would replay or be refused instead
of running. :func:`held_request_ids` extends that uniqueness window to
the ids this owner holds receipts for, so a fresh emission is renamed
away from them; a call that still arrives under a held id is therefore a
re-dispatch of the original request.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import socket
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

# How long a concurrent resend waits for the original to settle before
# refusing as unconfirmed. Sync delegations can run for a long time, so
# this is generous; a dead claimant on this host is refused at once.
WAIT_TIMEOUT_S = 3600.0
_POLL_S = 0.2


def _digest(value: Any) -> str:
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass
class DispatchClaim:
    path: Path
    token: str
    owner_digest: str
    payload_digest: str


def _receipt_path(home: Path, owner: str, request_id: str) -> Path:
    name = _digest({"owner": owner, "request_id": request_id})
    return Path(home) / "subagents" / "dispatch_receipts" / f"{name}.json"


def _read_record(path: Path) -> Optional[dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _pid_alive(pid: Any) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        from gateway.status import _pid_exists
    except Exception:
        return True  # unknown: wait rather than refuse a live dispatch
    return bool(_pid_exists(pid))


def _refusal(message: str, **extra: Any) -> str:
    return json.dumps({"error": message, **extra}, ensure_ascii=False)


def _replayed(result: str) -> str:
    try:
        data = json.loads(result)
    except ValueError:
        return result
    if isinstance(data, dict):
        data["replayed"] = True
        return json.dumps(data, ensure_ascii=False)
    return result


def claim_or_replay(
    home: Path, owner: str, request_id: str, payload: Any,
) -> tuple[Optional[DispatchClaim], Optional[str]]:
    """Claim ``request_id`` for ``owner`` or answer a resend.

    Returns ``(claim, None)`` when the caller owns the dispatch and must
    settle or release it, or ``(None, result_json)`` when the call is a
    resend/refusal and nothing may start.
    """
    owner_digest = _digest(owner)
    payload_digest = _digest(payload)
    path = _receipt_path(home, owner, request_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex
    record = {
        "state": "claimed",
        "token": token,
        "owner_digest": owner_digest,
        "payload_digest": payload_digest,
        "pid": os.getpid(),
        "host": socket.gethostname(),
        "claimed_at": time.time(),
    }
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        pass
    else:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(record, fh)
            fh.flush()
            os.fsync(fh.fileno())
        return DispatchClaim(path, token, owner_digest, payload_digest), None

    deadline = time.monotonic() + WAIT_TIMEOUT_S
    while True:
        existing = _read_record(path)
        if existing is None:
            # Claimant is mid-write or the record vanished (released).
            if not path.exists():
                return claim_or_replay(home, owner, request_id, payload)
        else:
            if existing.get("owner_digest") != owner_digest:
                return None, _refusal(
                    "This delegate_task request id was already used by another "
                    "session; refusing to dispatch it again."
                )
            if existing.get("payload_digest") != payload_digest:
                return None, _refusal(
                    "This delegate_task request id was already used with "
                    "different arguments; refusing to dispatch it again."
                )
            if existing.get("state") == "settled" and isinstance(existing.get("result"), str):
                return None, _replayed(existing["result"])
            if (
                existing.get("host") == socket.gethostname()
                and not _pid_alive(existing.get("pid"))
            ):
                return None, _refusal(
                    "This delegate_task call was already dispatched and its "
                    "outcome is unconfirmed; its subagents may already have "
                    "run, so it will not be dispatched again. Check "
                    "delegate_task(action='list') before re-dispatching "
                    "under a new request.",
                    tools_may_have_run=True,
                )
        if time.monotonic() >= deadline:
            return None, _refusal(
                "This delegate_task call is already dispatched and has not "
                "settled; its subagents may already have run, so it will "
                "not be dispatched again.",
                tools_may_have_run=True,
            )
        time.sleep(_POLL_S)


def settle_receipt(claim: DispatchClaim, result: str) -> None:
    """Record the dispatch outcome durably (atomic replace)."""
    record = {
        "state": "settled",
        "token": claim.token,
        "owner_digest": claim.owner_digest,
        "payload_digest": claim.payload_digest,
        "result": result,
        "settled_at": time.time(),
    }
    tmp = claim.path.with_suffix(f".{claim.token}.tmp")
    tmp.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, claim.path)


def release_receipt(claim: DispatchClaim) -> None:
    """Drop our own unsettled claim (nothing started; a retry may run)."""
    existing = _read_record(claim.path)
    if existing and existing.get("token") == claim.token and existing.get("state") == "claimed":
        try:
            claim.path.unlink()
        except OSError:
            pass


def result_started_nothing(result: str) -> bool:
    """True when a delegate result is a pure refusal/error: no child ran."""
    try:
        data = json.loads(result)
    except ValueError:
        return False
    if not isinstance(data, dict) or "error" not in data:
        return False
    return not any(key in data for key in ("results", "delegation_id", "subagent_id"))


def dispatch_owner(parent_agent: Any) -> Optional[str]:
    """Receipt owner for a calling agent, without a store walk.

    The cached conversation root (when an earlier turn resolved it, so it
    survives compression rotation), else the parent session, else this
    session. ``_conversation_root_id()`` itself reads the session DB,
    which on a managed worker is a synchronous RPC that refuses to run on
    an event loop. ``delegate_task`` and :func:`held_request_ids` share
    this so they can never disagree on the key space.
    """
    owner = (
        getattr(parent_agent, "_cached_conversation_root", None)
        or getattr(parent_agent, "_parent_session_id", None)
        or getattr(parent_agent, "session_id", None)
    )
    return str(owner) if owner else None


def dispatch_home(parent_agent: Any, *, warn_logger: Any = None) -> Optional[Path]:
    """Profile home owning the caller's receipts, or None for the ambient home.

    The parent's per-profile SessionDB sits directly under its profile
    home (``<home>/state.db``), so the db path's parent IS the home.
    Returns None when the parent exposes no usable SessionDB — the caller
    then falls back to the ambient resolve. ``warn_logger`` logs that
    fallback on the caller's logger (the dispatch path); the held-id
    check stays silent.
    """
    parent_db = getattr(getattr(parent_agent, "_session_db", None), "db_path", None)
    # Concrete str/Path only — NOT the os.PathLike protocol: MagicMock (and
    # any duck-typed test double) registers __fspath__ and so IS PathLike,
    # which is how a Mock "home" slipped through and transcripts landed at
    # str(<MagicMock>) paths.
    if isinstance(parent_db, (str, Path)):
        return Path(parent_db).parent
    if warn_logger is not None:
        if parent_db is not None:
            warn_logger.debug(
                "delegate_task: parent _session_db.db_path is %r (not a str/Path); "
                "live-transcript home pinning skipped, falling back to ambient "
                "THOR_HOME resolve (transcripts may land in a different profile)",
                parent_db,
            )
        else:
            warn_logger.warning(
                "delegate_task: parent agent exposes no _session_db; live-transcript "
                "home pinning skipped, falling back to ambient THOR_HOME resolve "
                "(transcripts may land in a different profile)"
            )
    return None


def _delegate_call_id(tc: Any) -> str:
    """Effective id of a ``delegate_task`` call entry (dict or object), else ""."""
    fn = tc.get("function") if isinstance(tc, dict) else getattr(tc, "function", None)
    name = fn.get("name") if isinstance(fn, dict) else getattr(fn, "name", None)
    if name != "delegate_task":
        return ""
    for key in ("call_id", "id"):
        raw = tc.get(key) if isinstance(tc, dict) else getattr(tc, key, None)
        value = raw.strip() if isinstance(raw, str) else ""
        if value:
            return value.split("|", 1)[0].strip() or value
    return ""


def held_request_ids(parent_agent: Any, tool_calls: Any) -> set[str]:
    """Ids of this batch's delegate_task calls that already name a receipt
    of the caller's owner (claimed or settled). Added to the ``taken`` set
    of the emission-time uniquify, so a FRESH call is renamed away from a
    request whose original left the visible history (compression, rewind,
    resume pruning) instead of replaying or being refused. A lookup
    failure returns no held ids: the turn keeps the old behaviour rather
    than failing."""
    ids = [cid for tc in tool_calls or () if (cid := _delegate_call_id(tc))]
    if not ids:
        return set()
    try:
        owner = dispatch_owner(parent_agent)
        if not owner:
            return set()
        home = dispatch_home(parent_agent)
        if home is None:
            from thor_constants import get_thor_home
            home = get_thor_home()
        return {cid for cid in ids if _receipt_path(Path(home), owner, cid).exists()}
    except Exception:
        logger.debug("held dispatch receipt lookup failed", exc_info=True)
        return set()
