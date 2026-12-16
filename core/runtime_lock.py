"""One application/authentication operation per installation on Linux."""
import fcntl
import os
from pathlib import Path

from core.secure_storage import _validate_storage_parent_fd, _validate_private_file_fd

NAME = ".avb-runtime.lock"
ROOT = Path(__file__).resolve().parents[1]


class RuntimeBusy(RuntimeError):
    pass


def _lock_fd(root, *, create):
    directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    fd = None
    try:
        _validate_storage_parent_fd(directory)
        flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
        try:
            fd = os.open(NAME, flags | (os.O_CREAT if create else 0), 0o600, dir_fd=directory)
        except FileNotFoundError:
            if not create:
                return None
            raise
        info = _validate_private_file_fd(fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        current = os.stat(NAME, dir_fd=directory, follow_symlinks=False)
        if (info.st_dev, info.st_ino) != (current.st_dev, current.st_ino):
            raise RuntimeBusy("起動ロックを確認できません。")
        owned, fd = fd, None
        return owned
    except BlockingIOError:
        raise RuntimeBusy("別の読み上げ本体または認証操作が起動中です。") from None
    finally:
        if fd is not None:
            os.close(fd)
        os.close(directory)


class RuntimeLease:
    def __init__(self, root=None):
        self.fd = _lock_fd(ROOT if root is None else root, create=True)

    def close(self):
        fd, self.fd = self.fd, None
        if fd is not None:
            os.close(fd)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def runtime_busy(root=None):
    """Read-only probe; never creates or removes the lock file."""
    try:
        fd = _lock_fd(ROOT if root is None else root, create=False)
    except RuntimeBusy:
        return True
    if fd is not None:
        os.close(fd)
    return False
