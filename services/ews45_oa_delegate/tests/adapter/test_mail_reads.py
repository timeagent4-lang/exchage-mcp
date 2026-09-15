from io import BytesIO
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
from exchangelib import FileAttachment

from ews_oa.errors import AdapterError
from ews_oa.reads import get_attachment, get_thread, list_folders


class Query(list):
    def only(self, *args):
        return self

    def order_by(self, *args):
        return self


def context(tmp_path, items):
    folders = {
        "inbox": NS(
            id="inbox",
            name="Inbox",
            total_count=1,
            unread_count=0,
            child_folder_count=0,
            filter=lambda **kw: Query(items),
            children=[],
        )
    }

    class Gateway:
        async def call(self, fn):
            return fn(NS())

        def resolve_folder(self, account, ref, aliaser=None):
            if ref not in folders:
                raise AdapterError("FOLDER_NOT_ACCESSIBLE")
            return folders[ref]

        def fetch_scoped(self, account, ids, **kw):
            return items

    return NS(
        gateway=Gateway(),
        aliaser=NS(alias_for=lambda raw, *a, **kw: raw),
        cache=None,
        settings=NS(data_dir=tmp_path, ews_tz="Asia/Shanghai", body_max_chars=20000),
    )


@pytest.mark.asyncio
async def test_inbox_only_folder_list_is_partial_success(tmp_path):
    result = await list_folders(context(tmp_path, []))
    assert len(result["items"]) == 1 and result["coverage"]["sent"] == "unavailable"


@pytest.mark.asyncio
async def test_inbox_thread_survives_sent_permission_failure(tmp_path):
    from exchangelib import Message
    from exchangelib.properties import ConversationId

    message = Message(id="m1", subject="test", conversation_id=ConversationId(id="conv"))
    result = await get_thread(context(tmp_path, [message]), id="m1")
    assert result["count"] == 1 and result["partial"]


@pytest.mark.asyncio
async def test_oversized_attachment_rejected_before_stream(tmp_path, monkeypatch):
    att = FileAttachment(name="test.txt", size=5 * 1024 * 1024 + 1)

    def no_stream(_):
        raise AssertionError("attachment bytes fetched")

    monkeypatch.setattr(FileAttachment, "fp", property(no_stream))
    ctx = context(tmp_path, [NS(attachments=[att])])
    with pytest.raises(AdapterError, match="ATTACHMENT_TOO_LARGE"):
        await get_attachment(ctx, message_id="m1", mode="text")


@pytest.mark.asyncio
async def test_stream_cap_and_unique_controlled_exports(tmp_path, monkeypatch):
    att = FileAttachment(name="../../escape.txt", size=2)
    monkeypatch.setattr(FileAttachment, "fp", property(lambda _: BytesIO(b"content")))
    ctx = context(tmp_path, [NS(attachments=[att])])
    first = await get_attachment(ctx, message_id="m1", mode="save")
    second = await get_attachment(ctx, message_id="m1", mode="save")
    assert first["saved_path"] != second["saved_path"]
    assert Path(first["saved_path"]).parent == tmp_path / "attachments"
    assert Path(first["saved_path"]).read_bytes() == b"content"
    monkeypatch.setattr(
        FileAttachment, "fp", property(lambda _: BytesIO(b"x" * (5 * 1024 * 1024 + 1)))
    )
    with pytest.raises(AdapterError, match="ATTACHMENT_TOO_LARGE"):
        await get_attachment(ctx, message_id="m1", mode="text")
