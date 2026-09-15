import pytest
from test_sdk_write_boundary import mailbox as mailbox

from ews_oa.errors import AdapterError
from ews_oa.snapshot import snapshot


@pytest.mark.asyncio
async def test_preview_rejects_new_draft_without_recipients(mailbox):
    _, _, ctx = mailbox
    with pytest.raises(AdapterError, match="RECIPIENT_REQUIRED"):
        await snapshot(ctx, "create_draft", {"body": "text"})


@pytest.mark.asyncio
async def test_send_preview_shows_body_but_binds_full_hash(mailbox):
    _, item, ctx = mailbox
    item.body = "body"
    snap = await snapshot(ctx, "send_draft", {"draft_id": "draft1"})
    assert snap["preview"]["items"][0]["body_preview"] == "body"
    assert snap["content"]["effective_recipients"]["to"] == ["a@example.com"]
    assert snap["versions"] == {"draft1": "ck1"}


@pytest.mark.asyncio
async def test_reply_preview_computes_effective_recipient(mailbox):
    _, item, ctx = mailbox
    item.reply_to = ["reply@example.com"]
    snap = await snapshot(
        ctx, "create_draft", {"mode": "reply", "reply_to": "draft1", "body": "reply"}
    )
    assert snap["content"]["effective_recipients"]["to"] == ["reply@example.com"]
