"""Settings › Subagents routes: ``delegation.backend`` and ``delegation.backends.*`` are read, validated and
written in the TARGET profile (``?profile=``). Real plugin directory registering real delegation providers, the
real loader and real config files under a temp home.
"""

from __future__ import annotations

import thor_yaml as yaml
import pytest

pytest.importorskip("fastapi")
from starlette.testclient import TestClient

ROUTES_PLUGIN = '''
from agent.delegation_provider import DelegationProvider


class _Routes(DelegationProvider):
    def __init__(self, name, route_keys=()):
        self._name = name
        self._route_keys = route_keys

    @property
    def name(self):
        return self._name

    @property
    def route_keys(self):
        return self._route_keys

    def route_task(self, task, config):
        return dict(config)


def register(ctx):
    ctx.register_delegation_provider(_Routes("model_map", ("daybreak", "", 3, "daybreak")))
    ctx.register_delegation_provider(_Routes("profile_routes"))
'''

SECRET = "sk-route-secret-0123456789abcdef"


@pytest.fixture
def homes(tmp_path, monkeypatch):
    from thor_cli import plugins as plugins_mod

    root = tmp_path / "thor_home"
    work = root / "profiles" / "work"
    plugin_dir = work / "plugins" / "routes"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "plugin.yaml").write_text(yaml.safe_dump({"name": "routes", "version": "1.0"}), encoding="utf-8")
    (plugin_dir / "__init__.py").write_text(ROUTES_PLUGIN, encoding="utf-8")
    (work / "config.yaml").write_text(yaml.safe_dump({
        "plugins": {"enabled": ["routes"]},
        "delegation": {"backend": "model_map", "backends": {"model_map": {"options": [
            {"name": "fast", "description": "Quick", "provider": "openrouter", "model": "m-fast", "api_key": SECRET,
             "request_overrides": {"extra_body": {"seed": 7}}},
            {"name": "deep", "description": "Careful", "provider": "anthropic", "model": "m-deep"},
        ], "default": "deep"}}},
    }), encoding="utf-8")
    # The launch profile saved a plugin backend it does not have: configured, but nothing can run it.
    (root / "config.yaml").write_text(yaml.safe_dump({"delegation": {"backend": "model_map"}}), encoding="utf-8")
    empty_bundled = tmp_path / "bundled"
    empty_bundled.mkdir()
    monkeypatch.setenv("THOR_HOME", str(root))
    monkeypatch.setattr(plugins_mod, "get_bundled_plugins_dir", lambda: empty_bundled)
    from agent import secret_scope
    from tui_gateway import launch_profile_policy as lpp
    monkeypatch.setattr(secret_scope, "_MULTIPLEX_ACTIVE", False)
    monkeypatch.setattr(lpp, "_snapshot", None)
    plugins_mod._reset_plugin_managers_for_tests()
    yield root, work
    plugins_mod._reset_plugin_managers_for_tests()


@pytest.fixture
def client(homes):
    from thor_cli.web_server import _SESSION_HEADER_NAME, _SESSION_TOKEN, app
    c = TestClient(app)
    c.headers[_SESSION_HEADER_NAME] = _SESSION_TOKEN
    return c


def _delegation(home) -> dict:
    return (yaml.safe_load((home / "config.yaml").read_text(encoding="utf-8")) or {}).get("delegation") or {}


def test_routing_reads_the_target_profile_and_never_returns_a_route_key(client):
    work = client.get("/api/delegation/routing?profile=work").json()
    assert {b["name"] for b in work["backends"]} == {"default", "model_map", "profile_routes"}
    assert (work["configured"], work["blocked_reason"]) == ("model_map", None)
    assert [o["name"] for o in work["model_map"]["options"]] == ["fast", "deep"]
    assert work["model_map"]["default"] == "deep"
    assert SECRET not in str(work) and work["model_map"]["options"][0]["api_key"]
    assert {"default", "work"} <= set(work["profiles"])

    # Core fails closed on a saved backend no plugin provides: the page must say why, not show Default.
    launch = client.get("/api/delegation/routing").json()
    assert [b["name"] for b in launch["backends"]] == ["default"]
    assert launch["configured"] == "model_map" and "not installed" in launch["blocked_reason"]


