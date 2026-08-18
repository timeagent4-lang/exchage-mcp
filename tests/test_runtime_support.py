from types import SimpleNamespace

import pytest


def test_remove_blank_lines_keeps_nonempty_content():
    from llm.utils import remove_blank_lines

    assert remove_blank_lines("first\n\n  \nsecond\n") == "first\nsecond"


def test_call_llm_uses_anthropic_environment(monkeypatch):
    from llm import utils

    captured = {}

    class Messages:
        def create(self, **kwargs):
            captured.update(kwargs)
            return SimpleNamespace(
                content=[SimpleNamespace(type="text", text="model result")]
            )

    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://llm.internal")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("ANTHROPIC_MODEL", "test-model")
    monkeypatch.setattr(
        utils,
        "_build_client",
        lambda: SimpleNamespace(messages=Messages()),
    )

    result = utils.call_llm("user input", "system prompt")

    assert result == "model result"
    assert captured["model"] == "test-model"
    assert captured["system"] == "system prompt"
    assert captured["messages"] == [
        {"role": "user", "content": "user input"}
    ]


def test_call_llm_rejects_missing_model_before_request(monkeypatch):
    from llm import utils

    monkeypatch.delenv("ANTHROPIC_MODEL", raising=False)
    monkeypatch.setattr(
        utils,
        "_build_client",
        lambda: pytest.fail("client must not initialize"),
    )

    with pytest.raises(ValueError, match="ANTHROPIC_MODEL"):
        utils.call_llm("input", "prompt")


def test_mysql_contact_lookup_is_optional_without_configuration(monkeypatch):
    from utils.mysql import MySQLOperations

    for name in (
        "db_host",
        "db_port",
        "db_user",
        "db_password",
        "db_database",
        "DB_FOLLOW_QUERY",
    ):
        monkeypatch.delenv(name, raising=False)

    with MySQLOperations() as operations:
        assert operations.select_by_id("DOMAIN\\User01") == []
