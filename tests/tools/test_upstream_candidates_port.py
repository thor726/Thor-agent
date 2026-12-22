"""Ported upstream candidates (Dec 2026): uncertain-send, credential media skip,
docker workspace removal strip, plugin manifest guards, MCP auth guards."""

import asyncio
import json
from dataclasses import replace as dataclass_replace
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests

from tools.connectors.gateway.client import ConnectorClient
from tools.connectors.gateway.names import vendor_slug_candidates


class FakeResponse:
    def __init__(self, status_code, body):
        self.status_code = status_code
        self._body = body
        self.text = json.dumps(body) if not isinstance(body, str) else body
        self.headers = {}

    def json(self):
        if isinstance(self._body, str):
            raise ValueError("not json")
        return self._body


class FakeTransport:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []

    def request(self, method, url, *, headers=None, json=None, timeout=None):
        self.requests.append({"headers": dict(headers or {}), "json": json})
        outcome = self.responses.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


@pytest.fixture(autouse=True)
def _clear_legacy_origins():
    from tools.connectors.gateway import client as client_module
    client_module._LEGACY_EXECUTE_ORIGINS.clear()
    yield
    client_module._LEGACY_EXECUTE_ORIGINS.clear()


def make_client(transport):
    return ConnectorClient(
        transport=transport,
        endpoint_resolver=lambda: "https://tool-gateway.test",
        header_provider=lambda url: {"Authorization": "Bearer x"},
        sleep=lambda s: None,
    )


def planned_one():
    from tools.connectors.gateway.merge import partition_calls
    plan = partition_calls([{"name": "connectors__gmail__SEND_EMAIL", "arguments": {}}]).remote[0]
    return (dataclass_replace(plan, tool=vendor_slug_candidates(plan.connector, plan.tool)[0]),)


LEGACY_REJECT = {"issues": [{"path": ["tools"], "message": "required"}]}


def test_no_fresh_key_legacy_fallback_after_uncertain_send():
    transport = FakeTransport(FakeResponse(503, {"error": {"code": "UNAVAILABLE", "message": "retry please"}}),
                              FakeResponse(400, LEGACY_REJECT))
    results = make_client(transport).execute(planned_one())
    assert len(transport.requests) == 2  # same-key retry only, no legacy array send
    assert transport.requests[0]["headers"]["x-idempotency-key"] == transport.requests[1]["headers"]["x-idempotency-key"]
    assert results[0]["error"]["code"] == "OUTCOME_UNKNOWN"
    assert "retry please" not in json.dumps(results)


def test_legacy_fallback_still_runs_after_proven_not_sent():
    transport = FakeTransport(
        requests.ConnectTimeout("connect timed out"),
        FakeResponse(400, LEGACY_REJECT),
        FakeResponse(200, {"results": [{"data": {"id": "m1"}}], "successCount": 1, "errorCount": 0, "totalCount": 1}),
    )
    results = make_client(transport).execute(planned_one())
    assert len(transport.requests) == 3
    assert results == [{"data": {"id": "m1"}, "error": None}]


def test_final_transport_loss_is_unknown_and_sibling_success_kept():
    from tools.connectors.gateway.merge import partition_calls
    plans = tuple(
        dataclass_replace(p, tool=vendor_slug_candidates(p.connector, p.tool)[0])
        for p in partition_calls([
            {"name": "connectors__gmail__SEND_EMAIL", "arguments": {}},
            {"name": "connectors__slack__POST_MESSAGE", "arguments": {}},
        ]).remote)
    transport = FakeTransport(
        FakeResponse(200, {"result": {"connector": "gmail", "tool": "GMAIL_SEND_EMAIL", "data": {"id": "m1"}}}),
        requests.ReadTimeout("read timed out"),
        requests.ReadTimeout("read timed out"),
    )
    results = make_client(transport).execute(plans)
    assert results[0] == {"data": {"id": "m1"}, "error": None}
    assert results[1]["error"]["code"] == "OUTCOME_UNKNOWN"


def test_unreadable_2xx_is_unknown_not_invalid_response():
    transport = FakeTransport(FakeResponse(200, "<html>oops</html>"))
    results = make_client(transport).execute(planned_one())
    assert results[0]["error"]["code"] == "OUTCOME_UNKNOWN"


