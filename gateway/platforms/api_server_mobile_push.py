"""Thor Mobile push endpoints of the API server: ``/api/mobile-push/*``.

Split out of ``gateway/platforms/api_server.py``: ``_http_routes`` binds
these handlers to the adapter behind its ``_check_auth`` (the gateway
session token the phone paired with in stage 1 is the credential).
Pairing state and the relay client live in ``gateway.mobile_push``; the
install key minted there never leaves this machine.
"""

import asyncio
import logging
from typing import Any

from aiohttp import web

from gateway import mobile_push

logger = logging.getLogger("gateway.platforms.api_server")


def _route(adapter, handler):
    async def _handler(request: web.Request) -> web.Response:
        auth_err = adapter._check_auth(request)
        if auth_err:
            return auth_err
        return await handler(adapter, request)

    return _handler


def _http_routes(adapter) -> list[tuple[str, str, Any]]:
    return [
        ("POST", "/api/mobile-push/pair", _route(adapter, handle_pair)),
        ("DELETE", "/api/mobile-push/pair", _route(adapter, handle_unpair)),
        ("GET", "/api/mobile-push/status", _route(adapter, handle_status)),
        ("PUT", "/api/mobile-push/prefs", _route(adapter, handle_prefs)),
        ("POST", "/api/mobile-push/test", _route(adapter, handle_test)),
    ]


def _error(message: str, status: int) -> web.Response:
    return web.json_response({"error": message}, status=status)


def _relay_error_response(exc: mobile_push.RelayError) -> web.Response:
    if exc.status == 409:
        return _error(str(exc), 409)
    return _error(str(exc), 502)


async def _json_body(request: web.Request) -> tuple[dict | None, web.Response | None]:
    try:
        body = await request.json()
    except ValueError:
        return None, _error("Request body must be a JSON object", 400)
    if not isinstance(body, dict):
        return None, _error("Request body must be a JSON object", 400)
    return body, None


async def handle_pair(adapter, request: web.Request) -> web.Response:
    """POST /api/mobile-push/pair — register the phone's FCM token."""
    body, err = await _json_body(request)
    if err is not None:
        return err
    fcm_token = mobile_push.validate_fcm_token(body.get("fcm_token"))
    if fcm_token is None:
        return _error("fcm_token is required", 400)
    relay_url = mobile_push.normalize_relay_url(body.get("relay_url"))
    if relay_url is None:
        return _error("relay_url must be an https URL", 400)
    device_name = mobile_push.validate_device_name(body.get("device_name"))
    if device_name is None:
        return _error("device_name must be a string", 400)
    prefs = mobile_push.validate_prefs(body.get("prefs"))
    if prefs is None:
        return _error("prefs must be a small JSON object", 400)
    try:
        status = await asyncio.to_thread(
            mobile_push.pair,
            fcm_token=fcm_token,
            relay_url=relay_url,
            device_name=device_name,
            prefs=prefs,
        )
    except mobile_push.RelayError as exc:
        return _relay_error_response(exc)
    return web.json_response(status)


async def handle_status(adapter, request: web.Request) -> web.Response:
    """GET /api/mobile-push/status — pairing state, no secrets."""
    return web.json_response(await asyncio.to_thread(mobile_push.public_status))


async def handle_prefs(adapter, request: web.Request) -> web.Response:
    """PUT /api/mobile-push/prefs — forward prefs to the relay."""
    body, err = await _json_body(request)
    if err is not None:
        return err
    prefs = mobile_push.validate_prefs(body.get("prefs"))
    if prefs is None or "prefs" not in body:
        return _error("prefs must be a small JSON object", 400)
    try:
        status = await asyncio.to_thread(mobile_push.update_prefs, prefs)
    except mobile_push.RelayError as exc:
        return _relay_error_response(exc)
    return web.json_response(status)


async def handle_test(adapter, request: web.Request) -> web.Response:
    """POST /api/mobile-push/test — one wake of kind ``test``."""
    if not await asyncio.to_thread(mobile_push.load_pairing):
        return _error("not paired", 409)
    sent = await asyncio.to_thread(mobile_push.wake, "test")
    if not sent:
        return _error("push relay did not accept the test wake", 502)
    return web.json_response({"ok": True, "kind": "test"})


async def handle_unpair(adapter, request: web.Request) -> web.Response:
    """DELETE /api/mobile-push/pair — drop relay install + local pairing."""
    result = await asyncio.to_thread(mobile_push.unpair)
    return web.json_response(result)


def wake_message_async(session_id) -> None:
    """Wake the paired phone after a completed session turn (best-effort)."""
    mobile_push.wake_async("message", session_id=session_id or None)
