"""OS-held lock; crash releases ownership but never deletes operation history."""

import os
from pathlib import Path

from .errors import AdapterError


class ProcessGuard:
    def __init__(self, directory):
        root = Path(directory)
        root.mkdir(parents=True, exist_ok=True)
        self.file = open(root / "service.lock", "a+b")
        try:
            if self.file.tell() == 0:
                self.file.write(b"0")
                self.file.flush()
            self.file.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self.file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.file.close()
            raise AdapterError("DATA_DIRECTORY_IN_USE", "startup") from None

    def close(self):
        self.file.close()

    def __del__(self):
        if hasattr(self, "file"):
            self.file.close()
