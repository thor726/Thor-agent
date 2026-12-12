"""Config unset paths: only named entries of the personalities blocks may be
removed by a config save, and removal happens before the deep merge."""

import pytest
from pydantic import ValidationError

from thor_cli.web_models import ConfigUpdate
from thor_cli.web_routers.config_env import _without_paths


def test_unset_accepts_personality_entries():
    body = ConfigUpdate(config={}, unset=[["personalities", "poet"], ["agent", "personalities", "42"]])
    assert body.unset == [["personalities", "poet"], ["agent", "personalities", "42"]]


@pytest.mark.parametrize(
    "path",
    [[], ["personalities"], ["agent"], ["model", "default"], ["personalities", "  "], ["agent", "personalities"]],
)
def test_unset_refuses_anything_else(path):
    with pytest.raises(ValidationError):
        ConfigUpdate(config={}, unset=[path])


def test_without_paths_removes_only_the_named_entry():
    config = {"personalities": {"poet": {"prompt": "a"}, "sage": {"prompt": "b"}}, "model": {"default": "x"}}
    result = _without_paths(config, [["personalities", "poet"]])
    assert result == {"personalities": {"sage": {"prompt": "b"}}, "model": {"default": "x"}}
    # The input keeps its own dicts.
    assert "poet" in config["personalities"]


def test_without_paths_matches_yaml_int_keys_by_string_form():
    config = {"agent": {"personalities": {42: {"prompt": "a"}, "sage": {}}}}
    result = _without_paths(config, [["agent", "personalities", "42"]])
    assert result == {"agent": {"personalities": {"sage": {}}}}


def test_without_paths_missing_path_is_already_unset():
    config = {"model": {"default": "x"}}
    assert _without_paths(config, [["personalities", "poet"]]) == config
