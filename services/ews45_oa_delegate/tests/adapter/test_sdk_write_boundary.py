from types import SimpleNamespace as NS

import pytest
from exchangelib import DELEGATE, Account, Build, Configuration, Credentials, Message, Version
from exchangelib.folders import DeletedItems, Drafts, Inbox, Root, SentItems
from exchangelib.properties import ParentFolderId
from exchangelib.services import CreateItem, DeleteItem, SendItem

from ews_oa.errors import AdapterError
from ews_oa.mail import delete_items, reply_addresses, send_draft


@pytest.fixture
def mailbox(monkeypatch):
    account = Account(
        "a@example.com",
        access_type=DELEGATE,
        autodiscover=False,
        config=Configuration(
            service_endpoint="https://exchange.example.com/EWS/Exchange.asmx",
            credentials=Credentials("svc", "test"),
            auth_type="NTLM",
            version=Version(build=Build(15, 1, 1, 1)),
        ),
    )
    root = Root(account=account)
    account.__dict__["root"] = root
    for key, cls in [
        ("inbox", Inbox),
        ("drafts", Drafts),
        ("trash", DeletedItems),
        ("sent", SentItems),
    ]:
        account.__dict__[key] = cls(root=root, id="folder-" + key, name=key)
    message = Message(
        account=account,
        folder=account.drafts,
        id="draft1",
        changekey="ck1",
        author="a@example.com",
        to_recipients=["a@example.com"],
        parent_folder_id=ParentFolderId(id="folder-drafts"),
    )

    class Gateway:
        async def call(self, fn):
            return fn(account)

        def fetch_scoped(self, account, ids, **kwargs):
            return [message]

        def resolve_folder(self, account, ref, aliaser=None):
            return getattr(account, ref.removeprefix("f:"))

    context = NS(
        gateway=Gateway(),
        settings=NS(ews_email="a@example.com"),
        aliaser=NS(resolve=lambda x: x, alias_for=lambda x, *a: x),
        cache=None,
    )
    return account, message, context


@pytest.mark.asyncio
async def test_delete_service_receives_move_to_deleted_not_hard_delete(mailbox, monkeypatch):
    account, item, ctx = mailbox
    captured = []

    def boundary(self, **kwargs):
        captured.append(kwargs["delete_type"])
        return True

    monkeypatch.setattr(DeleteItem, "get", boundary)
    result = await delete_items(ctx, ids=["draft1"], kind="draft")
    assert captured == ["MoveToDeletedItems"]
    assert result["results"][0]["id"] == "draft1" and item.id is None
    assert result["delete_type"] == "MoveToDeletedItems"


@pytest.mark.asyncio
async def test_trash_unavailable_is_not_hard_delete_fallback(mailbox, monkeypatch):
    account, item, ctx = mailbox

    def unavailable(*args):
        raise AdapterError("FOLDER_NOT_ACCESSIBLE", "scope")

    monkeypatch.setattr(ctx.gateway, "resolve_folder", unavailable)
    calls = []
    monkeypatch.setattr(DeleteItem, "get", lambda *a, **kw: calls.append(kw))
    with pytest.raises(AdapterError):
        await delete_items(ctx, ids=["draft1"], kind="draft")
    assert calls == []


@pytest.mark.asyncio
async def test_senditem_once_and_employee_sent_folder(mailbox, monkeypatch):
    account, item, ctx = mailbox
    calls = []

    def boundary(self, **kwargs):
        calls.append(
            (
                kwargs["items"][0].id,
                kwargs["saved_item_folder"].account.primary_smtp_address,
                kwargs["saved_item_folder"].id,
            )
        )
        return True

    monkeypatch.setattr(SendItem, "get", boundary)
    result = await send_draft(ctx, draft_id="draft1")
    assert calls == [("draft1", "a@example.com", "folder-sent")]
    assert result["sent"] and result["sent_item_id"] is None
    assert result["source_draft_id"] == "draft1" and item.id is None


def test_reply_prefers_reply_to_not_service_sender():
    original = NS(
        reply_to=["reply@example.com"],
        author=NS(email_address="author@example.com"),
        sender=NS(email_address="service@example.com"),
        to_recipients=["a@example.com"],
        cc_recipients=[],
    )
    assert reply_addresses(original, "a@example.com", "reply", None, None) == (
        ["reply@example.com"],
        [],
    )
    original.reply_to = []
    original.author = None
    with pytest.raises(AdapterError):
        reply_addresses(original, "a@example.com", "reply", None, None)
    assert reply_addresses(original, "a@example.com", "reply", ["explicit@example.com"], None)[
        0
    ] == ["explicit@example.com"]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["reply", "reply_all"])
async def test_explicit_self_cc_survives_preview_and_native_reply(mailbox, monkeypatch, mode):
    from ews_oa.mail import create_draft
    from ews_oa.snapshot import snapshot

    account, item, ctx = mailbox
    item.subject = "Original"
    arguments = {
        "mode": mode,
        "reply_to": "draft1",
        "body": "Reply",
        "to": ["target@example.com"],
        "cc": ["a@example.com"],
    }
    preview = await snapshot(ctx, "create_draft", arguments)
    assert preview["preview"]["effective_recipients"]["cc"] == ["a@example.com"]
    captured = []

    def boundary(self, **kwargs):
        response = kwargs["items"][0]
        response.clean(version=account.version)
        captured.append([m.email_address for m in response.cc_recipients])
        return Message(id="reply-draft", changekey="new")

    monkeypatch.setattr(CreateItem, "get", boundary)
    await create_draft(ctx, **arguments)
    assert captured == [["a@example.com"]]


@pytest.mark.parametrize("mode", ["reply", "reply_all"])
@pytest.mark.parametrize("cc", [None, ["target@example.com", "other@example.com"]])
def test_reply_cc_inference_and_to_dedup_remain_intact(mode, cc):
    original = NS(
        reply_to=["target@example.com"],
        author=NS(email_address="author@example.com"),
        to_recipients=["a@example.com"],
        cc_recipients=["a@example.com", "other@example.com"],
    )
    to, actual_cc = reply_addresses(original, "a@example.com", mode, None, cc)
    assert to == ["target@example.com"]
    assert actual_cc == ([] if mode == "reply" and cc is None else ["other@example.com"])


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["reply", "reply_all", "forward"])
async def test_native_reply_forward_createitem_reference_and_author(mailbox, monkeypatch, mode):
    from ews_oa.mail import create_draft

    account, item, ctx = mailbox
    item.subject = "Original"
    item.bcc_recipients = ["private@example.com"]
    calls = []

    def boundary(self, **kwargs):
        response = kwargs["items"][0]
        response.clean(version=account.version)
        calls.append(
            (
                response.reference_item_id.id,
                response.reference_item_id.changekey,
                response.author.email_address,
                response.bcc_recipients,
                kwargs["message_disposition"],
            )
        )
        return Message(id="reply-draft", changekey="new")

    monkeypatch.setattr(CreateItem, "get", boundary)
    result = await create_draft(
        ctx, mode=mode, reply_to="draft1", body="Reply", to=["target@example.com"]
    )
    assert result["draft_id"] == "reply-draft"
    assert calls == [("draft1", "ck1", "a@example.com", None, "SaveOnly")]
