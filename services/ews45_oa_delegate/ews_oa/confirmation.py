"""Opaque signatures bind confirmation to a persisted, expiring snapshot."""

import base64
import hashlib
import hmac
import json
import time

from .errors import OperationBlocked


def fingerprint(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ).hexdigest()


class Confirmation:
    def __init__(self, key):
        if not isinstance(key, bytes) or len(key) < 32:
            raise ValueError("Signing key required")
        self.key = key

    def sign(self, operation, mailbox, content, expires):
        raw = json.dumps([operation, mailbox, content, expires], separators=(",", ":")).encode()
        body = base64.urlsafe_b64encode(raw).decode().rstrip("=")
        sig = hmac.new(self.key, body.encode(), hashlib.sha256).hexdigest()
        return body + "." + sig

    def verify(self, token, operation, mailbox, content):
        try:
            body, signature = token.split(".")
            expected = hmac.new(self.key, body.encode(), hashlib.sha256).hexdigest()
            if not hmac.compare_digest(expected, signature):
                raise ValueError()
            op, box, digest, expires = json.loads(
                base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
            )
            if [op, box, digest] != [operation, mailbox, content] or float(expires) < time.time():
                raise ValueError()
            return expires
        except (TypeError, ValueError, UnicodeError):
            raise OperationBlocked("CONFIRMATION_INVALID") from None
