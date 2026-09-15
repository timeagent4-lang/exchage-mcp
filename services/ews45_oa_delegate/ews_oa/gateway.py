"""Explicit DELEGATE folders and one bounded pool shared by mailbox contexts."""

import asyncio
import contextvars
import threading
from concurrent.futures import ThreadPoolExecutor
from itertools import islice

from exchangelib import DELEGATE, Account, Configuration, Credentials, EWSTimeZone
from exchangelib.folders import (
    Calendar,
    Contacts,
    DeletedItems,
    Drafts,
    Inbox,
    JunkEmail,
    Outbox,
    Root,
    SentItems,
    Tasks,
)
from exchangelib.protocol import BaseProtocol, FailFast, NoVerifyHTTPAdapter

from .errors import AdapterError, ScopeError
from .scope import MailboxScope

FOLDERS = dict(
    inbox=Inbox,
    sent=SentItems,
    drafts=Drafts,
    trash=DeletedItems,
    junk=JunkEmail,
    outbox=Outbox,
    calendar=Calendar,
    contacts=Contacts,
    tasks=Tasks,
)
KINDS = {
    "mail": ("inbox", "sent", "drafts", "trash", "junk", "outbox"),
    "draft": ("drafts",),
    "calendar": ("calendar",),
    "contact": ("contacts",),
    "task": ("tasks",),
}
_TRANSPORT_LOCK = threading.Lock()
_TRANSPORT_CONFIG = None
EXPECTED_VERSIONS = contextvars.ContextVar("ews_expected_versions", default=None)


def configure_transport(timeout, insecure):
    global _TRANSPORT_CONFIG
    with _TRANSPORT_LOCK:
        config = (timeout, insecure)
        if _TRANSPORT_CONFIG is not None and _TRANSPORT_CONFIG != config:
            raise AdapterError("TRANSPORT_CONFIG_CONFLICT", "config")
        if _TRANSPORT_CONFIG is None:
            BaseProtocol.TIMEOUT = timeout
            if insecure:
                BaseProtocol.HTTP_ADAPTER_CLS = NoVerifyHTTPAdapter
            _TRANSPORT_CONFIG = config


class WorkPool:
    def __init__(self, workers, capacity):
        self.executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="ews-oa")
        self.capacity = capacity
        self._futures = set()
        self._lock = threading.Lock()
        self._closed = False

    async def run(self, fn):
        with self._lock:
            if self._closed or len(self._futures) >= self.capacity:
                raise AdapterError("BUSY", "queue")
            context = contextvars.copy_context()
            future = self.executor.submit(context.run, fn)
            self._futures.add(future)

        def done(f):
            with self._lock:
                self._futures.discard(f)

        future.add_done_callback(done)
        # Cancellation of an async caller does not terminate a synchronous EWS request.
        return await asyncio.shield(asyncio.wrap_future(future))

    async def drain(self):
        with self._lock:
            pending = list(self._futures)
        if pending:
            await asyncio.gather(*(asyncio.wrap_future(f) for f in pending), return_exceptions=True)

    def close(self):
        self._closed = True
        self.executor.shutdown(wait=True, cancel_futures=False)


