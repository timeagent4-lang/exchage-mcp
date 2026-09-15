"""Read only ParentFolderId before permitting an item body or mutation."""

from .errors import ScopeError


class MailboxScope:
    @staticmethod
    def metadata(account, raw_id):
        if not isinstance(raw_id, str) or not raw_id or len(raw_id) > 2048:
            raise ScopeError()
        rows = list(account.fetch(ids=[(raw_id, None)], only_fields=["parent_folder_id"]))
        if len(rows) != 1:
            raise ScopeError("ITEM_NOT_FOUND")
        item = rows[0]
        if isinstance(item, Exception):
            raise ScopeError("ITEM_NOT_ACCESSIBLE") from None
        parent = getattr(getattr(item, "parent_folder_id", None), "id", None)
        if not isinstance(parent, str) or not parent or getattr(item, "id", None) != raw_id:
            raise ScopeError()
        return item

    @classmethod
    def require_parent(cls, account, raw_id, allowed_parent_ids):
        item = cls.metadata(account, raw_id)
        if item.parent_folder_id.id not in allowed_parent_ids:
            raise ScopeError()
        return item.id, getattr(item, "changekey", None)
