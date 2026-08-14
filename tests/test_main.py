from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import mail_mcp.__main__ as entrypoint


def test_server_entrypoint_enforces_single_worker_and_safe_uvicorn_options(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = SimpleNamespace(
        database_path=tmp_path / "mail.db",
        host="127.0.0.1",
        port=8765,
    )
    calls: dict[str, Any] = {}

    class FakeLock:
        def __init__(self, path: Path) -> None:
            calls["lock_path"] = path

        def __enter__(self) -> FakeLock:
            calls["lock_entered"] = True
            return self

        def __exit__(self, *_args: object) -> None:
            calls["lock_exited"] = True

    class FakeServer:
        def streamable_http_app(self, **kwargs: Any) -> str:
            calls["app_options"] = kwargs
            return "asgi-app"

    monkeypatch.setattr(entrypoint, "Settings", lambda: settings)
    monkeypatch.setattr(
        entrypoint,
        "validate_runtime_safety",
        lambda received, _environment: calls.setdefault("validated", received),
    )
    monkeypatch.setattr(entrypoint, "ProcessLock", FakeLock)
    monkeypatch.setattr(
        entrypoint,
        "build_runtime",
        lambda received: SimpleNamespace(settings=received, server=FakeServer()),
    )
    monkeypatch.setattr(
        entrypoint.uvicorn,
        "run",
        lambda app, **kwargs: calls.update(uvicorn_app=app, uvicorn_options=kwargs),
    )

    entrypoint.main()

    assert calls["validated"] is settings
    assert calls["lock_path"] == tmp_path / "mail.db.lock"
    assert calls["lock_entered"] is True
    assert calls["lock_exited"] is True
    assert calls["app_options"] == {
        "streamable_http_path": "/mcp",
        "json_response": True,
        "stateless_http": True,
        "host": "127.0.0.1",
    }
    assert calls["uvicorn_app"] == "asgi-app"
    assert calls["uvicorn_options"]["workers"] == 1
    assert calls["uvicorn_options"]["reload"] is False