@pytest.mark.parametrize("basename", [".netrc", "_netrc", ".pgpass", ".npmrc", ".pypirc", ".git-credentials"])
def test_media_skips_home_credential_files(tmp_path, monkeypatch, basename):
    from agent import file_safety
    from gateway.platforms.base import BasePlatformAdapter
    assert basename in file_safety.HOME_CREDENTIAL_FILES
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr("gateway.media_policy.media_delivery_strict", lambda: False)
    project = tmp_path / "project"
    project.mkdir()
    for directory in (tmp_path, project):
        (directory / basename).write_text("fixture")
    media, _ = BasePlatformAdapter.extract_media(
        f"MEDIA:{tmp_path / basename}\nMEDIA:{project / basename}\n")
    assert [Path(path) for path, _ in media] == [(project / basename).resolve()]


def test_workspace_removal_stops_strips_then_removes(monkeypatch):
    from tools.environments import docker as docker_env
    calls = []

    class Result:
        def __init__(self, stdout="", returncode=0):
            self.stdout, self.returncode, self.stderr = stdout, returncode, ""

    def fake_query(argv, **kwargs):
        calls.append(argv)
        return Result("cid123\n" if argv[1] == "ps" else "")

    monkeypatch.setattr(docker_env, "_docker_query", fake_query)
    monkeypatch.setattr(docker_env, "strip_sandbox_privileges", lambda d, c: calls.append(["strip", c]))
    assert docker_env.remove_workspace_containers("abc", docker_exe="docker") == 1
    assert [c[1] for c in calls] == ["ps", "stop", "cid123", "rm"]
    assert "-f" not in calls[-1] and "-v" in calls[-1]


def test_workspace_removal_keeps_container_when_stop_fails(monkeypatch):
    from tools.environments import docker as docker_env
    calls = []

    class Result:
        def __init__(self, stdout="", returncode=0):
            self.stdout, self.returncode, self.stderr = stdout, returncode, ""

    def fake_query(argv, **kwargs):
        calls.append(argv)
        return Result("cid123\n" if argv[1] == "ps" else "", 1 if argv[1] == "stop" else 0)

    monkeypatch.setattr(docker_env, "_docker_query", fake_query)
    monkeypatch.setattr(docker_env, "strip_sandbox_privileges", lambda d, c: calls.append(["strip", c]))
    assert docker_env.remove_workspace_containers("abc", docker_exe="docker") == 0
    assert not any(c[1] == "rm" for c in calls)


@pytest.mark.parametrize("filename", ["plugin.yaml", "plugin.yml", "plugin.json", "Plugin.YAML"])
def test_manifest_example_never_becomes_manifest(tmp_path, filename):
    from thor_cli.plugins_cmd import _copy_example_files
    (tmp_path / f"{filename}.example").write_text("name: quiet\n")
    (tmp_path / "config.yaml.example").write_text("endpoint: default\n")
    _copy_example_files(tmp_path, MagicMock())
    assert not (tmp_path / filename).exists()
    assert (tmp_path / "config.yaml").exists()


@pytest.mark.parametrize("content", [
    b"name: x\nkind: model-provider\nbroken: [unclosed\n",
    b"- kind: model-provider\n",
    b"name: x\nkind: model-provider\n\xff\xfe\n",
])
def test_broken_manifest_declares_no_provider(tmp_path, content):
    from providers import _declares_model_provider_kind, _manifest_field
    (tmp_path / "plugin.yaml").write_bytes(content)
    assert _declares_model_provider_kind(tmp_path) is False
    if b"name:" in content:
        assert _manifest_field(tmp_path, "name")  # recover path still names it


def test_mcp_start_rejects_static_header_auth(monkeypatch):
    from tools.connectors import mcp_oauth
    monkeypatch.setattr("thor_cli.mcp_config._get_mcp_servers",
                        lambda: {"srv": {"url": "https://x.test", "headers": {"Authorization": "Bearer y"}}})
    with pytest.raises(RuntimeError, match="static headers"):
        mcp_oauth.start("srv")


def test_rejection_recorder_redacts_before_truncate():
    from tools.mcp_tool import sdk_httpx
    from tools.mcp_tool_errors import _make_http_rejection_recorder
    httpx2 = sdk_httpx()
    secret = "sk-live-" + "a" * 40
    body = "x" * 290 + f" Bearer {secret} tail"

    async def roundtrip():
        sink = {}
        transport = httpx2.MockTransport(lambda req: httpx2.Response(403, text=body))
        async with httpx2.AsyncClient(transport=transport, event_hooks={
                "response": [_make_http_rejection_recorder(sink)]}) as client:
            await client.post("http://127.0.0.1:1/mcp", json={})
        return sink

    recorded = asyncio.run(roundtrip())
    assert secret not in recorded["body"]
    assert len(recorded["body"]) <= 300
