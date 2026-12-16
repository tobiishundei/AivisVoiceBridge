"""Local Web UI instance identity and short-lived process locks (Linux)."""
import fcntl
import hashlib
import os
from pathlib import Path

from core.secure_storage import _validate_storage_parent_fd, _validate_private_file_fd

ROOT = Path(__file__).resolve().parents[1]
APP_ID = "io.github.tobiishundei.AivisVoiceBridge"
HOST = "127.0.0.1"
PORT = 17564
URL = f"http://{HOST}:{PORT}"
WEB_LOCK = ".avb-webui.lock"
LAUNCH_LOCK = ".avb-launcher.lock"


class InstanceBusy(RuntimeError):
    pass


def identity(root=ROOT):
    return {"application": APP_ID, "installation": hashlib.sha256(os.fsencode(root.resolve())).hexdigest()}


class InstanceLease:
    """Never unlink a lock; a different process may already have opened it."""
    def __init__(self, name, root=ROOT):
        if name not in (WEB_LOCK, LAUNCH_LOCK):
            raise ValueError("unknown instance lock")
        folder = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        fd = None
        try:
            _validate_storage_parent_fd(folder)
            fd = os.open(name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                         0o600, dir_fd=folder)
            info = _validate_private_file_fd(fd)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            current = os.stat(name, dir_fd=folder, follow_symlinks=False)
            if (info.st_dev, info.st_ino) != (current.st_dev, current.st_ino):
                raise RuntimeError("起動ロックの状態を確認してください。")
            self.fd, fd = fd, None
        except BlockingIOError:
            raise InstanceBusy("別の起動処理が進行中です。") from None
        finally:
            if fd is not None:
                os.close(fd)
            os.close(folder)

    def close(self):
        fd, self.fd = self.fd, None
        if fd is not None:
            os.close(fd)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
