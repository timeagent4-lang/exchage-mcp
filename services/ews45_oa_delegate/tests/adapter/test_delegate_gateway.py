import asyncio
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest
from exchangelib import DELEGATE, Account, Build, Configuration, Credentials, Version
from exchangelib.folders import Inbox

from ews_oa.errors import AdapterError, ScopeError
from ews_oa.gateway import DelegateGateway, WorkPool
from ews_oa.settings import MailboxSettings


def settings(tmp_path, email="a@example.com"):
    return MailboxSettings(
        ews_server_url="https://exchange.example.com/EWS/Exchange.asmx",
        ews_email=email,
        ews_username="svc",
        ews_password="test",
        data_dir=str(tmp_path),
        request_timeout=300,
    )


def test_explicit_inbox_targets_employee_without_root_or_other_folders(tmp_path, monkeypatch):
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
    captured = []

    def resolve(cls, account, folder):
        identifier = folder.to_id()
        captured.append((identifier.id, identifier.mailbox.email_address))
        return Inbox(root=folder.root, id="folder-a", name="Inbox")

    monkeypatch.setattr(Inbox, "resolve", classmethod(resolve))
    pool = WorkPool(1, 2)
    try:
        gateway = DelegateGateway(settings(tmp_path), pool)
        assert gateway.resolve_folder(account, "f:inbox", None).id == "folder-a"
        assert captured == [("inbox", "a@example.com")]
        assert "root" not in account.__dict__
    finally:
        pool.close()


def test_inbox_only_fetch_stops_before_drafts(tmp_path, monkeypatch):
    pool = WorkPool(1, 2)
    try:
        gateway = DelegateGateway(settings(tmp_path), pool)
        calls = []

        def folder(account, ref, aliaser=None):
            calls.append(ref)
            assert ref == "inbox", "Unrelated folder must not be required"
            return NS(id="folder-a")

        monkeypatch.setattr(gateway, "resolve_folder", folder)
        account = Mock()
        meta = NS(id="id-a", changekey="ck1", parent_folder_id=NS(id="folder-a"))
        account.fetch.side_effect = [[meta], [meta]]
        assert gateway.fetch_scoped(account, ["id-a"], kind="mail", only_fields=["subject"]) == [
            meta
        ]
        assert calls == ["inbox"]
        assert account.fetch.call_args.kwargs["only_fields"] == ["subject", "parent_folder_id"]
    finally:
        pool.close()


def test_foreign_item_fails_before_full_fetch(tmp_path, monkeypatch):
    pool = WorkPool(1, 2)
    try:
        gateway = DelegateGateway(settings(tmp_path), pool)
        monkeypatch.setattr(gateway, "resolve_folder", lambda *a: NS(id="folder-a"))
        account = Mock()
        account.fetch.return_value = [
            NS(id="id-b", changekey="ck", parent_folder_id=NS(id="folder-b"))
        ]
        result = gateway.fetch_scoped(account, ["id-b"], kind="mail")
        assert isinstance(result[0], ScopeError)
        assert account.fetch.call_count == 1
    finally:
        pool.close()


@pytest.mark.asyncio
async def test_pool_rejects_overflow_and_retains_slot_on_cancel():
    import threading

    gate = threading.Event()
    started = threading.Event()
    pool = WorkPool(1, 1)

    def work():
        started.set()
        gate.wait(2)
        return 1

    task = asyncio.create_task(pool.run(work))
    while not started.is_set():
        await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    try:
        with pytest.raises(AdapterError) as error:
            await pool.run(lambda: 2)
        assert error.value.code == "BUSY"
    finally:
        gate.set()
        await pool.drain()
        pool.close()


def test_real_sdk_send_timeout_does_not_retry(monkeypatch):
    from exchangelib.errors import ErrorTimeoutExpired
    from exchangelib.protocol import FailFast
    from exchangelib.services import SendItem

    account = Account(
        "a@example.com",
        access_type=DELEGATE,
        autodiscover=False,
        config=Configuration(
            service_endpoint="https://retry-boundary.example/EWS/Exchange.asmx",
            credentials=Credentials("svc", "test"),
            auth_type="NTLM",
            version=Version(build=Build(15, 1, 1, 1)),
            retry_policy=FailFast(),
            max_connections=1,
        ),
    )
    service = SendItem(account=account)
    calls = []

    def response(*args, **kwargs):
        calls.append("SendItem")
        raise ErrorTimeoutExpired("synthetic")
        yield  # response generator boundary, no network

    monkeypatch.setattr(service, "_response_generator", response)
    with pytest.raises(ErrorTimeoutExpired):
        list(service._get_elements(payload=None))
    assert calls == ["SendItem"] and account.protocol.session_pool_size <= 1
