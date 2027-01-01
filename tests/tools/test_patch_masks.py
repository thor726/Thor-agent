"""What ``patch`` returns hides what ``read_file`` hides.

``read_file`` masked credentials, but patch sent the same lines back
unmasked: in the "Did you mean" hint, in the list of several matches, and
in the diff after an edit. Editing next to a key was enough to expose it.
All secrets here are synthetic.
"""

import json
import time

import pytest

from agent.redact import redact_sensitive_text
from agent.redact_vault_values import register_vault_redaction_value
from tools.file_tools import patch_tool

FAKE_KEY = "sk-" + "proj-" + "Zq8" * 14
OTHER_KEY = "sk-" + "proj-" + "Wk5" * 14
FAKE_OPAQUE = "4c1d9e7a" + "b2f60835d1e4a9c7b6f30218"
SECRET_MASK = "«redacted-secret»"
SK_MASK = "«redacted:sk-…»"
RETURNED = [
    ("settings.ini", "  api_key: {}", FAKE_KEY),
    (".env", "SERVICE_API_TOKEN={}", FAKE_OPAQUE),
]
MISS = "qqqzzz wwwxxx jjjkkk\nvvvbbb nnnmmm"
BEGIN, END = (f"-----{word} RSA PRIVATE KEY-----" for word in ("BEGIN", "END"))


@pytest.fixture(autouse=True)
def _workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("TERMINAL_ENV", "local")
    monkeypatch.setenv("TERMINAL_CWD", str(tmp_path))
    monkeypatch.setenv("THOR_HOME", str(tmp_path / ".thor"))


def _patch(path, old: str, new: str, mode: str) -> dict:
    if mode == "replace":
        return json.loads(
            patch_tool(mode="replace", path=str(path), old_string=old, new_string=new)
        )
    rows = [f"-{line}" for line in old.split("\n")] + [
        f"+{line}" for line in new.split("\n")
    ]
    body = "\n".join(
        ["*** Begin Patch", f"*** Update File: {path}", "@@ @@", *rows, "*** End Patch"]
    )
    return json.loads(patch_tool(mode="patch", patch=body))


def _v4a(*rows: str) -> dict:
    return json.loads(
        patch_tool(
            mode="patch", patch="\n".join(["*** Begin Patch", *rows, "*** End Patch"])
        )
    )


def _settings(tmp_path, name: str, line: str, copies: int = 1):
    target = tmp_path / name
    target.write_bytes(
        (f"# service settings for staging\n{line}\nlevel: 1\n" * copies).encode()
    )
    return target


def _as_read(target) -> list[str]:
    """The file's lines as read_file's redactor shows them (read_file itself
    refuses a .env)."""
    text = target.read_text(encoding="utf-8")
    return redact_sensitive_text(
        text, file_read=True, secret_file=target.name == ".env"
    ).split("\n")


@pytest.mark.parametrize("mode", ["replace", "patch"])
@pytest.mark.parametrize("name, line, value", RETURNED, ids=["config", "env"])
def test_a_no_match_hint_hides_secrets(tmp_path, mode, name, line, value):
    target = _settings(tmp_path, name, line.format(value))
    shown = _as_read(target)[1]
    assert value not in shown

    error = _patch(target, "# service settings for production\n" + MISS, "x", mode)[
        "error"
    ]
    assert "Did you mean" in error and value not in error
    assert f"   2| {shown}\n   3| level: 1" in error

    error = _patch(target, "\t" + line.format(value).strip() + "\n" + MISS, "x", mode)[
        "error"
    ]
    assert "file has:" in error and value not in error


@pytest.mark.parametrize("mode", ["replace", "patch"])
@pytest.mark.parametrize("name, line, value", RETURNED, ids=["config", "env"])
def test_a_list_of_matches_hides_secrets(tmp_path, mode, name, line, value):
    target = _settings(tmp_path, name, line.format(value), copies=2)
    shown = _as_read(target)[1].strip()

    error = _patch(target, line.format(value), "x", mode)["error"]
    assert "Matches:" in error and value not in error
    assert f"L2: {shown}" in error and f"L5: {shown}" in error


def test_a_long_match_line_is_hidden_before_it_is_cut(tmp_path):
    target = _settings(
        tmp_path, "notes.txt", "note " + "word " * 12 + FAKE_KEY, copies=2
    )
    error = _patch(target, "note word", "x", "replace")["error"]
    assert "L2: note word" in error and "Zq8" not in error


