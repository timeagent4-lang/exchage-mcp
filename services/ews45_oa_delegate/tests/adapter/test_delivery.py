import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_contract_script_without_deployment_credentials():
    result = subprocess.run(
        [sys.executable, "scripts/verify_contract.py"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(result.stdout)["TOOL_COUNT"] == 28


def test_original_entrypoint_cannot_start_without_oa():
    result = subprocess.run(
        [sys.executable, "-m", "ewsmcp.main"], cwd=ROOT, capture_output=True, text=True, timeout=10
    )
    assert result.returncode != 0 and "OA" in result.stderr


def test_config_check_has_no_live_calls_or_secret_output(tmp_path):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("OA_", "OUTLOOK_", "EWS_OA_"))}
    env.update(
        OA_BASE_URL="https://oa.example.invalid",
        OA_PATH="/test",
        OA_SVC_CD="test",
        OA_SVC_SCN="test",
        OA_CNSMR_SYS_ID="test",
        OA_TLR_NO="test",
        OA_TIMEOUT="20",
        OUTLOOK_ADMIN_LANDID="synthetic-service",
        OUTLOOK_ADMIN_PASSWORD="SYNTHETIC_SECRET_NEVER_PRINT",
        OUTLOOK_SERVER="https://exchange.example.invalid/EWS/Exchange.asmx",
        EWS_OA_DATA_DIR=str(tmp_path),
    )
    result = subprocess.run(
        [sys.executable, "-m", "ews_oa", "--check-config"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert "SYNTHETIC_SECRET" not in result.stdout + result.stderr
    report = json.loads(result.stderr)
    assert report["tools"] == 28 and not report["send_enabled"] and not report["cache_enabled"]
    assert list(tmp_path.iterdir()) == []
