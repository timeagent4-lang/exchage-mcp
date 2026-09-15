"""Explicit, single-process OA service entrypoint; no Exchange startup probe."""

import argparse
import json
import logging
import sys

from .settings import ServiceSettings


def safe_logging():
    # Upstream SDK ERROR messages can include SOAP bodies and HTTP headers.
    # Block their propagation even when an operator enables root DEBUG.
    for name in (
        "exchangelib",
        "requests",
        "urllib3",
        "requests_ntlm",
        "spnego",
        "ewsmcp",
        "mcp",
        "sse_starlette",
        "httpx",
        "httpcore",
    ):
        logger = logging.getLogger(name)
        logger.handlers = [logging.NullHandler()]
        logger.propagate = False
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s %(message)s")


def main():
    parser = argparse.ArgumentParser(description="Independent EWS MCP 4.5 OA/DELEGATE service")
    parser.add_argument(
        "--env-file",
        help="Explicit local protected environment file; never auto-loads the old service .env",
    )
    parser.add_argument("--check-config", action="store_true")
    args = parser.parse_args()
    safe_logging()
    try:
        if args.env_file:
            from dotenv import load_dotenv

            if not load_dotenv(args.env_file, override=False):
                raise ValueError("Environment file missing or empty")
        settings = ServiceSettings.from_env()
    except Exception:
        print("CONFIGURATION_ERROR: check required OA/OUTLOOK/EWS_OA settings.", file=sys.stderr)
        raise SystemExit(2) from None
    report = {
        "access_type": "DELEGATE",
        "tools": 28,
        "ews_timeout": settings.ews_timeout,
        "tool_timeout": settings.tool_timeout,
        "send_enabled": settings.send_enabled,
        "cache_enabled": settings.cache_enabled,
        "tls_verified": not settings.insecure_skip_verify,
    }
    print(json.dumps(report), file=sys.stderr)
    if args.check_config:
        return
    if settings.insecure_skip_verify:
        print(
            "WARNING: TLS verification disabled by explicit deployment configuration.",
            file=sys.stderr,
        )
    import uvicorn

    from .runtime import Runtime
    from .server import create_sse_app

    try:
        runtime = Runtime(settings)
        uvicorn.run(
            create_sse_app(runtime),
            host=settings.host,
            port=settings.port,
            workers=1,
            proxy_headers=False,
            access_log=False,
            log_config=None,
            log_level="warning",
        )
    except KeyboardInterrupt:
        pass
    except Exception:
        print(
            "STARTUP_OR_RUNTIME_ERROR: inspect safe audit/storage configuration.", file=sys.stderr
        )
        raise SystemExit(3) from None
