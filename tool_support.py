"""Small shared helpers for Exchange tool operations; no authentication state."""

import hashlib
import hmac
import json
from datetime import datetime
from zoneinfo import ZoneInfo

from dateutil import parser


LOCAL_TIMEZONE = ZoneInfo('Asia/Shanghai')


class ToolOperationError(ValueError):
    """An expected operation failure with a safe, caller-visible explanation."""

    def __init__(self, code: str, message: str):
        self.code = code
        self.public_message = message
        super().__init__(message)


def parse_datetime(value):
    try:
        parsed = value if isinstance(value, datetime) else parser.parse(value)
        if not isinstance(parsed, datetime):
            raise ValueError('datetime required')
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=LOCAL_TIMEZONE)
        return parsed
    except (ValueError, TypeError, OverflowError) as exc:
        raise ToolOperationError('INVALID_DATETIME', '时间格式无效，请使用 ISO 日期时间。') from exc


def iso_datetime(value):
    return parse_datetime(value).astimezone(LOCAL_TIMEZONE).isoformat() if value is not None else None


def require_confirmation(*, mailbox, action, items, details=None, confirm=False, confirmation_id=None):
    """Bind an explicit confirmation to a current snapshot, not to human identity.

    The caller must show the preview and obtain approval. The digest only detects
    changes; it is intentionally stateless and is not an authentication token.
    """
    snapshot = {'mailbox': mailbox.lower(), 'action': action, 'items': items, 'details': details}
    encoded = json.dumps(snapshot, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    digest = hashlib.sha256(encoded).hexdigest()
    if not confirm:
        return {'confirmation_required': True, 'confirmation_id': digest, 'action': action, 'preview': snapshot}
    if (not isinstance(confirmation_id, str) or not confirmation_id.isascii()
            or not hmac.compare_digest(confirmation_id, digest)):
        raise ToolOperationError('CONFIRMATION_MISMATCH', '确认信息缺失或内容已变化，请重新预览后确认。')
    return None