def test_a_backend_can_only_be_chosen_where_its_plugin_is_registered(client, homes):
    root, work = homes
    resp = client.put("/api/delegation/backend?profile=work", json={"backend": "profile_routes"})
    assert resp.status_code == 200, resp.text
    assert _delegation(work)["backend"] == "profile_routes"

    before = (root / "config.yaml").read_text(encoding="utf-8")
    resp = client.put("/api/delegation/backend", json={"backend": "profile_routes"})
    assert resp.status_code == 400
    assert "not installed" in resp.json()["detail"]
    assert (root / "config.yaml").read_text(encoding="utf-8") == before


@pytest.mark.parametrize(("path", "body"), [
    ("/api/delegation/backend", {"backend": "default"}),
    ("/api/delegation/backends/model_map", {"options": []}),
    ("/api/delegation/backends/profile_routes", {"profiles": []}),
])
def test_a_managed_install_refuses_every_routing_write_with_the_reason(client, homes, monkeypatch, path, body):
    """config.yaml of a package-manager-managed install is not ours: each write is a 409 naming the manager,
    never a silent ``ok`` over an untouched file."""
    _root, work = homes
    before = (work / "config.yaml").read_text(encoding="utf-8")
    monkeypatch.setenv("THOR_MANAGED", "nixos")
    resp = client.put(f"{path}?profile=work", json=body)
    assert resp.status_code == 409, resp.text
    assert "managed by nixos" in resp.json()["detail"] and "\n" not in resp.json()["detail"]
    assert (work / "config.yaml").read_text(encoding="utf-8") == before


@pytest.mark.parametrize(("options", "problem"), [
    ([{"name": "a", "description": "x", "provider": "p", "model": "m"},
      {"name": "a", "description": "y", "provider": "p", "model": "m"}], "unique"),
    ([{"name": "a", "provider": "p", "model": "m"}], "description"),
    ([{"name": "a", "description": "x", "model": "m"}], "provider"),
    ([{"name": "a", "description": "x", "provider": "p", "model": "m", "service_tier": "warp"}], "service tier"),
    ([{"name": "a", "description": "x", "provider": "p", "model": "m", "reasoning_effort": "huge"}], "reasoning"),
])
def test_invalid_model_routes_are_refused_before_anything_is_written(client, homes, options, problem):
    _root, work = homes
    before = (work / "config.yaml").read_text(encoding="utf-8")
    resp = client.put("/api/delegation/backends/model_map?profile=work", json={"options": options})
    assert resp.status_code == 400
    assert problem in resp.json()["detail"]
    assert (work / "config.yaml").read_text(encoding="utf-8") == before


def test_saving_model_routes_replaces_the_block_and_keeps_the_stored_key(client, homes):
    root, work = homes
    shown = client.get("/api/delegation/routing?profile=work").json()["model_map"]["options"][0]
    # Rename and edit "fast" as the renderer would (preview key and untouched fields sent back, the old name in
    # original_name), delete "deep", add "local".
    body = {"options": [{**shown, "name": "speedy", "original_name": "fast", "model": "m-faster",
                         "reasoning_effort": "low"},
                        {"name": "local", "description": "Private", "base_url": "http://127.0.0.1:8080/v1",
                         "model": "qwen", "service_tier": "fast"}],
            "default": "local"}
    resp = client.put("/api/delegation/backends/model_map?profile=work", json=body)
    assert resp.status_code == 200, resp.text
    assert SECRET not in resp.text

    block = _delegation(work)["backends"]["model_map"]
    assert block["default"] == "local"
    assert [o["name"] for o in block["options"]] == ["speedy", "local"]
    assert block["options"][0] == {"name": "speedy", "description": "Quick", "provider": "openrouter",
                                   "model": "m-faster", "reasoning_effort": "low", "api_key": SECRET,
                                   "request_overrides": {"extra_body": {"seed": 7}}}
    assert "backends" not in _delegation(root)


def test_routing_lists_each_backends_declared_route_keys(client):
    backends = {b["name"]: b["route_keys"] for b in client.get("/api/delegation/routing?profile=work").json()["backends"]}
    # Blank, non-string and repeated declarations are dropped; a backend that declares nothing lists nothing.
    assert backends == {"default": [], "model_map": ["daybreak"], "profile_routes": []}


