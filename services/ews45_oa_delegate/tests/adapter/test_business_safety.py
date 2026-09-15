from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from ews_oa.business import check_availability, find_people, make_oof, validate_event_actor
from ews_oa.errors import AdapterError


def context(account):
    async def call(fn):
        return fn(account)

    def folder(account, ref, aliaser=None):
        if ref == "contacts":
            raise AdapterError("FOLDER_NOT_ACCESSIBLE")
        raise AssertionError(ref)

    return NS(
        gateway=NS(call=call, resolve_folder=folder),
        cache=None,
        settings=NS(ews_tz="Asia/Shanghai", ews_email="a@example.com"),
        aliaser=NS(alias_for=lambda raw, *a: raw),
    )


@pytest.mark.asyncio
async def test_gal_independent_of_contacts_and_partial_auto():
    account = NS(
        protocol=NS(resolve_names=Mock(return_value=[NS(email_address="b@example.com", name="B")]))
    )
    ctx = context(account)
    assert (await find_people(ctx, query="B", source="gal"))["items"][0]["email"] == "b@example.com"
    result = await find_people(ctx, query="B", source="auto")
    assert result["items"] and result["coverage"]["contacts"] == "unavailable"


@pytest.mark.asyncio
async def test_missing_busy_view_never_means_free():
    account = NS(
        protocol=NS(get_free_busy_info=lambda **kw: [NS(view_type="Detailed", calendar_events=[])])
    )
    result = await check_availability(
        context(account),
        attendees=["a@example.com", "b@example.com"],
        start="2026-10-01",
        end="2026-10-02",
    )
    assert result["slots"] == [] and result["unknown_attendees"] == ["b@example.com"]


def test_oof_missing_external_body_does_not_copy_internal():
    value = make_oof("enabled", "private internal", None, None, None, "Asia/Shanghai")
    value.clean()
    assert value.external_audience == "None"
    assert "private" not in value.external_reply
    explicit = make_oof("enabled", "internal", "external", None, None, "Asia/Shanghai")
    assert explicit.external_audience == "All" and explicit.external_reply == "external"


@pytest.mark.parametrize(
    "action,owner,kind,code",
    [
        ("cancel_event", "other@example.com", "Single", "NOT_ORGANIZER"),
        ("respond_to_event", "a@example.com", "Single", "NOT_ATTENDEE"),
        ("update_event", "a@example.com", "RecurringMaster", "RECURRING_SCOPE_REQUIRED"),
    ],
)
def test_calendar_role_and_instance_boundaries(action, owner, kind, code):
    with pytest.raises(AdapterError, match=code):
        validate_event_actor(
            NS(organizer=NS(email_address=owner), type=kind), "a@example.com", action
        )
