"""The Global System Prompt that everyone starts with."""

import json

from reachy_studio.config import DEFAULT_GLOBAL_PROMPT, Config


def prompt(folder, saved=None):
    if saved is not None:
        (folder / "settings.json").write_text(json.dumps(saved), encoding="utf-8")
    return Config(folder=folder, use_keyring=False).settings.system_prompt


def test_the_default_reaches_everyone_but_never_replaces_a_choice(tmp_path):
    assert prompt(tmp_path) == DEFAULT_GLOBAL_PROMPT  # a new Studio
    assert prompt(tmp_path, {"system_prompt": ""}) == DEFAULT_GLOBAL_PROMPT  # from before it was global
    assert prompt(tmp_path, {"system_prompt": "Speak slowly."}) == "Speak slowly."
    Config(folder=tmp_path, use_keyring=False).update(system_prompt="")  # emptied on purpose
    assert prompt(tmp_path) == ""


def test_one_ai_model_for_typing_and_talking(tmp_path):
    """The typed chat once had its own model: the AI model wins, and the old choice fills an empty one."""
    def load(saved):
        (tmp_path / "settings.json").write_text(json.dumps(saved), encoding="utf-8")
        return Config(folder=tmp_path, use_keyring=False).settings

    s = load({"llm_model": "main", "view": {"model": "typed", "theme": "dark"}})
    assert s.llm_model == "main" and s.view == {"theme": "dark"}
    s = load({"llm_model": "", "view": {"model": "typed"}})
    assert s.llm_model == "typed" and s.view == {}
