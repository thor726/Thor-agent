"""``GET /api/model/recommended-default?provider=thor`` answers for the requested profile.

ThorHub has no tiers, so the recommendation always reports ``free_tier: False`` —
but the route still enters the requested profile's scope, so an unknown profile
answers 404 instead of the scope's silent default. Only the profile directory
is real; no account read is stubbed (the ThorHub recommendation does not read
the account tier).
"""

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient


@pytest.fixture()
def client(_isolate_thor_home, monkeypatch):
    from thor_cli import profiles as profiles_mod

    freebie = profiles_mod.get_profile_dir("freebie")
    freebie.mkdir(parents=True, exist_ok=True)
    (freebie / "config.yaml").write_text("model: {}\n", encoding="utf-8")

    from thor_cli.web_server import app, _SESSION_HEADER_NAME, _SESSION_TOKEN

    c = TestClient(app, raise_server_exceptions=False)
    c.headers[_SESSION_HEADER_NAME] = _SESSION_TOKEN
    return c


def test_thorhub_recommendation_reads_the_requested_profile(client):
    launch = client.get("/api/model/recommended-default", params={"provider": "thor"})
    named = client.get("/api/model/recommended-default",
                       params={"provider": "thor", "profile": "freebie"})
    unknown = client.get("/api/model/recommended-default",
                         params={"provider": "thor", "profile": "no-such-profile"})

    assert launch.status_code == named.status_code == 200
    assert launch.json()["provider"] == "thor"
    # ThorHub has no tiers: free_tier is always False, for any profile.
    assert launch.json()["free_tier"] is False
    assert named.json()["free_tier"] is False
    assert unknown.status_code == 404, unknown.text
    assert "no-such-profile" in unknown.json()["detail"]
