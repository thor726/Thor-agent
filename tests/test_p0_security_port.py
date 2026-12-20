"""Focused tests for the P0 security port batch (upstream v1.0.7 audit)."""

import ipaddress

from agent.gemini_urls import (
    is_gemini_openai_compat_base_url,
    is_native_gemini_base_url,
    is_vertex_express_base_url,
)
from tools.url_safety import _floor_ipv4_readings, _is_always_blocked_ip, _is_blocked_ip


def test_gemini_hostname_must_match_exactly():
    assert is_native_gemini_base_url("https://generativelanguage.googleapis.com/v1beta")
    assert not is_native_gemini_base_url("https://generativelanguage.googleapis.com.evil.example/v1beta")
    assert not is_native_gemini_base_url("https://evil.example/generativelanguage.googleapis.com/v1beta")
    assert is_gemini_openai_compat_base_url("https://generativelanguage.googleapis.com/v1beta/openai")
    assert not is_gemini_openai_compat_base_url("https://generativelanguage.googleapis.com.evil.example/openai")
    assert is_vertex_express_base_url("https://us-central1-aiplatform.googleapis.com/v1")
    assert not is_vertex_express_base_url("https://aiplatform.googleapis.com.evil.example/v1")


def test_metadata_floor_sees_through_nat64_6to4_teredo():
    # 169.254.169.254 embedded in NAT64 well-known, 6to4, and Teredo server forms.
    assert _is_always_blocked_ip(ipaddress.ip_address("64:ff9b::a9fe:a9fe"))
    assert _is_always_blocked_ip(ipaddress.ip_address("2002:a9fe:a9fe::"))
    readings = _floor_ipv4_readings(ipaddress.ip_address("2001:0:a9fe:a9fe::"))
    assert ipaddress.ip_address("169.254.169.254") in readings
    # A public NAT64 target is classified by its embedded IPv4, not reserved space.
    assert not _is_blocked_ip(ipaddress.ip_address("64:ff9b::808:808"))


def test_prompt_expansion_is_unread():
    from tools.approval_detection import _may_expand_prompt_string

    assert _may_expand_prompt_string("echo ${a@P}")
    assert _may_expand_prompt_string("export PS4='x'; set -x")
    assert not _may_expand_prompt_string("echo ${a@Q}")


def test_ssh_remote_power_prompts_but_data_commands_do_not():
    from tools.approval_detection import DANGEROUS_PATTERNS_COMPILED

    matcher = next(m for m, d in DANGEROUS_PATTERNS_COMPILED if d == "shut down or reboot a remote host (ssh)")
    assert matcher.search("ssh db reboot")
    assert matcher.search("ssh -p 22 db sudo systemctl poweroff")
    assert not matcher.search("ssh db echo reboot")
    assert not matcher.search("ssh -G db")


def test_docker_host_mount_prompts():
    from tools.approval_detection import DANGEROUS_PATTERNS_COMPILED

    pats = [m for m, d in DANGEROUS_PATTERNS_COMPILED if "container with privileged" in d]
    assert pats and any(p.search("docker run --privileged alpine") for p in pats)
    assert any(p.search("docker run -v /:/host alpine") for p in pats)
    assert not any(p.search("docker run -v ./data:/data alpine") for p in pats)


def test_clone_all_excludes_proxy_tokens():
    from thor_cli.profiles import _CLONE_ALL_HISTORY_EXCLUDE_ROOT, PROFILE_CREDENTIAL_PATHS

    assert "proxy" in _CLONE_ALL_HISTORY_EXCLUDE_ROOT
    assert "proxy_token" in _CLONE_ALL_HISTORY_EXCLUDE_ROOT
    assert "proxy_token" in PROFILE_CREDENTIAL_PATHS
