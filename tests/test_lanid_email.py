import importlib
import json

import pytest


def _load_module():
    return importlib.import_module("utils.lanid_email")


def _set_oa_env(monkeypatch):
    values = {
        "OA_BASE_URL": "http://oa.example.internal",
        "OA_PATH": "/contact/search",
        "OA_SVC_CD": "CONTACT",
        "OA_SVC_SCN": "QUERY",
        "OA_CNSMR_SYS_ID": "MCP",
        "OA_TLR_NO": "SYSTEM",
        "OA_TIMEOUT": "30",
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)


def test_normalize_lanid_removes_optional_domain_prefix():
    module = _load_module()

    assert module.normalize_lanid("user01") == "user01"
    assert module.normalize_lanid("DOMAIN\\user01") == "user01"


def test_resolver_validates_lanid_and_chinese_name_before_returning_email(
    monkeypatch,
):
    module = _load_module()
    _set_oa_env(monkeypatch)
    captured = {}

    class Response:
        status_code = 200
        text = ""

        def json(self):
            return {
                "Head": {},
                "Body": {
                    "CtclnfoArry": [
                        {
                            "Nm": "User Name",
                            "LANIDCd1": "user01",
                            "FixTelNo": "12345",
                            "PstDsc": "Engineer",
                            "ChinNm1": "测试用户",
                            "EmailAdr": "User@Example.com",
                            "BlngInstNo": "Institution",
                            "StfBlngDeptDsc": "Department",
                            "DrctSpvsrNm": "Leader",
                        }
                    ]
                },
            }

    def post(url, *, data, headers, timeout):
        captured.update(
            url=url,
            data=data,
            headers=headers,
            timeout=timeout,
        )
        return Response()

    monkeypatch.setattr(module.requests, "post", post)

    email = module.resolve_email_by_identity(
        "DOMAIN\\USER01",
        " 测试用户 ",
    )

    payload = json.loads(captured["data"].decode("utf-8"))
    assert email == "user@example.com"
    assert captured["url"] == "http://oa.example.internal/contact/search"
    assert captured["timeout"] == 30
    assert captured["headers"] == {
        "Content-Type": "application/json; charset=utf-8"
    }
    assert payload["Body"] == {
        "EmlNm": "",
        "LANIDCd": "USER01",
        "Email": "",
        "ChinNm": "",
    }


@pytest.mark.parametrize(
    "contacts",
    [
        [],
        [
            {
                "LANIDCd1": "user01",
                "ChinNm1": "测试用户",
                "EmailAdr": "",
            }
        ],
        [
            {
                "LANIDCd1": "user01",
                "ChinNm1": "测试用户",
                "EmailAdr": "one@example.com",
            },
            {
                "LANIDCd1": "user01",
                "ChinNm1": "测试用户",
                "EmailAdr": "two@example.com",
            },
        ],
    ],
)
def test_resolver_rejects_missing_ambiguous_or_email_less_results(
    monkeypatch,
    contacts,
):
    module = _load_module()
    _set_oa_env(monkeypatch)

    class Response:
        status_code = 200
        text = ""

        def json(self):
            return {"Head": {}, "Body": {"CtclnfoArry": contacts}}

    monkeypatch.setattr(
        module.requests,
        "post",
        lambda *args, **kwargs: Response(),
    )

    with pytest.raises(module.IdentityResolutionError):
        module.resolve_email_by_identity("user01", "测试用户")


@pytest.mark.parametrize(
    "contact",
    [
        {
            "LANIDCd1": "other-user",
            "ChinNm1": "测试用户",
            "EmailAdr": "user@example.com",
        },
        {
            "LANIDCd1": "user01",
            "ChinNm1": "其他用户",
            "EmailAdr": "user@example.com",
        },
        {
            "LANIDCd1": "",
            "ChinNm1": "测试用户",
            "EmailAdr": "user@example.com",
        },
        {
            "LANIDCd1": "user01",
            "ChinNm1": "",
            "EmailAdr": "user@example.com",
        },
    ],
)
def test_resolver_rejects_mismatched_or_missing_identity_fields(
    monkeypatch,
    contact,
):
    module = _load_module()
    _set_oa_env(monkeypatch)

    class Response:
        status_code = 200

        def json(self):
            return {"Body": {"CtclnfoArry": [contact]}}

    monkeypatch.setattr(
        module.requests,
        "post",
        lambda *args, **kwargs: Response(),
    )

    with pytest.raises(module.IdentityResolutionError):
        module.resolve_email_by_identity("user01", "测试用户")


@pytest.mark.parametrize(
    "email_value",
    [
        None,
        "",
        "user@",
        "@example.com",
        "user@@example.com",
        "user name@example.com",
        "one@example.com;two@example.com",
        ["user@example.com"],
        "user@-example.com",
        "user@example..com",
    ],
)
def test_resolver_rejects_malformed_email_values(
    monkeypatch,
    email_value,
):
    module = _load_module()
    _set_oa_env(monkeypatch)

    class Response:
        status_code = 200
        text = ""

        def json(self):
            return {
                "Body": {
                    "CtclnfoArry": [
                        {
                            "LANIDCd1": "user01",
                            "ChinNm1": "测试用户",
                            "EmailAdr": email_value,
                        }
                    ]
                }
            }

    monkeypatch.setattr(
        module.requests,
        "post",
        lambda *args, **kwargs: Response(),
    )

    with pytest.raises(module.IdentityResolutionError):
        module.resolve_email_by_identity("user01", "测试用户")


def test_resolver_requires_explicit_oa_timeout(monkeypatch):
    module = _load_module()
    _set_oa_env(monkeypatch)
    monkeypatch.delenv("OA_TIMEOUT")

    with pytest.raises(ValueError, match="OA_TIMEOUT"):
        module.resolve_email_by_identity("user01", "测试用户")