def test_a_declared_route_key_round_trips_and_removing_it_turns_it_off(client, homes):
    _root, work = homes
    route = {"name": "daybreak", "description": "Sol, reduced guardrails", "provider": "openai-codex",
             "model": "gpt-6-sol", "service_tier": "fast"}
    resp = client.put("/api/delegation/backends/model_map?profile=work", json={"options": [{**route, "daybreak": True}]})
    assert resp.status_code == 200, resp.text
    assert _delegation(work)["backends"]["model_map"]["options"][0]["daybreak"] is True
    # Re-saving what the renderer was shown keeps it (an unrelated edit must never silently drop it).
    shown = client.get("/api/delegation/routing?profile=work").json()["model_map"]["options"]
    resp = client.put("/api/delegation/backends/model_map?profile=work",
                      json={"options": [{**shown[0], "original_name": "daybreak", "reasoning_effort": "high"}]})
    assert resp.status_code == 200, resp.text
    assert _delegation(work)["backends"]["model_map"]["options"][0]["daybreak"] is True
    # The editor turns it off by leaving the key out.
    assert client.put("/api/delegation/backends/model_map?profile=work", json={"options": [route]}).status_code == 200
    assert "daybreak" not in _delegation(work)["backends"]["model_map"]["options"][0]


def test_an_undeclared_key_survives_only_an_untouched_round_trip(client, homes):
    _root, work = homes
    stored = {"name": "deep", "description": "Careful", "provider": "anthropic", "model": "m-deep", "legacy": {"a": 1}}
    assert client.put("/api/delegation/backends/model_map?profile=work", json={"options": [stored]}).status_code == 200
    # A key nobody stored (no backend declares it) is dropped, however the renderer sends it.
    assert "legacy" not in _delegation(work)["backends"]["model_map"]["options"][0]

    block = _delegation(work)
    block["backends"]["model_map"]["options"][0]["legacy"] = {"a": 1}  # hand-written in config.yaml
    (work / "config.yaml").write_text(yaml.safe_dump({"plugins": {"enabled": ["routes"]}, "delegation": block}),
                                      encoding="utf-8")
    shown = client.get("/api/delegation/routing?profile=work").json()["model_map"]["options"][0]
    resp = client.put("/api/delegation/backends/model_map?profile=work",
                      json={"options": [{**shown, "original_name": "deep", "model": "m-deeper"}]})
    assert resp.status_code == 200, resp.text
    assert _delegation(work)["backends"]["model_map"]["options"][0]["legacy"] == {"a": 1}
    changed = {**shown, "legacy": {"a": 2}}
    assert client.put("/api/delegation/backends/model_map?profile=work", json={"options": [changed]}).status_code == 200
    assert "legacy" not in _delegation(work)["backends"]["model_map"]["options"][0]


def test_a_null_extra_key_is_a_value_and_leaving_it_out_removes_it(client, homes):
    _root, work = homes
    route = {"name": "deep", "description": "Careful", "provider": "anthropic", "model": "m-deep"}

    def save(**extra):
        resp = client.put("/api/delegation/backends/model_map?profile=work", json={"options": [{**route, **extra}]})
        assert resp.status_code == 200, resp.text
        return _delegation(work)["backends"]["model_map"]["options"][0]

    # A declared key sent as null is kept as sent; leaving it out removes it.
    assert save(daybreak=None) == {**route, "daybreak": None}
    assert "daybreak" not in save()

    # A stored null in an undeclared key survives a save that sends it back, and goes when the save leaves it out.
    block = _delegation(work)
    block["backends"]["model_map"]["options"][0]["legacy"] = None  # hand-written in config.yaml
    (work / "config.yaml").write_text(yaml.safe_dump({"plugins": {"enabled": ["routes"]}, "delegation": block}),
                                      encoding="utf-8")
    assert save(legacy=None) == {**route, "legacy": None}
    assert "legacy" not in save()


def test_profile_routes_only_name_existing_profiles(client, homes):
    _root, work = homes
    before = (work / "config.yaml").read_text(encoding="utf-8")
    resp = client.put("/api/delegation/backends/profile_routes?profile=work",
                      json={"profiles": [{"name": "ghost"}]})
    assert resp.status_code == 400 and "does not exist" in resp.json()["detail"]
    assert (work / "config.yaml").read_text(encoding="utf-8") == before

    resp = client.put("/api/delegation/backends/profile_routes?profile=work",
                      json={"profiles": [{"name": "default", "description": "  The main one  "}], "default": "default"})
    assert resp.status_code == 200, resp.text
    assert _delegation(work)["backends"]["profile_routes"] == {
        "profiles": [{"name": "default", "description": "The main one"}], "default": "default"}



