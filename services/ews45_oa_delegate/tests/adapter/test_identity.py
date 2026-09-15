from unittest.mock import Mock

import pytest
import requests

from ews_oa.errors import AdapterError
from ews_oa.identity import resolve_identity


@pytest.fixture
def oa(monkeypatch):
    from ews_oa import oa_protocol

    for key, value in dict(
        OA_BASE_URL="https://oa.example.com",
        OA_PATH="/lookup",
        OA_SVC_CD="CONTACT",
        OA_SVC_SCN="QUERY",
        OA_CNSMR_SYS_ID="MCP",
        OA_TLR_NO="SYSTEM",
        OA_TIMEOUT="20",
    ).items():
        monkeypatch.setenv(key, value)
    response = Mock(status_code=200)
    response.json.return_value = {
        "Body": {"CtclnfoArry": [{"ChinNm1": "测试甲", "EmailAdr": "A@Example.com"}]}
    }
    post = Mock(return_value=response)
    monkeypatch.setattr(oa_protocol.requests, "post", post)
    return post, response


def test_each_call_resolves_identity_without_caching(oa):
    for _ in range(2):
        value = resolve_identity("DOMAIN\\U1", " 测试甲 ")
        assert (value.lanid, value.name, value.email) == ("U1", "测试甲", "a@example.com")
    assert oa[0].call_count == 2


@pytest.mark.parametrize("lanid,name", [("", "测试甲"), ("U1", ""), ([], "测试甲")])
def test_bad_input_never_contacts_oa(oa, lanid, name):
    with pytest.raises(AdapterError):
        resolve_identity(lanid, name)
    oa[0].assert_not_called()


@pytest.mark.parametrize("payload", [None, [], "secret", 7, {"Body": None}])
def test_bad_response_is_safe_error(oa, payload):
    oa[1].json.return_value = payload
    with pytest.raises(AdapterError) as error:
        resolve_identity("U1", "测试甲")
    assert "secret" not in str(error.value)


def test_network_error_does_not_leak_response(oa):
    oa[0].side_effect = requests.Timeout("private password response")
    with pytest.raises(AdapterError) as error:
        resolve_identity("U1", "测试甲")
    assert error.value.code == "OA_UNAVAILABLE"
    assert "private" not in str(error.value)


def test_name_mismatch_is_distinct(oa):
    with pytest.raises(AdapterError) as error:
        resolve_identity("U1", "另一个人")
    assert error.value.code == "IDENTITY_NAME_MISMATCH"
