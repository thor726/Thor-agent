"""Guarded file-write approval cards show the change: a diff with secrets masked per line,
bound to the full payload by size and hash when the excerpt is cut."""

import hashlib
import json

import pytest

from tools import file_tools_write_guards as guards
from tools.file_tools import patch_tool, write_file_tool
from tools.terminal_tool import set_approval_callback


def _denied_prompt(tmp_path, monkeypatch, call) -> str:
    monkeypatch.chdir(tmp_path)
    prompts: list[str] = []
    set_approval_callback(lambda command, description, **kw: prompts.append(command) or "deny")
    try:
        res = json.loads(call())
    finally:
        set_approval_callback(None)
    assert "protected agent-instruction" in (res.get("error") or ""), res
    assert len(prompts) == 1, prompts
    return prompts[0]


def test_protected_write_prompt_shows_diff_against_current_file(tmp_path, monkeypatch):
    agents = tmp_path / "AGENTS.md"
    agents.write_text("# rules\n- keep\n- drop me\n", encoding="utf-8")
    new = "# rules\n- keep\n- added\n"
    shown = _denied_prompt(tmp_path, monkeypatch, lambda: write_file_tool(str(agents), new, task_id="tprev"))
    assert str(agents) in shown
    assert "-- drop me" in shown and "+- added" in shown
    assert " - keep" in shown
    assert agents.read_text(encoding="utf-8") == "# rules\n- keep\n- drop me\n"


def test_protected_write_prompt_shows_content_of_new_file(tmp_path, monkeypatch):
    agents = tmp_path / "AGENTS.md"
    shown = _denied_prompt(tmp_path, monkeypatch,
                           lambda: write_file_tool(str(agents), "brand new rules\n", task_id="tprev"))
    assert "brand new rules" in shown and "new file" in shown
    assert not agents.exists()


def test_protected_patch_replace_prompt_shows_diff(tmp_path, monkeypatch):
    agents = tmp_path / "AGENTS.md"
    agents.write_text("old line\n", encoding="utf-8")
    shown = _denied_prompt(tmp_path, monkeypatch, lambda: patch_tool(
        path=str(agents), old_string="old line", new_string="new line", task_id="tprev"))
    assert {"-old line", "+new line"} <= set(shown.splitlines())
    assert agents.read_text(encoding="utf-8") == "old line\n"


def test_protected_patch_preview_is_what_the_edit_engine_writes(tmp_path, monkeypatch):
    """Fuzzy match + the file's CRLF endings: the preview diffs the edited file, not the raw strings."""
    agents = tmp_path / "AGENTS.md"
    agents.write_bytes(b"alpha\r\nbeta gamma\r\ndelta\r\n")
    shown = _denied_prompt(tmp_path, monkeypatch, lambda: patch_tool(
        path=str(agents), old_string="beta  gamma", new_string="beta GAMMA", task_id="tprev"))
    assert "-beta gamma" in shown and "+beta GAMMA" in shown
    assert " alpha" in shown and " delta" in shown


def test_protected_v4a_patch_prompt_shows_patch(tmp_path, monkeypatch):
    agents = tmp_path / "AGENTS.md"
    agents.write_text("rules\n", encoding="utf-8")
    v4a = f"*** Begin Patch\n*** Update File: {agents}\n@@\n-rules\n+updated rules\n*** End Patch"
    shown = _denied_prompt(tmp_path, monkeypatch, lambda: patch_tool(mode="patch", patch=v4a, task_id="tprev"))
    assert "+updated rules" in shown and str(agents) in shown


def test_protected_write_prompt_is_capped_and_bound_by_hash(tmp_path, monkeypatch):
    agents = tmp_path / "AGENTS.md"
    new = "HEADMARK\n" + "x" * 100_000 + "\nTAILMARK\n"
    shown = _denied_prompt(tmp_path, monkeypatch, lambda: write_file_tool(str(agents), new, task_id="tprev"))
    assert len(shown) <= guards._PROTECTED_PREVIEW_MAX_CHARS + 400, len(shown)
    assert "HEADMARK" in shown and "TAILMARK" in shown
    assert "partial preview" in shown
    assert hashlib.sha256(new.encode()).hexdigest() in shown
    assert f"{len(new.encode())} bytes" in shown