def _write_work_routes(work, options, default="fast"):
    (work / "config.yaml").write_text(yaml.safe_dump({
        "plugins": {"enabled": ["routes"]},
        "delegation": {"backend": "model_map", "backends": {"model_map": {
            "options": options, "default": default,
        }}},
    }), encoding="utf-8")


def _stored_fallbacks(work, route=0):
    return _delegation(work)["backends"]["model_map"]["options"][route]["fallback_providers"]


def test_fallback_api_keys_are_redacted_and_survive_reorder_removal_and_clear(client, homes, monkeypatch):
    """GET and PUT never expose expanded or raw fallback api_keys; reordering, reordering again from the
    PUT response, removing rows above keyed ones and clearing to [] preserve raw ${VAR} and literal keys."""
    from thor_cli.web_routers._common import is_redacted_credential_preview

    _root, work = homes
    expanded = "synthetic-expanded-token-aaaa1111"
    literal = "synthetic-literal-token-bbbb2222"
    (work / ".env").write_text(
        f"FB_TEST_REF={expanded}\nFB_TEST_URL=https://gw.example/v1\n", encoding="utf-8")
    monkeypatch.setenv("FB_TEST_REF", expanded)
    monkeypatch.setenv("FB_TEST_URL", "https://gw.example/v1")
    _write_work_routes(work, [{
        "name": "fast", "description": "Quick", "provider": "openrouter", "model": "m-fast",
        "fallback_providers": [
            {"provider": "openai", "model": "m-a"},
            {"provider": "custom", "model": "m-b", "base_url": "${FB_TEST_URL}", "api_key": "${FB_TEST_REF}"},
            {"provider": "custom", "model": "m-c", "base_url": "https://other.example/v1", "api_key": literal},
        ],
    }])

    shown = client.get("/api/delegation/routing?profile=work").json()["model_map"]["options"][0]
    for forbidden in (expanded, "${FB_TEST_REF}", literal):
        assert forbidden not in str(shown)
    fbs = shown["fallback_providers"]
    assert fbs[1]["base_url"] == "${FB_TEST_URL}"  # raw template, not expanded
    assert is_redacted_credential_preview(fbs[1]["api_key"])
    assert is_redacted_credential_preview(fbs[2]["api_key"])

    resp = client.put("/api/delegation/backends/model_map?profile=work",
                      json={"options": [{**shown, "original_name": "fast",
                                         "fallback_providers": [fbs[1], fbs[2], fbs[0]]}]})
    assert resp.status_code == 200, resp.text
    for forbidden in (expanded, "${FB_TEST_REF}", literal):
        assert forbidden not in resp.text
    stored = _stored_fallbacks(work)
    assert [f["model"] for f in stored] == ["m-b", "m-c", "m-a"]
    assert stored[0]["api_key"] == "${FB_TEST_REF}" and stored[0]["base_url"] == "${FB_TEST_URL}"
    assert stored[1]["api_key"] == literal

    # Reorder again from the cached PUT response, then drop the row above the keyed rows, then clear.
    cached = resp.json()["model_map"]["options"][0]
    cfbs = cached["fallback_providers"]
    resp = client.put("/api/delegation/backends/model_map?profile=work",
                      json={"options": [{**cached, "original_name": "fast",
                                         "fallback_providers": [cfbs[2], cfbs[1], cfbs[0]]}]})
    assert resp.status_code == 200, resp.text
    stored = _stored_fallbacks(work)
    assert [f["model"] for f in stored] == ["m-a", "m-c", "m-b"]
    assert stored[1]["api_key"] == literal and stored[2]["api_key"] == "${FB_TEST_REF}"

    cached = resp.json()["model_map"]["options"][0]
    cfbs = cached["fallback_providers"]
    resp = client.put("/api/delegation/backends/model_map?profile=work",
                      json={"options": [{**cached, "original_name": "fast",
                                         "fallback_providers": [cfbs[1], cfbs[2]]}]})
    assert resp.status_code == 200, resp.text
    stored = _stored_fallbacks(work)
    assert [f["api_key"] for f in stored] == [literal, "${FB_TEST_REF}"]

    cached = resp.json()["model_map"]["options"][0]
    resp = client.put("/api/delegation/backends/model_map?profile=work",
                      json={"options": [{**cached, "original_name": "fast", "fallback_providers": []}]})
    assert resp.status_code == 200, resp.text
    assert _stored_fallbacks(work) == []


