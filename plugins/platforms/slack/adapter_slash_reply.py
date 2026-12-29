"""Slack private-reply lanes: who a slash answer belongs to, bound per invocation.

A native slash command's answer is ephemeral to its invoker. The receiving
process holds the ``response_url``; a queued row that runs in a later process
(after a restart) asks for another lane to the same person instead --
``chat.postEphemeral`` in the channel for the command's own answer, the
asker's DM for files and for late results of work the command left behind.
The binding is a ContextVar set for the row's turn and its reply, never
inherited from whichever input started the drain.
"""
from __future__ import annotations

import contextvars
from contextlib import contextmanager
from typing import Any, Optional

try:  # sibling modules; support both package and flat plugin-dir import
    from .adapter_slash_payload import slash_command_text
except ImportError:  # pragma: no cover - plugin loaded outside package context
    from adapter_slash_payload import slash_command_text  # type: ignore

# Slash invoker's user_id: set while a slash turn runs, read in send() to pick
# the right stashed response_url under concurrent slashes.
_slash_user_id: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "_slash_user_id", default=None)

# The private lane bound for the running row: {"chat_id", "user_id", "late"}
# (late = a result of earlier work, answered in the asker's DM), or
# {"chat_id", "blocked": True} when no lane to the asker exists.
_private_reply_ctx: contextvars.ContextVar[Optional[dict[str, Any]]] = contextvars.ContextVar(
    "_slack_private_reply_ctx", default=None)

# Legacy queued rows for these read as the public question they carried: the
# version that admitted them answered that question in the channel.
_LEGACY_QUESTION_COMMANDS = frozenset({"/queue", "/steer", "/retry", "/thor"})


def private_reply_context() -> Optional[dict[str, Any]]:
    return _private_reply_ctx.get()


def strip_thread_metadata(metadata: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """Outbound metadata without the channel thread anchor (a DM has none)."""
    if not metadata:
        return metadata
    return {k: v for k, v in metadata.items() if k not in ("thread_id", "thread_ts")}


class SlackSlashReplyMixin:
    """Private-reply verdicts and lanes for ``SlackAdapter``."""

    def reply_is_private(self, event: Any) -> bool:
        """Whether this event's answer belongs to its asker alone, judged at
        admission from the live invocation: an explicit mark, or a slash
        payload whose gateway text is a command (``/thor <question>`` is a
        public question; every other slash is answered ephemerally)."""
        if getattr(event, "_private_reply", False) or getattr(event, "_private_to", None):
            return True
        raw = getattr(event, "raw_message", None)
        if isinstance(raw, dict) and ("command" in raw or "response_url" in raw):
            return slash_command_text(raw).startswith("/")
        return False

    @staticmethod
    def queued_text_is_private(text: str) -> bool:
        """The verdict for a legacy queued row without a mark, from its text:
        a scaffold (``[``) or a command is private; a plain question -- the
        ``/thor <question>`` form, and the question a legacy ``/queue``,
        ``/steer`` or ``/retry`` row carried -- stays public."""
        stripped = (text or "").lstrip()
        if stripped.startswith("["):
            return True
        if stripped.startswith("/"):
            return stripped.split(None, 1)[0].lower() not in _LEGACY_QUESTION_COMMANDS
        return False

    def _private_lane_target(self, event: Any) -> Optional[dict[str, Any]]:
        source = getattr(event, "source", None)
        chat_id = getattr(source, "chat_id", None)
        user_id = (getattr(event, "_private_to", None)
                   or (event.metadata.get("private_to") if isinstance(getattr(event, "metadata", None), dict) else None)
                   or getattr(source, "user_id", None))
        if not chat_id or not user_id:
            return None
        return {"chat_id": str(chat_id), "user_id": str(user_id),
                "late": bool(getattr(event, "_private_late", False) or getattr(event, "_private_to", None))}

    def private_reply_lane(self, event: Any):
        """A context manager binding the lane to this event's asker, or None
        when the asker cannot be named (the row then does not run)."""
        target = self._private_lane_target(event)
        if target is None:
            return None

        @contextmanager
        def lane():
            ctx_token = _private_reply_ctx.set(target)
            user_token = _slash_user_id.set(target["user_id"])
            try:
                yield
            finally:
                _slash_user_id.reset(user_token)
                _private_reply_ctx.reset(ctx_token)

        return lane()

    @contextmanager
    def claim_admission_turn(self, event: Any, raw: Any = None):
        """Bind this row's reply owner for its turn and its no-waiter reply.

        The raw slash payload published at admission names the invocation in
        this process; a recovered row has none and binds the later lane from
        its mark instead. A private row with no lane binds a blocked lane, so
        a reply is dropped rather than posted to the channel."""
        if raw is not None and getattr(event, "raw_message", None) is None:
            event.raw_message = raw
        private = (getattr(event, "_private_reply", False) or getattr(event, "_private_to", None)
                   or self.reply_is_private(event)
                   or (not getattr(event, "internal", False)
                       and not getattr(event, "message_id", None)
                       and self.queued_text_is_private(getattr(event, "text", "") or "")))
        if not private:
            yield
            return
        lane = self.private_reply_lane(event)
        if lane is not None:
            with lane:
                yield
            return
        source = getattr(event, "source", None)
        token = _private_reply_ctx.set(
            {"chat_id": str(getattr(source, "chat_id", "") or ""), "blocked": True})
        try:
            yield
        finally:
            _private_reply_ctx.reset(token)

    def _private_context_for(self, chat_id: str) -> Optional[dict[str, Any]]:
        ctx = _private_reply_ctx.get()
        if ctx is not None and str(chat_id) == ctx.get("chat_id"):
            return ctx
        return None

    async def send_private_result(
        self, chat_id: Optional[str], user_id: str, content: str,
        metadata: Optional[dict[str, Any]] = None,
    ):
        """A late result (or a notice without a turn) goes to the asker's DM:
        an ephemeral can vanish unseen hours later, a DM waits."""
        return await self.send(str(user_id), content, metadata=strip_thread_metadata(metadata))

    def _private_file_target(
        self, chat_id: str, metadata: Optional[dict[str, Any]],
    ) -> tuple[str, Optional[dict[str, Any]]]:
        """Slack has no ephemeral upload: a private answer's file goes to the
        asker's DM (thread anchor dropped), everything else stays put."""
        ctx = self._private_context_for(chat_id)
        if ctx is None or ctx.get("blocked") or not ctx.get("user_id"):
            return chat_id, metadata
        return str(ctx["user_id"]), strip_thread_metadata(metadata)