def test_protected_write_prompt_neutralizes_terminal_controls(tmp_path, monkeypatch):
    agents = tmp_path / "AGENTS.md"
    shown = _denied_prompt(tmp_path, monkeypatch, lambda: write_file_tool(
        str(agents), "ok\x1b[2J\x1b]0;title\x07\rspoof\x00\n", task_id="tprev"))
    assert not any(ch in shown for ch in "\x1b\x07\x00\r"), repr(shown)
    assert "spoof" in shown


def test_protected_write_still_gated_when_preview_cannot_be_built(tmp_path, monkeypatch):
    agents = tmp_path / "AGENTS.md"

    def boom(*a, **kw):
        raise RuntimeError("preview failure")

    monkeypatch.setattr(guards, "_protected_instruction_preview", boom)
    shown = _denied_prompt(tmp_path, monkeypatch,
                           lambda: write_file_tool(str(agents), "rules\n", task_id="tprev"))
    assert shown == "<write to AGENTS.md>"
    assert not agents.exists()


def test_a_small_edit_in_a_huge_file_is_still_shown_as_a_diff(tmp_path, monkeypatch):
    agents = tmp_path / "AGENTS.md"
    agents.write_text("".join(f"- rule {n}\n" for n in range(6000)), encoding="utf-8")
    shown = _denied_prompt(tmp_path, monkeypatch, lambda: patch_tool(
        path=str(agents), old_string="- rule 3000\n", new_string="", task_id="tprev"))
    assert shown.splitlines()[1:] == ["@@ -2998,7 +2998,6 @@", " - rule 2997", " - rule 2998",
                                      " - rule 2999", "-- rule 3000", " - rule 3001",
                                      " - rule 3002", " - rule 3003"]


_SECRET = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"


@pytest.mark.parametrize("secret", [
    f"password={_SECRET}",
    f"export password={_SECRET}",
    f'export DB_PASSWORD="{_SECRET} extra words"',
    f"token: {_SECRET}",
])
def test_a_secret_in_the_file_is_masked_wherever_the_diff_shows_it(secret):
    preview = guards._protected_instruction_preview
    before, after = f"{secret}\nEDITOR=nano\n", f"{secret}\nEDITOR=vim\n"
    shown = [preview("w", "/f", after, old=before), preview("w", "/f", "EDITOR=vim\n", old=before),
             preview("w", "/f", after, old="EDITOR=nano\n"), preview("w", "/f", after, body=after),
             preview("w", "/f", "p", body=f"*** Update File: /f\n@@\n-{secret}\n+EDITOR=vim", patch=True)]
    for text, file_diff in shown:
        everything = text + (file_diff or {}).get("diff", "")
        assert _SECRET not in everything and "extra words" not in everything, everything
        assert "EDITOR=vim" in everything and "***" in everything


def test_a_secret_split_by_the_cut_is_still_masked(tmp_path, monkeypatch):
    half = guards._PROTECTED_PREVIEW_MAX_CHARS // 2
    new = "y" * 3000 + " " + _SECRET + " " + "z" * (half - 25)
    shown = _denied_prompt(tmp_path, monkeypatch,
                           lambda: write_file_tool(str(tmp_path / "AGENTS.md"), new, task_id="tprev"))
    assert "partial preview" in shown and _SECRET[-16:] not in shown


def test_the_change_reaches_a_viewer_as_a_drawable_diff():
    text, file_diff = guards._protected_instruction_preview(
        "write_file", "/repo/AGENTS.md", "fresh\n", old="stale\n")
    assert file_diff["path"] == "/repo/AGENTS.md" and file_diff["partial"] is False
    assert file_diff["diff"].endswith("\n+fresh") and "-stale" in file_diff["diff"]
    assert "+fresh" in text
