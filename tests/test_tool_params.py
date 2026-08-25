import pytest
from pydantic import ValidationError

from tool_params import (
    CreateMailDraftParams,
    CreateMeetingParams,
    ListEmailsParams,
    ListMeetingsParams,
    SearchMailParams,
    SummaryYesterdayParams,
    TodoEmailsParams,
)


PARAM_TYPES = (
    ListEmailsParams,
    TodoEmailsParams,
    SummaryYesterdayParams,
    SearchMailParams,
    CreateMailDraftParams,
    CreateMeetingParams,
    ListMeetingsParams,
)


@pytest.mark.parametrize("model", PARAM_TYPES)
def test_every_params_model_requires_lanid_and_name(model):
    with pytest.raises(ValidationError):
        model()


@pytest.mark.parametrize("field", ["lanid", "name"])
@pytest.mark.parametrize("value", ["", "   "])
def test_requester_fields_reject_blank_values(field, value):
    values = {"lanid": "user01", "name": "张三", field: value}
    with pytest.raises(ValidationError):
        ListEmailsParams(**values)


def test_only_requester_fields_are_trimmed():
    params = CreateMailDraftParams(
        lanid=" DOMAIN\\user01 ",
        name=" 张三 ",
        subject="  subject  ",
        body="  body  ",
    )
    assert params.lanid == "DOMAIN\\user01"
    assert params.name == "张三"
    assert params.subject == "  subject  "
    assert params.body == "  body  "


def test_business_defaults_and_required_meeting_start():
    assert SummaryYesterdayParams(lanid="u", name="张三").unread_only is False
    assert SearchMailParams(lanid="u", name="张三", query="q").limit == 10
    assert (
        CreateMailDraftParams(lanid="u", name="张三", subject="s", body="b").to_emails
        == ""
    )
    assert ListMeetingsParams(lanid="u", name="张三").num_days == 10
    with pytest.raises(ValidationError):
        CreateMeetingParams(lanid="u", name="张三", subject="s", body="b")
