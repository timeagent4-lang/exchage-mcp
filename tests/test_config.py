import pytest

from config import OutlookConfig


ADMIN_KEYS = (
    "OUTLOOK_ADMIN_LANDID",
    "OUTLOOK_ADMIN_EMAIL",
    "OUTLOOK_ADMIN_PASSWORD",
    "OUTLOOK_DELEGATED_MAILBOXES",
    "outlook_host",
    "OUTLOOK_SERVER",
)


def clear_admin_env(monkeypatch):
    for key in ADMIN_KEYS:
        monkeypatch.delenv(key, raising=False)


def test_admin_config_uses_real_outlook_host_and_normalizes_allowlist(monkeypatch):
    clear_admin_env(monkeypatch)
    monkeypatch.setenv("OUTLOOK_ADMIN_LANDID", " DOMAIN\\Admin01 ")
    monkeypatch.setenv("OUTLOOK_ADMIN_EMAIL", " Admin@Example.com ")
    monkeypatch.setenv("OUTLOOK_ADMIN_PASSWORD", " server-secret ")
    monkeypatch.setenv("outlook_host", " ews.internal.example ")
    monkeypatch.setenv(
        "OUTLOOK_DELEGATED_MAILBOXES",
        " User1@Example.com, user2@example.com,USER1@example.com ",
    )

    config = OutlookConfig.from_admin_env()

    assert config.landid == "DOMAIN\\Admin01"
    assert config.server == "ews.internal.example"
    assert config.email == "admin@example.com"
    assert config.password == " server-secret "
    assert config.delegated_mailboxes == (
        "user1@example.com",
        "user2@example.com",
    )


def test_admin_config_falls_back_to_outlook_server(monkeypatch):
    clear_admin_env(monkeypatch)
    monkeypatch.setenv("OUTLOOK_ADMIN_LANDID", "DOMAIN\\Admin01")
    monkeypatch.setenv("OUTLOOK_ADMIN_EMAIL", "admin@example.com")
    monkeypatch.setenv("OUTLOOK_ADMIN_PASSWORD", "server-secret")
    monkeypatch.setenv("outlook_host", "   ")
    monkeypatch.setenv("OUTLOOK_SERVER", "legacy-ews.internal.example")

    assert OutlookConfig.from_admin_env().server == "legacy-ews.internal.example"


@pytest.mark.parametrize(
    "blank_key,error_name",
    [
        ("OUTLOOK_ADMIN_LANDID", "OUTLOOK_ADMIN_LANDID"),
        ("OUTLOOK_ADMIN_EMAIL", "OUTLOOK_ADMIN_EMAIL"),
        ("OUTLOOK_ADMIN_PASSWORD", "OUTLOOK_ADMIN_PASSWORD"),
        ("outlook_host", "outlook_host/OUTLOOK_SERVER"),
    ],
)
def test_admin_config_rejects_whitespace_only_required_values(
    monkeypatch, blank_key, error_name
):
    clear_admin_env(monkeypatch)
    values = {
        "OUTLOOK_ADMIN_LANDID": "DOMAIN\\Admin01",
        "OUTLOOK_ADMIN_EMAIL": "admin@example.com",
        "OUTLOOK_ADMIN_PASSWORD": "server-secret",
        "outlook_host": "ews.internal.example",
    }
    values[blank_key] = " \t "
    for key, value in values.items():
        monkeypatch.setenv(key, value)

    with pytest.raises(ValueError, match=error_name):
        OutlookConfig.from_admin_env()


def test_admin_config_rejects_missing_credentials_or_server(monkeypatch):
    clear_admin_env(monkeypatch)

    with pytest.raises(ValueError, match="OUTLOOK_ADMIN_LANDID"):
        OutlookConfig.from_admin_env()


def test_admin_mailbox_cannot_be_a_delegated_target(monkeypatch):
    clear_admin_env(monkeypatch)
    monkeypatch.setenv("OUTLOOK_ADMIN_LANDID", "DOMAIN\\Admin01")
    monkeypatch.setenv("OUTLOOK_ADMIN_EMAIL", "admin@example.com")
    monkeypatch.setenv("OUTLOOK_ADMIN_PASSWORD", "server-secret")
    monkeypatch.setenv("outlook_host", "ews.internal.example")
    monkeypatch.setenv("OUTLOOK_DELEGATED_MAILBOXES", "admin@example.com")

    with pytest.raises(ValueError, match="管理员邮箱"):
        OutlookConfig.from_admin_env()
