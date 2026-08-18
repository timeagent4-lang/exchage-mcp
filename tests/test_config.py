import pytest

from config import OutlookConfig


SERVICE_KEYS = (
    "OUTLOOK_ADMIN_LANDID",
    "OUTLOOK_ADMIN_PASSWORD",
    "OUTLOOK_SERVER",
    "outlook_host",
)


def clear_service_env(monkeypatch):
    for key in SERVICE_KEYS:
        monkeypatch.delenv(key, raising=False)


def set_required_service_env(monkeypatch):
    monkeypatch.setenv("OUTLOOK_ADMIN_LANDID", "DOMAIN\\Service01")
    monkeypatch.setenv("OUTLOOK_ADMIN_PASSWORD", "service-secret")
    monkeypatch.setenv("OUTLOOK_SERVER", "ews.internal.example")


def test_service_config_targets_request_email(monkeypatch):
    clear_service_env(monkeypatch)
    monkeypatch.setenv("OUTLOOK_ADMIN_LANDID", " DOMAIN\\Service01 ")
    monkeypatch.setenv("OUTLOOK_ADMIN_PASSWORD", "service-secret")
    monkeypatch.setenv("OUTLOOK_SERVER", "ews.internal.example")

    config = OutlookConfig.from_service_env(" User@Example.com ")

    assert config.landid == "DOMAIN\\Service01"
    assert config.password == "service-secret"
    assert config.server == "ews.internal.example"
    assert config.email == "user@example.com"
    assert config.autodiscover is False


def test_service_config_falls_back_to_existing_outlook_host(monkeypatch):
    clear_service_env(monkeypatch)
    monkeypatch.setenv("OUTLOOK_ADMIN_LANDID", "DOMAIN\\Service01")
    monkeypatch.setenv("OUTLOOK_ADMIN_PASSWORD", "service-secret")
    monkeypatch.setenv("outlook_host", "legacy-ews.internal.example")

    config = OutlookConfig.from_service_env("user@example.com")

    assert config.server == "legacy-ews.internal.example"


@pytest.mark.parametrize(
    "missing_key",
    ["OUTLOOK_ADMIN_LANDID", "OUTLOOK_ADMIN_PASSWORD", "OUTLOOK_SERVER"],
)
def test_service_config_rejects_missing_values(monkeypatch, missing_key):
    clear_service_env(monkeypatch)
    values = {
        "OUTLOOK_ADMIN_LANDID": "DOMAIN\\Service01",
        "OUTLOOK_ADMIN_PASSWORD": "service-secret",
        "OUTLOOK_SERVER": "ews.internal.example",
    }
    values[missing_key] = " "
    for key, value in values.items():
        monkeypatch.setenv(key, value)

    with pytest.raises(ValueError, match=missing_key):
        OutlookConfig.from_service_env("user@example.com")


@pytest.mark.parametrize("target", ["", " ", "not-an-email"])
def test_service_config_rejects_invalid_target_email(monkeypatch, target):
    clear_service_env(monkeypatch)
    set_required_service_env(monkeypatch)

    with pytest.raises(ValueError, match="x-email"):
        OutlookConfig.from_service_env(target)


def test_request_target_cannot_be_overridden_by_admin_email(monkeypatch):
    clear_service_env(monkeypatch)
    set_required_service_env(monkeypatch)
    monkeypatch.setenv("OUTLOOK_ADMIN_EMAIL", "service@example.com")

    config = OutlookConfig.from_service_env("requester@example.com")

    assert config.email == "requester@example.com"
