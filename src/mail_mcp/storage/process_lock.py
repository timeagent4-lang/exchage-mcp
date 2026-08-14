from __future__ import annotations

from pathlib import Path
from types import TracebackType

import portalocker


class AlreadyRunningError(RuntimeError):
    pass


class ProcessLock:
    """Cross-platform exclusive lock held for the server process lifetime."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock: portalocker.Lock | None = None

    def __enter__(self) -> ProcessLock:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        lock = portalocker.Lock(
            self._path,
            mode="a",
            timeout=0,
            flags=portalocker.LOCK_EX | portalocker.LOCK_NB,
        )
        try:
            lock.acquire()
        except portalocker.exceptions.LockException as exc:
            raise AlreadyRunningError(
                "another mail MCP instance already holds the database lock"
            ) from exc
        self._lock = lock
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if self._lock is not None:
            self._lock.release()
            self._lock = None
