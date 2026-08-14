from __future__ import annotations

import os
from pathlib import Path

import pytest

from mail_mcp.adapters.ews import EwsAdapter, ExchangelibAccountProvider
from mail_mcp.adapters.ews_probe import EwsCapabilityProbe

pytestmark = [
    pytest.mark.ews,
    pytest.mark.skipif(
        os.environ.get("MAIL_MCP_RUN_EWS_TESTS") != "1",
        reason="real EWS tests require MAIL_MCP_RUN_EWS_TESTS=1",
    ),
]


def test_real_ews_read_only_capability_probe() -> None:
    required = {
        name: os.environ.get(name)
        for name in (
            "MAIL_MCP_EWS_ENDPOINT",
            "MAIL_MCP_EWS_USERNAME",
            "MAIL_MCP_EWS_PASSWORD",
            "MAIL_MCP_EWS_TEST_MAILBOX",
        )
    }
    missing = [name for name, value in required.items() if not value]
    if missing:
        pytest.skip(f"missing real EWS environment: {', '.join(missing)}")
    ca_value = os.environ.get("MAIL_MCP_EWS_CA_BUNDLE_FILE")
    provider = ExchangelibAccountProvider(
        service_endpoint=required["MAIL_MCP_EWS_ENDPOINT"] or "",
        username=required["MAIL_MCP_EWS_USERNAME"] or "",
        password=required["MAIL_MCP_EWS_PASSWORD"] or "",
        auth_type=os.environ.get("MAIL_MCP_EWS_AUTH_TYPE", "ntlm"),
        allow_basic=os.environ.get("MAIL_MCP_EWS_ALLOW_BASIC", "false").lower()
        == "true",
        ca_bundle_file=Path(ca_value) if ca_value else None,
    )
    adapter = EwsAdapter(provider)

    report = EwsCapabilityProbe(provider, adapter).run_read_only(
        required["MAIL_MCP_EWS_TEST_MAILBOX"] or ""
    )

    assert report.exchange_build
    assert "inbox" in report.folder_kinds
    assert report.native_reply_tested is False
    assert report.send_and_save_copy_tested is False
