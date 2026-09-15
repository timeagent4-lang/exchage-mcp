"""Name matching is directory verification, not caller login authentication."""
from dataclasses import dataclass
import hashlib

import requests

from .errors import AdapterError
from .oa_protocol import (IdentityNameMismatchError, IdentityResolutionError,
                          OAServiceError, resolve_identity_by_lanid)


@dataclass(frozen=True)
class Identity:
    lanid: str
    name: str
    email: str

    @property
    def mailbox_key(self) -> str:
        return hashlib.sha256(self.email.strip().lower().encode('utf-8')).hexdigest()


def resolve_identity(lanid: str, name: str) -> Identity:
    if not isinstance(lanid, str) or not lanid.strip():
        raise AdapterError('IDENTITY_REQUIRED', 'identity')
    if not isinstance(name, str) or not name.strip():
        raise AdapterError('IDENTITY_REQUIRED', 'identity')
    try:
        resolved = resolve_identity_by_lanid(lanid, name)
    except IdentityNameMismatchError:
        raise AdapterError('IDENTITY_NAME_MISMATCH', 'identity') from None
    except IdentityResolutionError:
        raise AdapterError('IDENTITY_LOOKUP_FAILED', 'identity') from None
    except (requests.RequestException, OAServiceError, AttributeError, TypeError):
        raise AdapterError('OA_UNAVAILABLE', 'identity') from None
    except ValueError:
        raise AdapterError('CONFIG_ERROR', 'identity') from None
    return Identity(resolved.lanid, resolved.requested_name, resolved.email)