@pytest.mark.parametrize("mode", ["replace", "patch"])
@pytest.mark.parametrize("name, line, value", RETURNED, ids=["config", "env"])
def test_a_diff_hides_secrets_and_keeps_its_shape(tmp_path, mode, name, line, value):
    target = _settings(tmp_path, name, line.format(value))
    shown = _as_read(target)[1]

    result = _patch(target, "level: 1", "level: 2", mode)
    assert result["success"] and value not in result["diff"]
    assert result["diff"].split("\n", 2)[2] == (
        f"@@ -1,3 +1,3 @@\n # service settings for staging\n {shown}\n"
        "-level: 1\n+level: 2\n"
    )
    assert value in target.read_text(encoding="utf-8")


@pytest.mark.parametrize("mode", ["replace", "patch"])
def test_a_changed_key_shows_both_sides_hidden(tmp_path, mode):
    target = tmp_path / "config.yaml"
    target.write_bytes(
        f"name: demo\r\napi_key: {FAKE_KEY}\r\nlast: {FAKE_KEY}".encode()
    )

    diff = _patch(target, f"api_key: {FAKE_KEY}", f"api_key: {OTHER_KEY}", mode)[
        "diff"
    ]
    assert FAKE_KEY not in diff and OTHER_KEY not in diff
    assert diff.split("\n", 2)[2] == (
        f"@@ -1,3 +1,3 @@\n name: demo\r\n-api_key: {SK_MASK}\r\n"
        f"+api_key: {SK_MASK}\r\n last: {SK_MASK}"
    )
    assert OTHER_KEY.encode() in target.read_bytes()


def test_diffs_of_added_and_deleted_files_hide_secrets(tmp_path):
    target = tmp_path / ".env"
    diff = _v4a(
        f"*** Add File: {target}", f"+SERVICE_API_TOKEN={FAKE_OPAQUE}", "+level: 1"
    )["diff"]
    assert FAKE_OPAQUE not in diff and diff.endswith("\n+level: 1")
    assert f"+SERVICE_API_TOKEN={SECRET_MASK}" in diff
    assert FAKE_OPAQUE in target.read_text(encoding="utf-8")

    diff = _v4a(f"*** Delete File: {target}")["diff"]
    assert FAKE_OPAQUE not in diff
    assert f"-SERVICE_API_TOKEN={SECRET_MASK}" in diff


def test_deleting_a_link_to_a_secret_file_hides_secrets(tmp_path):
    target = tmp_path / ".env"
    target.write_text(f"SERVICE_API_TOKEN={FAKE_OPAQUE}\nlevel: 1\n", encoding="utf-8")
    link = tmp_path / "notes.txt"
    link.symlink_to(target)

    diff = _v4a(f"*** Delete File: {link}")["diff"]
    assert FAKE_OPAQUE not in diff
    assert f"-SERVICE_API_TOKEN={SECRET_MASK}" in diff


@pytest.mark.parametrize("mode", ["replace", "patch"])
def test_the_middle_of_a_private_key_stays_hidden(tmp_path, mode):
    body = [
        f"MIIEpAIBAAKCAQEA{n:02d}" + "x9f8e7d6c5b4a39281706f5e4d3c2b1a0ABCDEFGH"
        for n in range(20)
    ]
    body[12] = body[8]
    target = tmp_path / "notes.txt"
    target.write_bytes("\n".join(["head", BEGIN, *body, END, "tail", ""]).encode())

    def hidden(text: str) -> bool:
        return "[REDACTED PRIVATE KEY]" in text and "MIIEpAIBAAKCAQEA" not in text

    error = _patch(target, body[10] + "ZZ\n" + MISS, "x", mode)["error"]
    assert hidden(error) and "  13| [REDACTED PRIVATE KEY]" in error
    error = _patch(target, body[8], "x", mode)["error"]
    assert hidden(error) and "L11: [REDACTED PRIVATE KEY]" in error
    diff = _patch(target, body[10], "edited", mode)["diff"]
    assert hidden(diff) and "@@ -10,7 +10,7 @@" in diff
    assert len(diff.splitlines()) == 11
    assert "edited" in target.read_text(encoding="utf-8")