class DelegateGateway:
    def __init__(self, settings, pool):
        self.settings = settings
        self.pool = pool
        self._account = None
        self._lock = threading.RLock()
        self._folders = {}
        self.pending = 0

    @property
    def account(self):
        with self._lock:
            if self._account is None:
                s = self.settings
                config = Configuration(
                    service_endpoint=s.ews_server_url,
                    credentials=Credentials(s.ews_username, s.ews_password),
                    retry_policy=FailFast(),
                    max_connections=1,
                )
                self._account = Account(
                    primary_smtp_address=s.ews_email,
                    config=config,
                    autodiscover=False,
                    access_type=DELEGATE,
                    default_timezone=EWSTimeZone(s.ews_tz),
                )
                # Account.fetch uses a root for field validation. A synthetic root avoids
                # requiring mailbox-root permissions just to read an authorized Inbox.
                self._account.__dict__["root"] = Root(account=self._account)
            return self._account

    async def call(self, fn):
        self.pending += 1

        async def owned():
            try:

                def work():
                    with self._lock:
                        return fn(self.account)

                return await self.pool.run(work)
            finally:
                self.pending -= 1

        task = asyncio.create_task(owned())
        return await asyncio.shield(task)

    def resolve_folder(self, account, ref, aliaser=None):
        key = (ref or "inbox").strip()
        normal = key.lower().removeprefix("f:")
        if normal in FOLDERS:
            # Deliberately refresh on each authorization check, not just cache once.
            folder = FOLDERS[normal].get_distinguished(root=Root(account=account))
            if not isinstance(folder.id, str) or not folder.id:
                raise ScopeError("FOLDER_NOT_ACCESSIBLE")
            self._folders[folder.id] = folder
            account.__dict__[normal] = folder
            return folder
        if aliaser is not None:
            key = aliaser.resolve(key)
        # Raw folder IDs are never fetched directly. Walk only the current mailbox.
        roots = []
        try:
            from exchangelib.folders import MsgFolderRoot

            roots = list(
                islice(MsgFolderRoot.get_distinguished(root=Root(account=account)).walk(), 1001)
            )
        except Exception:
            raise ScopeError("FOLDER_NOT_ACCESSIBLE") from None
        if len(roots) > 1000:
            raise ScopeError("FOLDER_SCAN_LIMIT")
        for folder in roots:
            if folder.id == key:
                return folder
            try:
                path = "/".join(p.name for p in folder.parts[2:]) or folder.name
                if path.lower() == key.lower():
                    return folder
            except Exception:
                continue
        raise ScopeError("FOLDER_NOT_ACCESSIBLE")

    def fetch_scoped(self, account, raw_ids, *, kind="mail", only_fields=None):
        if kind not in KINDS:
            raise ScopeError()
        results = []
        for raw_id in raw_ids:
            try:
                metadata = MailboxScope.metadata(account, raw_id)
                expected = EXPECTED_VERSIONS.get() or {}
                if raw_id in expected and metadata.changekey != expected[raw_id]:
                    raise ScopeError("CONFIRMATION_MISMATCH")
                parent = metadata.parent_folder_id.id
                found = False
                for key in KINDS[kind]:
                    try:
                        if self.resolve_folder(account, key).id == parent:
                            found = True
                            break
                    except Exception:
                        continue
                if not found:
                    # Custom mail folders must be from the current mailbox's fresh tree.
                    if kind == "mail":
                        folder = self.resolve_folder(account, parent)
                        if (
                            getattr(folder, "id", None) != parent
                            or getattr(folder, "folder_class", None) != "IPF.Note"
                        ):
                            raise ScopeError()
                    else:
                        raise ScopeError()
                fields = (
                    None
                    if only_fields is None
                    else list(dict.fromkeys([*only_fields, "parent_folder_id"]))
                )
                rows = list(account.fetch(ids=[(raw_id, metadata.changekey)], only_fields=fields))
                if len(rows) != 1 or isinstance(rows[0], Exception):
                    raise ScopeError("ITEM_NOT_ACCESSIBLE")
                full = rows[0]
                if (
                    getattr(full, "id", None) != raw_id
                    or getattr(getattr(full, "parent_folder_id", None), "id", None) != parent
                    or getattr(full, "changekey", None) != metadata.changekey
                ):
                    raise ScopeError("ITEM_CHANGED")
                results.append(full)
            except ScopeError as exc:
                results.append(exc)
        return results

    def close(self):
        if self.pending:
            raise AdapterError("BUSY", "shutdown")
        # Protocols may be shared by exchangelib's credential cache. Do not close
        # or clear the global protocol cache when evicting one mailbox Account.
        self._account = None
        self._folders.clear()
