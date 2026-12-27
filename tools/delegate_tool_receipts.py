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
"""

from __future__ import annotations

import hashlib
import json
import os
import socket
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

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
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _pid_alive(pid: Any) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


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
