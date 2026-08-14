from __future__ import annotations

import os

import uvicorn

from mail_mcp.application import build_runtime
from mail_mcp.config import Settings, validate_runtime_safety
from mail_mcp.storage.process_lock import ProcessLock


def main() -> None:
    settings = Settings()
    validate_runtime_safety(settings, os.environ)
    lock_path = settings.database_path.with_name(f"{settings.database_path.name}.lock")
    with ProcessLock(lock_path):
        runtime = build_runtime(settings)
        app = runtime.server.streamable_http_app(
            streamable_http_path="/mcp",
            json_response=True,
            stateless_http=True,
            host=settings.host,
        )
        uvicorn.run(
            app,
            host=settings.host,
            port=settings.port,
            workers=1,
            reload=False,
            log_level="info",
        )


if __name__ == "__main__":
    main()