def test_fallback_key_survives_model_change_and_rename_but_never_transplants(client, homes, monkeypatch):
    """A model-only change and a route rename (original_name) keep the stored fallback api_key; switching
    provider or base_url, a brand-new route, or another route's preview fails closed with 400 and leaves
    config.yaml byte-identical."""
    _root, work = homes
    (work / ".env").write_text("FB_GW_KEY=synthetic-gw-token-1111\n", encoding="utf-8")
    monkeypatch.setenv("FB_GW_KEY", "synthetic-gw-token-1111")
    _write_work_routes(work, [
        {"name": "fast", "description": "Quick", "provider": "openrouter", "model": "m-fast",
         "fallback_providers": [{"provider": "custom", "model": "m-old",
                                 "base_url": "https://gw1.example/v1", "api_key": "${FB_GW_KEY}"}]},
        {"name": "deep", "description": "Careful", "provider": "anthropic", "model": "m-deep",
         "fallback_providers": [{"provider": "custom", "model": "m-old",
                                 "base_url": "https://gw1.example/v1",
                                 "api_key": "synthetic-deep-token-3333"}]},
    ])
    shown = client.get("/api/delegation/routing?profile=work").json()["model_map"]["options"]
    fb = shown[0]["fallback_providers"][0]

    resp = client.put("/api/delegation/backends/model_map?profile=work", json={"options": [
        {**shown[0], "name": "speedy", "original_name": "fast",
         "fallback_providers": [{**fb, "model": "m-new"}]},
        {**shown[1], "original_name": "deep"},
    ], "default": "speedy"})
    assert resp.status_code == 200, resp.text
    stored_fb = _stored_fallbacks(work)[0]
    assert stored_fb["model"] == "m-new" and stored_fb["api_key"] == "${FB_GW_KEY}"

    shown = resp.json()["model_map"]["options"]
    fb = shown[0]["fallback_providers"][0]
    before = (work / "config.yaml").read_bytes()
    attempts = [
        # Provider switch carrying the preview.
        [{**shown[0], "original_name": "speedy", "fallback_providers": [{**fb, "provider": "openai"}]},
         {**shown[1], "original_name": "deep"}],
        # Endpoint switch carrying the preview.
        [{**shown[0], "original_name": "speedy",
          "fallback_providers": [{**fb, "base_url": "https://gw2.example/v1"}]},
         {**shown[1], "original_name": "deep"}],
        # A brand-new route has no stored key to restore from.
        [{**shown[0], "original_name": "speedy"}, {**shown[1], "original_name": "deep"},
         {"name": "brandnew", "description": "New", "provider": "openrouter", "model": "m-x",
          "fallback_providers": [fb]}],
        # Another route's preview does not restore inside this route, same endpoint and model.
        [{**shown[0], "original_name": "speedy"},
         {**shown[1], "original_name": "deep", "fallback_providers": [fb]}],
        # The same preview twice: a stored key is consumed only once.
        [{**shown[0], "original_name": "speedy", "fallback_providers": [fb, fb]},
         {**shown[1], "original_name": "deep"}],
    ]
    for options in attempts:
        resp = client.put("/api/delegation/backends/model_map?profile=work",
                          json={"options": options, "default": "speedy"})
        assert resp.status_code == 400, resp.text
        assert (work / "config.yaml").read_bytes() == before