def test_keys_in_a_long_repetitive_file_are_hidden_quickly(tmp_path):
    """Lining the file up with its masked view must not cost the square of
    its repeated lines."""
    key = "\n".join(
        [BEGIN, *["MIIEpAIBAAKCAQEAx9f8e7d6c5b4a39281706f5e4d3c2b1a0"] * 8, END]
    )
    rows = "- name: x\n" * 10_000
    target = tmp_path / "notes.txt"
    target.write_bytes(f"{rows}{key}\nlevel: 1\n{rows}{key}\n".encode())

    started = time.process_time()
    diff = _patch(target, "level: 1", "level: 2", "replace")["diff"]
    assert time.process_time() - started < 10
    assert "MIIEpAIBAAKCAQEA" not in diff
    assert " [REDACTED PRIVATE KEY]\n-level: 1\n+level: 2\n" in diff


@pytest.mark.parametrize("mode", ["replace", "patch"])
def test_with_redaction_off_only_always_hidden_values_stay_hidden(
    tmp_path, monkeypatch, mode
):
    always = "vault-" + "held-passphrase-42"
    monkeypatch.setattr("agent.redact._REDACT_ENABLED", False)
    monkeypatch.setattr("agent.redact_vault_values._VAULT_REDACTION_VALUES", {})
    register_vault_redaction_value(always)
    target = tmp_path / "config.yaml"
    target.write_bytes(
        (f"api_key: {FAKE_KEY}\nnote: {always}\nlevel: 1\n" * 2).encode()
    )

    for old in (f"note: {always}\nlevel: 9\n" + MISS, f"note: {always}"):
        error = _patch(target, old, "x", mode)["error"]
        assert always not in error and "«redacted-vault-secret»" in error
    diff = _patch(
        target,
        f"level: 1\napi_key: {FAKE_KEY}",
        f"level: 2\napi_key: {FAKE_KEY}",
        mode,
    )["diff"]
    assert always not in diff and f" api_key: {FAKE_KEY}\n" in diff


@pytest.mark.parametrize("mode", ["replace", "patch"])
def test_results_for_a_file_without_secrets_are_unchanged(tmp_path, mode):
    target = tmp_path / "app.py"
    target.write_bytes(
        b"def run():\n    MAX_TOKENS = 100\n    return 1\n\ndef stop():\n    return 1"
    )

    error = _patch(target, "\tMAX_TOKENS = 100\n" + MISS, "x", mode)["error"]
    assert (
        "   1| def run():\n   2|     MAX_TOKENS = 100\n   3|     return 1\n"
        "   4| \n   5| def stop():\n   6|     return 1"
    ) in error
    assert "  file has: ····MAX_TOKENS = 100\n  you sent: →MAX_TOKENS = 100\n" in error
    error = _patch(target, "    return 1", "x", mode)["error"]
    assert error.endswith("Matches:\n  L3: return 1\n  L6: return 1")
    diff = _patch(target, "def stop():", "def halt():", mode)["diff"]
    assert diff.split("\n", 2)[2] == (
        "@@ -2,5 +2,5 @@\n     MAX_TOKENS = 100\n     return 1\n \n"
        "-def stop():\n+def halt():\n     return 1"
    )


@pytest.mark.parametrize("mode", ["replace", "patch"])
def test_nothing_raw_is_returned_when_hiding_fails(tmp_path, monkeypatch, mode):
    target = _settings(tmp_path, "config.yaml", f"api_key: {FAKE_KEY}", copies=2)
    target.write_bytes(target.read_bytes() + b"tail: 1\n")

    def fail(*args, **kwargs):
        raise RuntimeError("no view")

    monkeypatch.setattr("agent.redact.redact_sensitive_text", fail)
    error = _patch(target, "# service settings for production\n" + MISS, "x", mode)[
        "error"
    ]
    assert "Could not find a match" in error and "Did you mean" not in error
    error = _patch(target, "level: 1", "x", mode)["error"]
    assert "Found 2 matches" in error and "level: 1" not in error
    result = _patch(target, "tail: 1", "tail: 2", mode)
    assert result["success"] and FAKE_KEY not in result["diff"]
    assert "@@ -4,4 +4,4 @@" in result["diff"]
    assert target.read_bytes().endswith(b"tail: 2\n")
