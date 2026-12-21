"""Regression tests for the remaining P0 hardening batch (2026-12-21).

Custom/alias credential origin binding, MCP OAuth issuer binding, dashboard
one-use token exchange, Docker mount/PATH guard, storage reserve, and cron
script output cap / fail-closed reader.
"""
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))


# ---- 1. custom/alias routing ---------------------------------------------

def test_entry_credentials_origin_bound():
    from thor_cli.runtime_provider_custom import entry_credentials_allowed
    entry = {"base_url": "https://a.example/v1", "api_key": "key-a"}
    assert entry_credentials_allowed(entry, "https://a.example/other")
    assert not entry_credentials_allowed(entry, "https://b.example/v1")
    assert entry_credentials_allowed({"api_key": "k"}, "https://b.example/v1")


def test_aux_named_custom_key_not_sent_to_foreign_origin():
    from agent.auxiliary_client import _named_custom_api_key
    entry = {"name": "myep", "base_url": "https://a.example/v1", "api_key": "key-a-secret"}
    assert _named_custom_api_key(entry, "myep", "https://a.example/v1") == "key-a-secret"
    assert _named_custom_api_key(entry, "myep", "https://b.example/v1") == "no-key-required"


def test_builtin_env_key_not_sent_to_foreign_origin(monkeypatch):
    import thor_cli.runtime_provider as rp
    monkeypatch.setattr(rp, "resolve_api_key_provider_credentials",
                        lambda provider: {"api_key": "deepseek-env-key", "base_url": ""})
    pconfig = rp.PROVIDER_REGISTRY["deepseek"]
    foreign = rp._explicit_api_key_provider(
        "deepseek", pconfig, "deepseek", {}, "", "https://b.example/v1", None)
    assert foreign["api_key"] != "deepseek-env-key"
    same = rp._explicit_api_key_provider(
        "deepseek", pconfig, "deepseek", {}, "", pconfig.inference_base_url, None)
    assert same["api_key"] == "deepseek-env-key"


# ---- 2. MCP OAuth issuer binding ------------------------------------------

def test_client_secret_issuer_mismatch_refused():
    from tools.mcp_oauth_provider import enforce_client_secret_issuer
    ctx = SimpleNamespace(
        client_info=SimpleNamespace(issuer="https://a.example", client_secret="s3cret"),
        oauth_metadata=SimpleNamespace(issuer="https://b.example"),
        auth_server_url="https://b.example")
    with pytest.raises(Exception):
        enforce_client_secret_issuer(ctx)
    ctx.oauth_metadata.issuer = "https://a.example/"
    ctx.auth_server_url = "https://a.example"
    enforce_client_secret_issuer(ctx)  # same issuer: no raise


# ---- 3. dashboard one-use token -------------------------------------------

def test_dashboard_exchange_once_derived_session(tmp_path):
    from plugins.dashboard_auth.session_token import SessionTokenProvider
    provider = SessionTokenProvider(token="t" * 40, state_path=tmp_path / "state.json")
    assert provider.consume_bootstrap("wrong") is None  # wrong token burns nothing
    session = provider.consume_bootstrap("t" * 40)
    assert session is not None
    assert "t" * 40 not in session.access_token
    assert provider.consume_bootstrap("t" * 40) is None  # second exchange refused
    # Restart: a fresh provider over the same state still refuses.
    again = SessionTokenProvider(token="t" * 40, state_path=tmp_path / "state.json")
    assert again.consume_bootstrap("t" * 40) is None
    # Derived session verifies, refreshes, and revokes.
    assert provider.verify_session(access_token=session.access_token) is not None
    refreshed = provider.refresh_session(refresh_token=session.refresh_token)
    assert refreshed.access_token != session.access_token
    provider.revoke_session(refresh_token=session.refresh_token)
    assert provider.verify_session(access_token=refreshed.access_token) is None


def test_dashboard_one_use_burns_standing_legs(tmp_path):
    from plugins.dashboard_auth.session_token import SessionTokenProvider
    provider = SessionTokenProvider(token="u" * 40, one_use=True, state_path=tmp_path / "s.json")
    assert provider.verify_session(access_token="u" * 40) is not None
    assert provider.consume_bootstrap("u" * 40) is not None
    assert provider.verify_session(access_token="u" * 40) is None


# ---- 4. docker guard --------------------------------------------------------