@pytest.mark.parametrize(("stored", "picked"), [
    ("custom:Gateway", "gateway"),
    ("gateway", "custom:gateway"),
    ("custom", "custom:box"),
])
def test_fallback_key_survives_re_picking_the_same_provider_under_its_catalog_name(client, homes, stored, picked):
    """``custom:<key>``, ``<key>`` and a bare ``custom`` row on the same endpoint are one provider to the
    editor; re-picking it (endpoint differing only in case/trailing slash) keeps the stored key."""
    _root, work = homes
    _write_work_routes(work, [{
        "name": "fast", "description": "Quick", "provider": "openrouter", "model": "m-fast",
        "fallback_providers": [{"provider": stored, "model": "m", "base_url": "https://Box.example/v1/",
                                "api_key": "synthetic-box-token-12345678"}],
    }])
    shown = client.get("/api/delegation/routing?profile=work").json()["model_map"]["options"][0]
    fb = shown["fallback_providers"][0]
    resp = client.put("/api/delegation/backends/model_map?profile=work", json={
        "options": [{**shown, "original_name": "fast",
                     "fallback_providers": [{**fb, "provider": picked,
                                             "base_url": "https://box.example/v1"}]}]})
    assert resp.status_code == 200, resp.text
    stored_fb = _stored_fallbacks(work)[0]
    assert stored_fb["provider"] == picked
    assert stored_fb["api_key"] == "synthetic-box-token-12345678"


def test_an_untouched_hand_written_fallback_without_an_endpoint_keeps_its_key(client, homes):
    _root, work = homes
    _write_work_routes(work, [{
        "name": "fast", "description": "Quick", "provider": "openrouter", "model": "m-fast",
        "fallback_providers": [{"model": "m", "api_key": "synthetic-noep-token-1234"}],
    }])
    shown = client.get("/api/delegation/routing?profile=work").json()["model_map"]["options"][0]
    assert "synthetic-noep-token-1234" not in str(shown)
    resp = client.put("/api/delegation/backends/model_map?profile=work",
                      json={"options": [{**shown, "original_name": "fast"}]})
    assert resp.status_code == 200, resp.text
    assert _stored_fallbacks(work)[0] == {"model": "m", "api_key": "synthetic-noep-token-1234"}


def test_a_hand_written_dict_fallback_is_redacted_and_restores_as_a_list(client, homes):
    _root, work = homes
    _write_work_routes(work, [{
        "name": "fast", "description": "Quick", "provider": "openrouter", "model": "m-fast",
        "fallback_providers": {"provider": "custom", "model": "m", "base_url": "https://gw.example/v1",
                               "api_key": "synthetic-dict-token-1234"},
    }])
    shown = client.get("/api/delegation/routing?profile=work").json()["model_map"]["options"][0]
    assert "synthetic-dict-token-1234" not in str(shown)
    fb = shown["fallback_providers"]
    resp = client.put("/api/delegation/backends/model_map?profile=work", json={
        "options": [{**shown, "original_name": "fast", "fallback_providers": [fb]}]})
    assert resp.status_code == 200, resp.text
    assert _stored_fallbacks(work)[0]["api_key"] == "synthetic-dict-token-1234"


def test_a_new_fallback_key_is_trimmed_and_empty_or_non_string_clears_it(client, homes):
    from thor_cli.web_routers._common import is_redacted_credential_preview

    _root, work = homes
    _write_work_routes(work, [{
        "name": "fast", "description": "Quick", "provider": "openrouter", "model": "m-fast",
        "fallback_providers": [{"provider": "custom", "model": "m", "base_url": "https://gw.example/v1",
                                "api_key": 12345678}],
    }])
    shown = client.get("/api/delegation/routing?profile=work").json()["model_map"]["options"][0]
    fb = shown["fallback_providers"][0]
    assert is_redacted_credential_preview(fb["api_key"])  # a stored non-string is never shown verbatim

    def save(key):
        resp = client.put("/api/delegation/backends/model_map?profile=work", json={
            "options": [{**shown, "original_name": "fast",
                         "fallback_providers": [{**fb, "api_key": key}]}]})
        assert resp.status_code == 200, resp.text
        return resp, _stored_fallbacks(work)[0]

    resp, stored_fb = save("  synthetic-new-token-9999  ")
    assert stored_fb["api_key"] == "synthetic-new-token-9999"
    assert "synthetic-new-token-9999" not in resp.text
    for cleared in ("", "   ", None, 12345, ["x"], {"k": "v"}):
        _resp, stored_fb = save(cleared)
        assert "api_key" not in stored_fb


