"""Re-attach user and tool-result images on turns whose history was rebuilt from the session DB.

The DB stores user rows as text (``session_persistence._durable_content``): an image part becomes a
``[screenshot]`` line at its position (``[screenshot detail=low]`` when the caller chose a detail).
A turn rebuilt from the DB (every API-server request, ``--resume``, a gateway restart) therefore
showed the model that placeholder instead of the photo the user asked about one message earlier.
The bytes are not gone: the session-authority attach paths (CLI, the shared-gateway TUI, messaging
gateway, API server) commit them under the profile's content-addressed ``native-inputs/<sha256>/<name>``
and name that path in the same row (``[Image attached at: <path>]``,
written by ``image_routing.build_native_content_parts`` / ``session_api_media.restore_api_images``).

Tool results get the same treatment: the exact embedded bytes are committed at tool-result
time (``gateway.session_api_media.commit_tool_images``) and the durable tool row ends with one
``[Tool image attached at: <path>]`` hint per ``[screenshot]`` marker, written by trusted code
from the committed refs -- a path that merely appears in tool text is never parsed for replay
beyond that trailing-hint shape, and the retained-byte validation below still decides. Tool
replay is gated more strictly than user replay (the route must accept images inside tool
results, and the model must not be known to reject list-type tool content) and counts its own
sticky frontier, so tool screenshots never push user photos out of their window or vice versa.

On the WIRE COPY only, when this turn sends images natively, the ``vision.replay_recent_images``
newest images (default 3, 0 = off) go back as ``image_url`` parts; older ones drop in whole
batches of that size (``replay_frontier``), so the cached prefix is rewritten at most once per
batch rather than on every new photo. The data URL comes from the same
``_file_to_data_url`` the live turn used, so the rebuilt row is byte-identical to the request that
first sent it and the prompt-cache prefix holds. Only retained bytes under this profile's
``native-inputs`` whose digest still matches are replayed; remote URLs (they can expire and 400
every later turn), missing files (the gateway's settled-media sweep collects them after
``MEDIA_CACHE_MAX_AGE_HOURS``) and anything outside the window keep their ``[screenshot]`` text.
"""

from __future__ import annotations

import hashlib
import logging
import re
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

DEFAULT_REPLAY_RECENT_IMAGES = 3
_HINT_RE = re.compile(r"^\[Image attached(?P<local> at)?: (?P<ref>.+)\]$")
# ``session_persistence._with_tool_image_hints``: trailing lines on a durable tool row.
_TOOL_HINT_RE = re.compile(r"^\[Tool image attached at: (?P<ref>.+)\]$")
# Only bytes ``commit_tool_images`` retained replay into a tool row, under their own digest.
_TOOL_IMAGE_NAME_RE = re.compile(r"^tool_[0-9a-f]{32}\.(?:png|jpg|gif|webp)$")
# ``session_persistence._image_marker``: the live part's ``detail`` rides on its marker.
_MARKER_RE = re.compile(r"^\[screenshot(?: detail=(?P<detail>low|high|auto))?\]$")
_IMAGE_PART_TYPES = {"image", "image_url", "input_image"}


def resolve_replay_recent_images(cfg: dict) -> int:
    """``vision.replay_recent_images`` as an int >= 0; an unusable value warns and disables replay."""
    vision = (cfg or {}).get("vision")
    raw = (vision if isinstance(vision, dict) else {}).get("replay_recent_images", DEFAULT_REPLAY_RECENT_IMAGES)
    if raw is None:
        return DEFAULT_REPLAY_RECENT_IMAGES
    if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0:
        return raw
    logger.warning("vision.replay_recent_images=%r is not a non-negative integer (0 = off, default %d); "
                   "not replaying earlier images", raw, DEFAULT_REPLAY_RECENT_IMAGES)
    return 0


