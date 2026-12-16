"""Inspect and explicitly narrow directory permissions for a local installation.

The normal credential storage API stays strict and never repairs permissions.
Only the common group-write modes 0770/0775 are eligible here. Never follow
links, change ownership, adjust ACLs or touch a directory's children.
"""
from contextlib import contextmanager
import os
import stat

from core.secure_storage import SecureStorageError, SecureStorageUnsafeError, _validate_storage_parent_fd

DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
REPAIRABLE = (0o770, 0o775)
ACL = {"system.posix_acl_access", "system.posix_acl_default"}


@contextmanager
def open_tokens_parent(root_fd):
    _validate_storage_parent_fd(root_fd)
    try:
        fd = os.open("tokens", DIR_FLAGS, dir_fd=root_fd)
    except FileNotFoundError:
        yield None
        return
    try:
        yield fd
    finally:
        os.close(fd)


def _identity(info):
    return info.st_dev, info.st_ino


def _repairable(info, fd):
    return (stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) in REPAIRABLE
            and not ACL.intersection(os.listxattr(fd)))


def inspect_tokens_parent(root_fd):
    """Return only a fixed explanation and an eligible mode, if any."""
    try:
        with open_tokens_parent(root_fd) as fd:
            if fd is None:
                return "", None
            info = os.fstat(fd)
            if _identity(info) != _identity(os.stat("tokens", dir_fd=root_fd, follow_symlinks=False)):
                return "tokens/ の状態が変化しました。停止して確認してください。", None
            if info.st_uid != os.geteuid():
                return "tokens/ の所有者を確認してください。", None
            if info.st_mode & 0o022:
                if _repairable(info, fd):
                    mode = stat.S_IMODE(info.st_mode)
                    return f"tokens/ の権限 {mode:04o} にはグループ書き込みが許可されています。", mode
                return "tokens/ の権限・ACLを確認してください。自動修正の対象外です。", None
            _validate_storage_parent_fd(fd)
            return "", None
    except (OSError, SecureStorageError):
        return "プロジェクトフォルダーと tokens/ の所有者・権限・リンク状態を確認してください。", None


def narrow_tokens_parent(root_fd, expected_mode):
    """Explicit operation under the caller's runtime lease; reduce group write only."""
    if type(expected_mode) is not int or expected_mode not in REPAIRABLE:
        raise SecureStorageUnsafeError("修正対象の権限を確認してください。")
    try:
        with open_tokens_parent(root_fd) as fd:
            if fd is None:
                raise SecureStorageUnsafeError("tokens/ が存在しません。")
            before = os.fstat(fd)
            entry = os.stat("tokens", dir_fd=root_fd, follow_symlinks=False)
            if (_identity(before) != _identity(entry)
                    or stat.S_IMODE(before.st_mode) != expected_mode
                    or not _repairable(before, fd)):
                raise SecureStorageUnsafeError("tokens/ の状態が変わりました。画面を確認してください。")
            new_mode = expected_mode & ~stat.S_IWGRP
            os.fchmod(fd, new_mode)
            _validate_storage_parent_fd(fd)
            after = os.fstat(fd)
            if (stat.S_IMODE(after.st_mode) != new_mode
                    or _identity(after) != _identity(os.stat("tokens", dir_fd=root_fd, follow_symlinks=False))):
                raise SecureStorageUnsafeError("tokens/ の変更結果を確認できません。")
            os.fsync(fd)
            return new_mode
    except OSError:
        raise SecureStorageUnsafeError("tokens/ の権限変更結果を確認できません。画面を確認してください。") from None
