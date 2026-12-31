"""The model reads saved memory with credentials masked; ordinary facts and the file stay as written.
A write whose approval gate cannot be loaded is refused, never waved through."""

import json
import sys
from types import SimpleNamespace

import pytest

from agent import redact
from agent.inline_tool_executors import _memory
from tools.memory_tool import memory_tool
from tools.memory_tool_store import MemoryStore

SECRET = "Zq9Xw7Lk2Vb8Nm4Rt6Yp"
FACTS = ("Build host: ssh://deployuser@build.example.com", "Call Ann on +14155551234",
         "Password: stored in the 1Password vault", "DB_PASSWORD=***")
HIDDEN = (f"Staging DB_PASSWORD={SECRET}, port 5432", f"Service https://user:{SECRET}@host.example.com/x",
          f"Header Authorization: Bearer {SECRET} for staging")


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(redact, "_REDACT_ENABLED", True)
    monkeypatch.setattr("tools.memory_tool.get_memory_dir", lambda: tmp_path)
    return MemoryStore()


def _ask(store, *operations):
    """One ``memory`` call as the model makes it, and the reply it reads."""
    agent = SimpleNamespace(_memory_store=store, _memory_manager=None)
    reply = _memory(agent, {"target": "memory", "operations": list(operations)}, None)
    assert SECRET not in reply
    return json.loads(reply)


def _shown(store):
    store.load_from_disk()
    return store.format_for_system_prompt("memory").splitlines()[3]


@pytest.mark.parametrize("write", [
    {"action": "add", "content": "should not be written"},
    {"operations": [{"action": "add", "content": "should not be written"}]},
], ids=["single", "batch"])
def test_memory_write_is_refused_when_the_gate_module_cannot_load(store, monkeypatch, caplog, write):
    import tools
    from thor_cli.observability import shared_metrics_loop

    # Both the package attribute and the sys.modules entry would satisfy the import.
    monkeypatch.delattr(tools, "write_approval", raising=False)
    monkeypatch.setitem(sys.modules, "tools.write_approval", None)
    recorded = []
    monkeypatch.setattr(shared_metrics_loop, "record_builtin_memory_call",
                        lambda *a, **kw: recorded.append(kw))
    result = json.loads(memory_tool(target="user", store=store, **write))

    assert recorded == [{"outcome": "rejected", "failure_class": "gate_refused"}]
    assert "tools.write_approval could not be loaded" in caplog.text
    assert result["success"] is False and "Nothing was saved" in result["error"]
    assert store.user_entries == []