def _split_rebuilt_row(content: str) -> Optional[list[tuple[str, Any]]]:
    """A DB-rebuilt user row as its original parts, in order: ``("text", str)`` for each text run and
    ``("image", (ref, detail, marker_line))`` per ``[screenshot]`` line, the markers pairing 1:1 in order
    with the row's ``[Image attached…]`` hints wherever the image sat (API callers put it first;
    turn-time memory/hook context follows it). ``None`` when the counts disagree (a typed marker)."""
    lines = content.split("\n")
    markers = [(i, m.group("detail")) for i, line in enumerate(lines) if (m := _MARKER_RE.match(line))]
    hints = [m for line in lines if (m := _HINT_RE.match(line))]
    if not markers or len(hints) != len(markers):
        return None
    parts: list[tuple[str, Any]] = []
    start = 0
    for (i, detail), hint in zip(markers, hints):
        if i > start:
            parts.append(("text", "\n".join(lines[start:i])))
        parts.append(("image", (hint.group("ref") if hint.group("local") else "", detail, lines[i])))
        start = i + 1
    if start < len(lines):
        parts.append(("text", "\n".join(lines[start:])))
    return parts


def _split_rebuilt_tool_row(content: str) -> Optional[list[tuple[str, Any]]]:
    """A DB-rebuilt tool row as its original parts, in order, like ``_split_rebuilt_row`` but
    for the tool hint shape: the ``[Tool image attached at: …]`` lines are trailing (trusted
    code appends them after the durable text) and pair 1:1 in order with the ``[screenshot]``
    markers. ``None`` when the counts disagree (a hint or marker the tool's own text planted)
    or a hint does not name tool-committed bytes under their own digest."""
    lines = content.split("\n")
    hints: list[str] = []
    while lines and (m := _TOOL_HINT_RE.match(lines[-1])):
        hints.append(m.group("ref"))
        lines.pop()
    hints.reverse()
    if not hints:
        return None
    for ref in hints:
        path = Path(ref)
        if not _TOOL_IMAGE_NAME_RE.match(path.name) or path.name[5:37] != path.parent.name[:32]:
            return None
    markers = [(i, m.group("detail")) for i, line in enumerate(lines) if (m := _MARKER_RE.match(line))]
    if not markers or len(hints) != len(markers):
        return None
    parts: list[tuple[str, Any]] = []
    start = 0
    for (i, detail), ref in zip(markers, hints):
        if i > start:
            parts.append(("text", "\n".join(lines[start:i])))
        parts.append(("image", (ref, detail, lines[i])))
        start = i + 1
    if start < len(lines):
        parts.append(("text", "\n".join(lines[start:])))
    return parts


def _retained_data_url(ref: str) -> Optional[str]:
    """Data URL for a retained local image this profile still holds unchanged, else ``None``."""
    if not ref:
        return None
    from agent.image_routing import _file_to_data_url
    from gateway.session_ingress_media import native_inputs_root

    path = Path(ref)
    try:
        if path.parent.parent != native_inputs_root() or path.is_symlink() or not path.is_file():
            return None
        if hashlib.sha256(path.read_bytes()).hexdigest() != path.parent.name:
            return None
    except OSError:
        return None
    return _file_to_data_url(path)


def replay_frontier(total: int, keep: int) -> int:
    """Oldest image slot still replayed when the request holds ``total`` images.

    The frontier moves forward only in whole batches of ``keep``: the newest ``keep`` to
    ``2 * keep - 1`` images replay, and an image that drops out stays dropped as the session
    grows. A strict newest-``keep`` window would turn one early row back into ``[screenshot]``
    text on every new photo, rewriting the cached prefix each time; this rewrites it at most once
    per ``keep`` new images. Counted by slot position (missing or changed files hold their slot),
    so a swept file never moves the frontier."""
    return (total - keep) // keep * keep if total > keep else 0