def test_duplicate_fallback_endpoints_match_safely_and_fail_closed_when_ambiguous(client, homes, monkeypatch):
    """Duplicate endpoints with distinct models or distinct previews reorder safely; identical stored keys
    dedupe cleanly; truly ambiguous colliding-preview keys fail closed instead of guessing by position."""
    _root, work = homes
    (work / ".env").write_text("FB_K1=synthetic-k1-val\nFB_K2=synthetic-k2-val\n", encoding="utf-8")
    monkeypatch.setenv("FB_K1", "synthetic-k1-val")
    monkeypatch.setenv("FB_K2", "synthetic-k2-val")

    def route(fallbacks):
        return [{"name": "fast", "description": "Quick", "provider": "openrouter", "model": "m-fast",
                 "fallback_providers": fallbacks}]

    def shown_fbs():
        shown = client.get("/api/delegation/routing?profile=work").json()["model_map"]["options"][0]
        return shown, shown["fallback_providers"]

    def put(shown, fallbacks):
        return client.put("/api/delegation/backends/model_map?profile=work", json={
            "options": [{**shown, "original_name": "fast", "fallback_providers": fallbacks}]})

    # 1) Same (provider, base_url), different models, short templates sharing one preview.
    _write_work_routes(work, route([
        {"provider": "custom", "model": "m1", "base_url": "https://gw.example/v1", "api_key": "${FB_K1}"},
        {"provider": "custom", "model": "m2", "base_url": "https://gw.example/v1", "api_key": "${FB_K2}"},
    ]))
    shown, fbs = shown_fbs()
    assert fbs[0]["api_key"] == fbs[1]["api_key"]  # previews collide
    resp = put(shown, [fbs[1], fbs[0]])
    assert resp.status_code == 200, resp.text
    assert [(f["model"], f["api_key"]) for f in _stored_fallbacks(work)] == [("m2", "${FB_K2}"), ("m1", "${FB_K1}")]

    # Changing only one model while the other stays exact resolves the remaining key unambiguously.
    shown = resp.json()["model_map"]["options"][0]
    fbs = shown["fallback_providers"]
    resp = put(shown, [fbs[0], {**fbs[1], "model": "m3"}])
    assert resp.status_code == 200, resp.text
    assert [(f["model"], f["api_key"]) for f in _stored_fallbacks(work)] == [("m2", "${FB_K2}"), ("m3", "${FB_K1}")]

    # Changing both models at once with colliding previews is ambiguous: 400, file untouched.
    shown = resp.json()["model_map"]["options"][0]
    fbs = shown["fallback_providers"]
    before = (work / "config.yaml").read_bytes()
    resp = put(shown, [{**fbs[0], "model": "m4"}, {**fbs[1], "model": "m5"}])
    assert resp.status_code == 400
    assert (work / "config.yaml").read_bytes() == before

    # 2) Identical rows with the same raw key succeed (each stored copy consumed once).
    _write_work_routes(work, route([
        {"provider": "custom", "model": "m1", "base_url": "https://gw.example/v1", "api_key": "${FB_K1}"},
        {"provider": "custom", "model": "m1", "base_url": "https://gw.example/v1", "api_key": "${FB_K1}"},
    ]))
    shown, fbs = shown_fbs()
    resp = put(shown, fbs)
    assert resp.status_code == 200, resp.text
    assert [f["api_key"] for f in _stored_fallbacks(work)] == ["${FB_K1}", "${FB_K1}"]

    # 3) Identical rows, different keys, distinct previews: reorder follows the preview.
    _write_work_routes(work, route([
        {"provider": "custom", "model": "m1", "base_url": "https://gw.example/v1",
         "api_key": "synthetic-alpha-token-1111"},
        {"provider": "custom", "model": "m1", "base_url": "https://gw.example/v1",
         "api_key": "synthetic-bravo-token-2222"},
    ]))
    shown, fbs = shown_fbs()
    resp = put(shown, [fbs[1], fbs[0]])
    assert resp.status_code == 200, resp.text
    assert [f["api_key"] for f in _stored_fallbacks(work)] == [
        "synthetic-bravo-token-2222", "synthetic-alpha-token-1111"]

    # 4) Identical rows, different keys, colliding previews: ambiguous, fail closed.
    _write_work_routes(work, route([
        {"provider": "custom", "model": "m1", "base_url": "https://gw.example/v1", "api_key": "${FB_K1}"},
        {"provider": "custom", "model": "m1", "base_url": "https://gw.example/v1", "api_key": "${FB_K2}"},
    ]))
    shown, fbs = shown_fbs()
    before = (work / "config.yaml").read_bytes()
    resp = put(shown, [fbs[1], fbs[0]])
    assert resp.status_code == 400
    assert (work / "config.yaml").read_bytes() == before
