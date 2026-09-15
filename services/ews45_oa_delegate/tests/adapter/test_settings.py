import pytest
from pydantic import ValidationError

from ews_oa.settings import ServiceSettings
from ews_oa.identity import Identity


@pytest.fixture
def settings_env(monkeypatch, tmp_path):
    for key, value in dict(OUTLOOK_ADMIN_LANDID='EXAMPLE\\service',
                          OUTLOOK_ADMIN_PASSWORD='test-secret',
                          OUTLOOK_SERVER='exchange.example.com',
                          OA_BASE_URL='https://oa.example.com', OA_PATH='/lookup',
                          OA_SVC_CD='CONTACT', OA_SVC_SCN='QUERY', OA_CNSMR_SYS_ID='MCP',
                          OA_TLR_NO='SYSTEM', OA_TIMEOUT='20',
                          EWS_OA_DATA_DIR=str(tmp_path)).items():
        monkeypatch.setenv(key, value)


def test_defaults_and_mailbox_isolation(settings_env, monkeypatch):
    monkeypatch.setenv('EWS_EMAIL', 'attacker@example.com')
    monkeypatch.setenv('EWS_USERNAME', 'attacker')
    monkeypatch.setenv('EWS_CACHE_ENABLED', 'true')
    monkeypatch.setenv('EWS_SEMANTIC_INDEX', 'pgvector')
    monkeypatch.setenv('DATA_DIR', '/untrusted-location')
    s = ServiceSettings.from_env()
    assert s.ews_timeout == 300 and s.tool_timeout == 420
    assert s.host == '127.0.0.1' and not s.send_enabled and not s.cache_enabled
    assert s.oa_timeout == 20
    a = s.for_mailbox(Identity('U1', '测试甲', 'a@example.com'))
    b = s.for_mailbox(Identity('U2', '测试乙', 'b@example.com'))
    assert a.ews_email == 'a@example.com' and b.ews_email == 'b@example.com'
    assert a.ews_username == 'EXAMPLE\\service'
    assert a.ews_server_url == 'https://exchange.example.com/EWS/Exchange.asmx'
    assert a.ews_semantic_index == 'none' and not a.ews_cache_enabled
    assert a.data_dir != b.data_dir
    assert a.request_timeout == 300 and a.ews_tz == 'Asia/Shanghai'
    assert 'test-secret' not in repr(s) and 'test-secret' not in repr(a)


def test_missing_service_credentials_fail_closed(settings_env, monkeypatch):
    monkeypatch.delenv('OUTLOOK_ADMIN_PASSWORD')
    with pytest.raises((ValidationError, ValueError)):
        ServiceSettings.from_env()


def test_host_alias(settings_env, monkeypatch):
    monkeypatch.delenv('OUTLOOK_SERVER')
    monkeypatch.setenv('outlook_host', 'alias.example.com')
    assert 'alias.example.com' in ServiceSettings.from_env().server_url


@pytest.mark.parametrize('key,value', [('EWS_OA_TOOL_TIMEOUT', '120'),
                                     ('OUTLOOK_EWS_TIMEOUT', '0'),
                                     ('EWS_OA_MAX_CONTEXTS', '0')])
def test_invalid_budgets_fail(settings_env, monkeypatch, key, value):
    monkeypatch.setenv(key, value)
    with pytest.raises((ValidationError, ValueError)):
        ServiceSettings.from_env()