def replay_recent_images(api_messages: list[dict[str, Any]], keep: int, tool_keep: int = 0) -> int:
    """Rebuild retained images at or after ``replay_frontier`` in place on ``api_messages`` (wire
    copies); images still live in the conversation hold slots too. User rows replay within
    ``keep``, tool rows within ``tool_keep`` -- separate slot counts and frontiers, so neither
    lane shifts the other's window. Returns the number re-attached."""
    lane_keep = {"user": keep, "tool": tool_keep}
    slots = {"user": 0, "tool": 0}
    rows: dict[str, list[tuple[dict[str, Any], list[tuple[str, Any]], int]]] = {"user": [], "tool": []}
    for msg in api_messages:
        role = msg.get("role")
        if role not in lane_keep or lane_keep[role] <= 0:
            continue
        content = msg.get("content")
        if isinstance(content, list):
            slots[role] += sum(1 for p in content if isinstance(p, dict) and p.get("type") in _IMAGE_PART_TYPES)
            continue
        if not isinstance(content, str):
            continue
        parts = _split_rebuilt_row(content) if role == "user" else _split_rebuilt_tool_row(content)
        if parts is None:
            continue
        rows[role].append((msg, parts, slots[role]))
        slots[role] += sum(1 for kind, _ in parts if kind == "image")
    attached = 0
    for role, lane_rows in rows.items():
        if lane_keep[role] <= 0:
            continue
        frontier = replay_frontier(slots[role], lane_keep[role])
        for msg, parts, slot in lane_rows:
            rebuilt: list[dict[str, Any]] = []
            urls = 0
            for kind, value in parts:
                if kind == "text":
                    rebuilt.append({"type": "text", "text": value})
                    continue
                url = _retained_data_url(value[0]) if slot >= frontier else None
                slot += 1
                if url:
                    rebuilt.append({"type": "image_url", "image_url": {"url": url, **({"detail": value[1]} if value[1] else {})}})
                    urls += 1
                else:
                    rebuilt.append({"type": "text", "text": value[2]})
            if urls:
                msg["content"] = rebuilt
                attached += urls
    return attached


def _turn_replay_windows(agent: Any) -> tuple[int, int]:
    """``(user_keep, tool_keep)`` images to replay this turn: 0 unless the model takes images
    natively; the tool lane additionally needs a route that accepts images inside tool results
    (``tools.vision_tools._native_tool_result_images``, the same gate the live tool lane uses).
    Resolved once per turn (keyed on the turn's frozen admission clock and the model), not per
    tool-loop request."""
    provider = (getattr(agent, "provider", "") or "").strip()
    model = (getattr(agent, "model", "") or "").strip()
    key = (getattr(agent, "_current_turn_timestamp", None), provider, model)
    cached = getattr(agent, "_image_replay_window", None)
    if cached is not None and cached[0] == key:
        return cached[1]
    from agent.image_routing import decide_image_input_mode
    from thor_cli.config import load_config_readonly

    cfg = load_config_readonly()
    keep = resolve_replay_recent_images(cfg)
    user_keep = keep if keep > 0 and decide_image_input_mode(provider, model, cfg) == "native" else 0
    tool_keep = 0
    if keep > 0:
        try:
            from tools.vision_tools import _native_tool_result_images
            if _native_tool_result_images(provider, model, cfg):
                tool_keep = keep
        except Exception as exc:  # fail closed for the tool lane; user replay is unaffected
            logger.debug("image_replay: tool-result image gate failed: %s", exc)
    windows = (user_keep, tool_keep)
    agent._image_replay_window = (key, windows)
    return windows


def replay_for_agent(agent: Any, api_messages: list[dict[str, Any]]) -> None:
    """``build_api_messages`` hook: replay only when this turn's model takes images natively
    (tool rows only when the route also accepts images inside tool results)."""
    if not any(m.get("role") in ("user", "tool") and isinstance(m.get("content"), str)
               and "[screenshot" in m["content"] for m in api_messages):
        return
    user_keep, tool_keep = _turn_replay_windows(agent)
    if tool_keep > 0:
        # Checked per request, not cached with the window: a provider rejection can teach the
        # agent mid-turn that this model refuses list-type tool content.
        from agent.vision_message_prep import _provider_model_key
        if _provider_model_key(agent) in (getattr(agent, "_no_list_tool_content_models", None) or ()):
            tool_keep = 0
    if user_keep <= 0 and tool_keep <= 0:
        return
    if attached := replay_recent_images(api_messages, user_keep, tool_keep=tool_keep):
        logger.info("image_replay: re-attached %d earlier image(s) to the request", attached)
