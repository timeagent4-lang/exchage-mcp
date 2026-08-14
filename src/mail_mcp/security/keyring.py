from __future__ import annotations

import base64
import binascii
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class InvalidKeyringError(ValueError):
    pass


@dataclass(frozen=True)
class HmacKeyring:
    current_kid: str
    keys: dict[str, bytes]

    @classmethod
    def load(cls, path: Path) -> HmacKeyring:
        try:
            document: Any = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise InvalidKeyringError("unable to load HMAC keyring") from exc
        if not isinstance(document, dict):
            raise InvalidKeyringError("HMAC keyring must be a JSON object")
        current_kid = document.get("current_kid")
        encoded_keys = document.get("keys")
        if not isinstance(current_kid, str) or not current_kid:
            raise InvalidKeyringError("HMAC keyring requires current_kid")
        if not isinstance(encoded_keys, dict) or not encoded_keys:
            raise InvalidKeyringError("HMAC keyring requires keys")

        keys: dict[str, bytes] = {}
        for kid, encoded in encoded_keys.items():
            if not isinstance(kid, str) or not kid or not isinstance(encoded, str):
                raise InvalidKeyringError("HMAC key IDs and values must be strings")
            try:
                key = _decode_base64url(encoded)
            except (ValueError, binascii.Error) as exc:
                raise InvalidKeyringError(f"invalid HMAC key encoding for {kid}") from exc
            if len(key) < 32:
                raise InvalidKeyringError("each HMAC key must be at least 32 bytes")
            keys[kid] = key
        if current_kid not in keys:
            raise InvalidKeyringError("current_kid is not present in keys")
        return cls(current_kid=current_kid, keys=keys)

    @property
    def current_key(self) -> bytes:
        return self.keys[self.current_kid]

    def get(self, kid: str) -> bytes | None:
        return self.keys.get(kid)


def _decode_base64url(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.b64decode(value + padding, altchars=b"-_", validate=True)