@pytest.mark.parametrize("extra", [
    ["--privileged"], ["--cap-add", "SYS_ADMIN"], ["--cap-add=ALL"],
    ["--security-opt", "seccomp=unconfined"], ["--pid=host"], ["--ipc", "host"],
    ["--device=/dev/kvm"], ["--volumes-from", "other"], ["--network", "host"],
    ["--env-file", "/home/user/.env"], ["-v", "/:/host"], ["--volume=/etc:/etc"],
    ["--mount", "type=bind,source=/var/run/docker.sock,target=/sock"],
    ["-itv", "/root:/root"],
])
def test_docker_guard_denies(extra):
    from tools.environments.docker_guard import validate_user_docker_args
    with pytest.raises(ValueError):
        validate_user_docker_args(volumes=[], extra_args=extra, env={}, forward_env=[])


def test_docker_guard_denies_sensitive_volumes_and_allows_normal():
    from tools.environments.docker_guard import validate_user_docker_args
    home = os.path.expanduser("~")
    with pytest.raises(ValueError):
        validate_user_docker_args(volumes=[f"{home}:/home"], extra_args=[], env={}, forward_env=[])
    with pytest.raises(ValueError):
        validate_user_docker_args(volumes=[f"{home}/.ssh:/ssh"], extra_args=[], env={}, forward_env=[])
    env, forward, extra = validate_user_docker_args(
        volumes=["myvol:/data", "/srv/project:/workspace"],
        extra_args=["--gpus=all", "--add-host", "h:1.2.3.4", "--shm-size", "2g"],
        env={"PATH": "/workspace/bin:/opt/venv/bin:.:/usr/bin", "FOO": "bar"},
        forward_env=["PATH", "FOO"])
    assert extra == ["--gpus=all", "--add-host", "h:1.2.3.4", "--shm-size", "2g"]
    assert env["PATH"].startswith("/usr/local/sbin:")
    assert "/workspace/bin" not in env["PATH"] and "/opt/venv/bin" in env["PATH"]
    assert forward == ["FOO"]


def test_docker_fingerprint_covers_extra_args():
    from tools.environments.docker import _reuse_environment_fingerprint
    base = dict(image="img", mount_args=[], thor_home="/home/u/.thor")
    assert (_reuse_environment_fingerprint(**base, extra_args=[])
            != _reuse_environment_fingerprint(**base, extra_args=["--gpus=all"]))


# ---- 5. storage reserve -----------------------------------------------------

def test_storage_reserve_refuses_and_preserves(tmp_path, monkeypatch):
    import utils
    from collections import namedtuple
    usage = namedtuple("usage", "total used free")(10**10, 10**10 - 1000, 1000)
    monkeypatch.setattr(utils.files.shutil, "disk_usage", lambda p: usage)
    with pytest.raises(OSError):
        utils.ensure_storage_reserve(tmp_path, 5000)


def test_spillover_reserve_refusal_keeps_old_archive(tmp_path, monkeypatch):
    import tools.tool_result_storage as trs
    import utils
    monkeypatch.setenv("THOR_HOME", str(tmp_path))
    spill = trs.get_spillover_dir()
    spill.mkdir(parents=True)
    (spill / "keep.txt").write_text("old-archive")
    def refuse(path, needed, reserve_bytes=None):
        raise OSError(28, "not enough free space (test)")
    monkeypatch.setattr(utils, "ensure_storage_reserve", refuse)
    path, reason = trs._write_to_spillover_reason("x" * 1000, "keep.txt")
    assert path is None and "free space" in reason
    assert (spill / "keep.txt").read_text() == "old-archive"


# ---- 6. cron script output cap ----------------------------------------------

def test_cron_script_output_capped(tmp_path, monkeypatch):
    thor_home = tmp_path / ".thor"
    (thor_home / "scripts").mkdir(parents=True)
    (thor_home / "cron").mkdir()
    monkeypatch.setenv("THOR_HOME", str(thor_home))
    script = thor_home / "scripts" / "loud.py"
    script.write_text("import sys; sys.stdout.write('x' * 3_000_000); "
                      "sys.stderr.write('y' * 2_000_000)\n")
    from cron.scheduler_script import _run_job_script
    ok, out = _run_job_script("loud.py")
    assert ok
    assert "output truncated" in out and "sha256" in out
    assert len(out) < 1_200_000
