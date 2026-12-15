"""
安全なファイル操作の単体テスト。

実際の認証情報や設定ファイルは使用せず、
一時ディレクトリ内で検証する。

Linux環境を対象とする。
"""

import errno
import os
import socket
import stat
import tempfile
import traceback
import unittest

from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from core.secure_storage import (
    PRIVATE_FILE_MODE,
    PRIVATE_DIRECTORY_MODE,
    MAX_PRIVATE_FILE_BYTES,
    SecureStorageError,
    SecureStorageUnsafeError,
    SecureStorageReadError,
    SecureStorageWriteError,
    SecureStorageUncertainError,
    open_private_directory_at,
    read_private_bytes_at,
    write_private_bytes_at,
    delete_private_file_at,
)


class SecureStorageTestCase(unittest.TestCase):
    """
    安全なファイル操作テストの共通基盤。

    各テストに独立した一時ディレクトリを用意し、
    終了時にファイル記述子と保存領域を解放する。
    """

    def setUp(self):
        self.temporary_directory = (
            tempfile.TemporaryDirectory(
                prefix="avb-secure-storage-test-"
            )
        )

        self.addCleanup(
            self.temporary_directory.cleanup
        )

        self.root = Path(
            self.temporary_directory.name
        )

        self.parent_fd = os.open(
            self.root,
            os.O_RDONLY
            | os.O_DIRECTORY
            | os.O_NOFOLLOW
            | os.O_CLOEXEC,
        )

        self.addCleanup(
            os.close,
            self.parent_fd,
        )

        self.directory_fd = (
            open_private_directory_at(
                self.parent_fd,
                "public",
                create=True,
            )
        )

        self.addCleanup(
            os.close,
            self.directory_fd,
        )

        self.private_root = (
            self.root / "public"
        )

        self.file_name = "test.json"

        self.file_path = (
            self.private_root / self.file_name
        )

        self.old_data = b'{"test":"old"}'
        self.new_data = b'{"test":"new"}'

    def write(
        self,
        data: bytes,
        name: str = "test.json",
    ) -> None:
        """
        テスト用の機密ファイルを保存する。
        """

        write_private_bytes_at(
            self.directory_fd,
            name,
            data,
        )

    def read(
        self,
        name: str = "test.json",
    ) -> bytes | None:
        """
        テスト用の機密ファイルを読み込む。
        """

        return read_private_bytes_at(
            self.directory_fd,
            name,
        )

    def delete(
        self,
        name: str = "test.json",
    ) -> bool:
        """
        テスト用の機密ファイルを削除する。
        """

        return delete_private_file_at(
            self.directory_fd,
            name,
        )

    def assert_no_temporary_files(self):
        """
        保存処理の一時ファイルが
        残っていないことを確認する。
        """

        self.assertEqual(
            list(
                self.private_root.glob(
                    ".avb-private-*.tmp"
                )
            ),
            [],
        )

    def count_open_fds(self) -> int:
        """
        Linuxの/procを使用して、
        開いているファイル記述子数を取得する。
        """

        return len(
            os.listdir("/proc/self/fd")
        )


class TestStorageConstants(unittest.TestCase):
    """
    機密情報保存領域の基本仕様を検証する。
    """

    def test_private_file_mode(self):
        self.assertEqual(
            PRIVATE_FILE_MODE,
            0o600,
        )

    def test_private_directory_mode(self):
        self.assertEqual(
            PRIVATE_DIRECTORY_MODE,
            0o700,
        )

    def test_maximum_file_size(self):
        self.assertEqual(
            MAX_PRIVATE_FILE_BYTES,
            64 * 1024,
        )


class TestStorageExceptions(unittest.TestCase):
    """
    安全なファイル操作の例外階層を検証する。
    """

    def test_base_exception(self):
        self.assertTrue(
            issubclass(
                SecureStorageError,
                RuntimeError,
            )
        )

    def test_exception_hierarchy(self):
        for exception_type in (
            SecureStorageUnsafeError,
            SecureStorageReadError,
            SecureStorageWriteError,
            SecureStorageUncertainError,
        ):
            with self.subTest(
                exception_type=exception_type
            ):
                self.assertTrue(
                    issubclass(
                        exception_type,
                        SecureStorageError,
                    )
                )

    def test_exception_types_are_distinct(self):
        exception_types = (
            SecureStorageUnsafeError,
            SecureStorageReadError,
            SecureStorageWriteError,
            SecureStorageUncertainError,
        )

        for first in exception_types:
            for second in exception_types:
                if first is second:
                    continue

                with self.subTest(
                    first=first,
                    second=second,
                ):
                    self.assertFalse(
                        issubclass(
                            first,
                            second,
                        )
                    )


class TestStorageFixture(SecureStorageTestCase):
    """
    共通テスト基盤が正常に機能することを検証する。
    """

    def test_private_directory_created(self):
        self.assertTrue(
            self.private_root.is_dir()
        )

        self.assertEqual(
            stat.S_IMODE(
                self.private_root.stat().st_mode
            ),
            PRIVATE_DIRECTORY_MODE,
        )

    def test_directory_fd_is_valid(self):
        directory_stat = os.fstat(
            self.directory_fd
        )

        self.assertTrue(
            stat.S_ISDIR(
                directory_stat.st_mode
            )
        )

        self.assertEqual(
            directory_stat.st_uid,
            os.geteuid(),
        )

    def test_initial_file_is_missing(self):
        self.assertFalse(
            self.file_path.exists()
        )

        self.assertIsNone(
            self.read()
        )

    def test_write_read_delete_helpers(self):
        self.write(self.old_data)

        self.assertEqual(
            self.read(),
            self.old_data,
        )

        self.write(self.new_data)

        self.assertEqual(
            self.read(),
            self.new_data,
        )

        self.assertTrue(
            self.delete()
        )

        self.assertIsNone(
            self.read()
        )

        self.assert_no_temporary_files()

    def test_fixture_cleanup(self):
        before_fds = self.count_open_fds()

        fixture = SecureStorageTestCase()

        try:
            fixture.setUp()

            root = fixture.root

            fixture.write(
                b'{"test":"cleanup"}'
            )

            self.assertTrue(
                root.exists()
            )

        finally:
            fixture.doCleanups()

        self.assertFalse(
            root.exists()
        )

        self.assertEqual(
            self.count_open_fds(),
            before_fds,
        )


class TestPrivateDirectoryOperations(SecureStorageTestCase):
    """
    機密ディレクトリの安全な作成、
    取得、検証、永続化を確認する。
    """

    def test_create_private_directory(self):
        directory_fd = open_private_directory_at(
            self.parent_fd,
            "new-private",
            create=True,
        )

        try:
            directory_stat = os.fstat(
                directory_fd
            )

            self.assertTrue(
                stat.S_ISDIR(
                    directory_stat.st_mode
                )
            )

            self.assertEqual(
                stat.S_IMODE(
                    directory_stat.st_mode
                ),
                PRIVATE_DIRECTORY_MODE,
            )

            self.assertEqual(
                directory_stat.st_uid,
                os.geteuid(),
            )

            self.assertFalse(
                os.get_inheritable(
                    directory_fd
                )
            )

        finally:
            os.close(directory_fd)

    def test_open_existing_directory(self):
        directory_fd = open_private_directory_at(
            self.parent_fd,
            "public",
        )

        try:
            original = os.fstat(
                self.directory_fd
            )

            opened = os.fstat(
                directory_fd
            )

            self.assertEqual(
                (opened.st_dev, opened.st_ino),
                (original.st_dev, original.st_ino),
            )

        finally:
            os.close(directory_fd)

    def test_reuse_existing_directory(self):
        self.write(self.old_data)

        directory_fd = open_private_directory_at(
            self.parent_fd,
            "public",
            create=True,
        )

        try:
            self.assertEqual(
                read_private_bytes_at(
                    directory_fd,
                    self.file_name,
                ),
                self.old_data,
            )

        finally:
            os.close(directory_fd)

    def test_missing_directory_rejected(self):
        with self.assertRaises(
            SecureStorageReadError
        ):
            open_private_directory_at(
                self.parent_fd,
                "missing",
            )

        self.assertFalse(
            (self.root / "missing").exists()
        )

    def test_invalid_entry_names_rejected(self):
        invalid_names = (
            None,
            123,
            "",
            ".",
            "..",
            "../outside",
            "/absolute",
            "nested/path",
            "nested\\path",
            "invalid\x00name",
            "invalid\nname",
            "invalid\x7fname",
        )

        for name in invalid_names:
            with self.subTest(name=name):
                with self.assertRaises(
                    SecureStorageUnsafeError
                ):
                    open_private_directory_at(
                        self.parent_fd,
                        name,
                        create=True,
                    )

    def test_symbolic_link_rejected(self):
        symlink = self.root / "symlink"

        symlink.symlink_to(
            self.private_root,
            target_is_directory=True,
        )

        for create in (False, True):
            with self.subTest(create=create):
                with self.assertRaises(
                    SecureStorageUnsafeError
                ):
                    open_private_directory_at(
                        self.parent_fd,
                        "symlink",
                        create=create,
                    )

        self.assertTrue(
            symlink.is_symlink()
        )

        self.assertTrue(
            self.private_root.is_dir()
        )

    def test_regular_file_rejected(self):
        target = self.root / "regular-file"

        target.write_bytes(
            b"untouched"
        )

        target.chmod(
            PRIVATE_FILE_MODE
        )

        with self.assertRaises(
            SecureStorageUnsafeError
        ):
            open_private_directory_at(
                self.parent_fd,
                "regular-file",
                create=True,
            )

        self.assertEqual(
            target.read_bytes(),
            b"untouched",
        )

    def test_fifo_rejected(self):
        target = self.root / "fifo"

        os.mkfifo(
            target,
            PRIVATE_FILE_MODE,
        )

        with self.assertRaises(
            SecureStorageUnsafeError
        ):
            open_private_directory_at(
                self.parent_fd,
                "fifo",
            )

        self.assertTrue(
            stat.S_ISFIFO(
                target.lstat().st_mode
            )
        )

    def test_unsafe_directory_permissions_rejected(self):
        before_fds = self.count_open_fds()

        for mode in (
            0o755,
            0o770,
            0o777,
            0o500,
            0o2700,
        ):
            with self.subTest(mode=oct(mode)):
                self.private_root.chmod(mode)

                try:
                    with self.assertRaises(
                        SecureStorageUnsafeError
                    ):
                        open_private_directory_at(
                            self.parent_fd,
                            "public",
                        )

                    self.assertEqual(
                        stat.S_IMODE(
                            self.private_root.stat().st_mode
                        ),
                        mode,
                    )

                finally:
                    self.private_root.chmod(
                        PRIVATE_DIRECTORY_MODE
                    )

        self.assertEqual(
            self.count_open_fds(),
            before_fds,
        )

    def test_unsafe_parent_permissions_rejected(self):
        for mode in (
            0o720,
            0o702,
            0o777,
        ):
            with self.subTest(mode=oct(mode)):
                self.root.chmod(mode)

                try:
                    with self.assertRaises(
                        SecureStorageUnsafeError
                    ):
                        open_private_directory_at(
                            self.parent_fd,
                            "public",
                        )

                finally:
                    self.root.chmod(
                        PRIVATE_DIRECTORY_MODE
                    )

    def test_invalid_parent_fd_rejected(self):
        with self.assertRaises(
            SecureStorageReadError
        ):
            open_private_directory_at(
                -1,
                "public",
            )

    def test_regular_file_parent_fd_rejected(self):
        self.write(self.old_data)

        file_fd = os.open(
            self.file_path,
            os.O_RDONLY | os.O_CLOEXEC,
        )

        try:
            with self.assertRaises(
                SecureStorageUnsafeError
            ):
                open_private_directory_at(
                    file_fd,
                    "public",
                )

        finally:
            os.close(file_fd)

    def test_parent_owner_mismatch_rejected(self):
        original_fstat = os.fstat

        def mismatched_owner(fd):
            result = original_fstat(fd)

            if fd == self.parent_fd:
                return SimpleNamespace(
                    st_mode=result.st_mode,
                    st_uid=os.geteuid() + 1,
                )

            return result

        with patch(
            "core.secure_storage.os.fstat",
            side_effect=mismatched_owner,
        ):
            with self.assertRaises(
                SecureStorageUnsafeError
            ):
                open_private_directory_at(
                    self.parent_fd,
                    "public",
                )

    def test_private_owner_mismatch_rejected(self):
        original_fstat = os.fstat

        before_fds = self.count_open_fds()

        def mismatched_owner(fd):
            result = original_fstat(fd)

            if fd != self.parent_fd:
                return SimpleNamespace(
                    st_mode=result.st_mode,
                    st_uid=os.geteuid() + 1,
                )

            return result

        with patch(
            "core.secure_storage.os.fstat",
            side_effect=mismatched_owner,
        ):
            with self.assertRaises(
                SecureStorageUnsafeError
            ):
                open_private_directory_at(
                    self.parent_fd,
                    "public",
                )

        self.assertEqual(
            self.count_open_fds(),
            before_fds,
        )

    def test_directory_creation_failure(self):
        with patch(
            "core.secure_storage.os.mkdir",
            side_effect=OSError(
                "dummy mkdir failure"
            ),
        ):
            with self.assertRaises(
                SecureStorageWriteError
            ):
                open_private_directory_at(
                    self.parent_fd,
                    "new-private",
                    create=True,
                )

        self.assertFalse(
            (self.root / "new-private").exists()
        )

    def test_directory_open_failure(self):
        before_fds = self.count_open_fds()

        with patch(
            "core.secure_storage.os.open",
            side_effect=PermissionError(
                "dummy open failure"
            ),
        ):
            with self.assertRaises(
                SecureStorageReadError
            ):
                open_private_directory_at(
                    self.parent_fd,
                    "public",
                )

        self.assertEqual(
            self.count_open_fds(),
            before_fds,
        )

    def test_directory_durability(self):
        original_fsync = os.fsync

        with patch(
            "core.secure_storage.os.fsync",
            wraps=original_fsync,
        ) as mocked_fsync:
            directory_fd = (
                open_private_directory_at(
                    self.parent_fd,
                    "durable-private",
                    create=True,
                )
            )

            try:
                self.assertEqual(
                    mocked_fsync.call_count,
                    2,
                )

                self.assertEqual(
                    mocked_fsync.call_args_list[0].args,
                    (directory_fd,),
                )

                self.assertEqual(
                    mocked_fsync.call_args_list[1].args,
                    (self.parent_fd,),
                )

            finally:
                os.close(directory_fd)

    def test_directory_fsync_failure(self):
        original_fsync = os.fsync

        before_fds = self.count_open_fds()

        for fail_parent in (False, True):
            with self.subTest(
                fail_parent=fail_parent
            ):
                name = (
                    "parent-fsync-failure"
                    if fail_parent
                    else "directory-fsync-failure"
                )

                def failing_fsync(fd):
                    is_parent = (
                        fd == self.parent_fd
                    )

                    if is_parent == fail_parent:
                        raise OSError(
                            "dummy fsync failure"
                        )

                    return original_fsync(fd)

                with patch(
                    "core.secure_storage.os.fsync",
                    side_effect=failing_fsync,
                ):
                    with self.assertRaises(
                        SecureStorageUncertainError
                    ):
                        open_private_directory_at(
                            self.parent_fd,
                            name,
                            create=True,
                        )

                self.assertEqual(
                    self.count_open_fds(),
                    before_fds,
                )

                directory_fd = (
                    open_private_directory_at(
                        self.parent_fd,
                        name,
                        create=True,
                    )
                )

                os.close(directory_fd)

        self.assertEqual(
            self.count_open_fds(),
            before_fds,
        )

    def test_restrictive_umask(self):
        target = self.root / "restricted-private"

        before_fds = self.count_open_fds()

        previous_umask = os.umask(
            0o777
        )

        try:
            # Unprivileged Linux open reports EACCES for mode 000.
            # A privileged open can instead reach the mode validator.
            expected = (
                SecureStorageUnsafeError if os.geteuid() == 0
                else SecureStorageReadError
            )
            with self.assertRaises(expected):
                open_private_directory_at(
                    self.parent_fd,
                    "restricted-private",
                    create=True,
                )

        finally:
            os.umask(previous_umask)

        self.assertTrue(
            target.is_dir()
        )

        self.assertEqual(
            stat.S_IMODE(
                target.stat().st_mode
            ),
            0o000,
        )

        self.assertEqual(
            self.count_open_fds(),
            before_fds,
        )

        target.chmod(
            PRIVATE_DIRECTORY_MODE
        )

        directory_fd = open_private_directory_at(
            self.parent_fd,
            "restricted-private",
            create=True,
        )

        os.close(directory_fd)

    def test_repeated_directory_operations(self):
        before_fds = self.count_open_fds()

        for _ in range(100):
            directory_fd = (
                open_private_directory_at(
                    self.parent_fd,
                    "public",
                    create=True,
                )
            )

            try:
                self.assertTrue(
                    stat.S_ISDIR(
                        os.fstat(
                            directory_fd
                        ).st_mode
                    )
                )

            finally:
                os.close(directory_fd)

        self.assertEqual(
            self.count_open_fds(),
            before_fds,
        )


class TestPrivateFileReadOperations(SecureStorageTestCase):
    """
    機密ファイルの安全な読み込みを検証する。

    ファイル形式、所有者、権限、リンク数、
    サイズ制限、読み込み中の変更、
    ファイル記述子の解放を確認する。
    """

    def create_raw_file(
        self,
        data: bytes,
        name: str = "test.json",
    ) -> Path:
        """
        保存処理を経由せず、
        読み込みテスト用ファイルを作成する。
        """

        path = self.private_root / name

        path.write_bytes(data)

        path.chmod(
            PRIVATE_FILE_MODE
        )

        return path

    def test_normal_file_read(self):
        self.create_raw_file(
            self.old_data
        )

        result = self.read()

        self.assertIsInstance(
            result,
            bytes,
        )

        self.assertEqual(
            result,
            self.old_data,
        )

    def test_missing_file_returns_none(self):
        self.assertIsNone(
            self.read()
        )

        self.assertFalse(
            self.file_path.exists()
        )

    def test_empty_file_read(self):
        self.create_raw_file(b"")

        self.assertEqual(
            self.read(),
            b"",
        )

    def test_binary_data_read(self):
        data = bytes(range(256))

        self.create_raw_file(data)

        self.assertEqual(
            self.read(),
            data,
        )

    def test_invalid_file_names_rejected(self):
        invalid_names = (
            None,
            123,
            "",
            ".",
            "..",
            "../outside",
            "/absolute",
            "nested/path",
            "nested\\path",
            "invalid\x00name",
            "invalid\nname",
            "invalid\x7fname",
        )

        for name in invalid_names:
            with self.subTest(name=name):
                with self.assertRaises(
                    SecureStorageUnsafeError
                ):
                    self.read(name)

    def test_symbolic_link_rejected(self):
        target = self.create_raw_file(
            self.old_data,
            "target.json",
        )

        self.file_path.symlink_to(
            target
        )

        before_fds = self.count_open_fds()

        with self.assertRaises(
            SecureStorageUnsafeError
        ):
            self.read()

        self.assertTrue(
            self.file_path.is_symlink()
        )

        self.assertEqual(
            target.read_bytes(),
            self.old_data,
        )

        self.assertEqual(
            self.count_open_fds(),
            before_fds,
        )

    def test_dangling_symbolic_link_rejected(self):
        self.file_path.symlink_to(
            self.private_root / "missing.json"
        )

        with self.assertRaises(
            SecureStorageUnsafeError
        ):
            self.read()

        self.assertTrue(
            self.file_path.is_symlink()
        )

    def test_hard_link_rejected(self):
        self.create_raw_file(
            self.old_data
        )

        hardlink = (
            self.private_root / "hardlink.json"
        )

        os.link(
            self.file_path,
            hardlink,
        )

        try:
            for name in (
                self.file_name,
                hardlink.name,
            ):
                with self.subTest(name=name):
                    with self.assertRaises(
                        SecureStorageUnsafeError
                    ):
                        self.read(name)

        finally:
            hardlink.unlink()

        self.assertEqual(
            self.read(),
            self.old_data,
        )

    def test_directory_rejected(self):
        self.file_path.mkdir(
            mode=PRIVATE_DIRECTORY_MODE
        )

        with self.assertRaises(
            SecureStorageUnsafeError
        ):
            self.read()

        self.assertTrue(
            self.file_path.is_dir()
        )

    def test_fifo_rejected(self):
        os.mkfifo(
            self.file_path,
            PRIVATE_FILE_MODE,
        )

        original_open = os.open

        def checked_open(
            path,
            flags,
            *args,
            **kwargs,
        ):
            self.assertTrue(
                flags & os.O_NONBLOCK
            )

            return original_open(
                path,
                flags,
                *args,
                **kwargs,
            )

        with patch(
            "core.secure_storage.os.open",
            side_effect=checked_open,
        ):
            with self.assertRaises(
                SecureStorageUnsafeError
            ):
                self.read()

        self.assertTrue(
            stat.S_ISFIFO(
                self.file_path.lstat().st_mode
            )
        )

    def test_unix_socket_rejected(self):
        with socket.socket(
            socket.AF_UNIX,
            socket.SOCK_STREAM,
        ) as unix_socket:
            unix_socket.bind(
                str(self.file_path)
            )

            self.file_path.chmod(
                PRIVATE_FILE_MODE
            )

            with self.assertRaises(
                SecureStorageReadError
            ):
                self.read()

            self.assertTrue(
                stat.S_ISSOCK(
                    self.file_path.lstat().st_mode
                )
            )

    def test_unsafe_file_permissions_rejected(self):
        self.create_raw_file(
            self.old_data
        )

        before_fds = self.count_open_fds()

        for mode in (
            0o644,
            0o640,
            0o666,
            0o777,
            0o400,
            0o700,
            0o4600,
        ):
            with self.subTest(mode=oct(mode)):
                self.file_path.chmod(mode)

                try:
                    with self.assertRaises(
                        SecureStorageUnsafeError
                    ):
                        self.read()

                    self.assertEqual(
                        stat.S_IMODE(
                            self.file_path.stat().st_mode
                        ),
                        mode,
                    )

                finally:
                    self.file_path.chmod(
                        PRIVATE_FILE_MODE
                    )

        self.assertEqual(
            self.count_open_fds(),
            before_fds,
        )

    def test_file_owner_mismatch_rejected(self):
        self.create_raw_file(
            self.old_data
        )

        original_fstat = os.fstat

        before_fds = self.count_open_fds()

        def mismatched_owner(fd):
            result = original_fstat(fd)

            if stat.S_ISREG(result.st_mode):
                return SimpleNamespace(
                    st_mode=result.st_mode,
                    st_uid=os.geteuid() + 1,
                    st_nlink=result.st_nlink,
                    st_size=result.st_size,
                    st_mtime_ns=result.st_mtime_ns,
                    st_ctime_ns=result.st_ctime_ns,
                )

            return result

        with patch(
            "core.secure_storage.os.fstat",
            side_effect=mismatched_owner,
        ):
            with self.assertRaises(
                SecureStorageUnsafeError
            ):
                self.read()

        self.assertEqual(
            self.count_open_fds(),
            before_fds,
        )

    def test_unsafe_directory_permissions_rejected(self):
        self.create_raw_file(
            self.old_data
        )

        for mode in (
            0o755,
            0o770,
            0o777,
        ):
            with self.subTest(mode=oct(mode)):
                self.private_root.chmod(mode)

                try:
                    with self.assertRaises(
                        SecureStorageUnsafeError
                    ):
                        self.read()

                finally:
                    self.private_root.chmod(
                        PRIVATE_DIRECTORY_MODE
                    )

    def test_invalid_directory_fd_rejected(self):
        with self.assertRaises(
            SecureStorageReadError
        ):
            read_private_bytes_at(
                -1,
                self.file_name,
            )

    def test_file_below_size_limit(self):
        data = b"x" * (
            MAX_PRIVATE_FILE_BYTES - 1
        )

        self.create_raw_file(data)

        self.assertEqual(
            self.read(),
            data,
        )

    def test_file_at_size_limit(self):
        data = b"x" * (
            MAX_PRIVATE_FILE_BYTES
        )

        self.create_raw_file(data)

        self.assertEqual(
            self.read(),
            data,
        )

    def test_oversized_file_rejected(self):
        data = b"x" * (
            MAX_PRIVATE_FILE_BYTES + 1
        )

        self.create_raw_file(data)

        before_fds = self.count_open_fds()

        with patch(
            "core.secure_storage.os.read"
        ) as mocked_read:
            with self.assertRaises(
                SecureStorageUnsafeError
            ):
                self.read()

            mocked_read.assert_not_called()

        self.assertEqual(
            self.file_path.stat().st_size,
            len(data),
        )

        self.assertEqual(
            self.count_open_fds(),
            before_fds,
        )

    def test_file_open_failure(self):
        self.create_raw_file(
            self.old_data
        )

        before_fds = self.count_open_fds()

        sensitive_marker = (
            "dummy-sensitive-open-error"
        )

        with patch(
            "core.secure_storage.os.open",
            side_effect=PermissionError(
                sensitive_marker
            ),
        ):
            with self.assertRaises(
                SecureStorageReadError
            ) as caught:
                self.read()

        self.assertNotIn(
            sensitive_marker,
            str(caught.exception),
        )

        self.assertEqual(
            self.count_open_fds(),
            before_fds,
        )

    def test_file_read_failure(self):
        self.create_raw_file(
            self.old_data
        )

        before_fds = self.count_open_fds()

        sensitive_marker = (
            "dummy-sensitive-read-error"
        )

        with patch(
            "core.secure_storage.os.read",
            side_effect=OSError(
                sensitive_marker
            ),
        ):
            with self.assertRaises(
                SecureStorageReadError
            ) as caught:
                self.read()

        self.assertNotIn(
            sensitive_marker,
            str(caught.exception),
        )

        self.assertEqual(
            self.count_open_fds(),
            before_fds,
        )

        self.assertEqual(
            self.read(),
            self.old_data,
        )

    def test_file_fstat_failure(self):
        self.create_raw_file(
            self.old_data
        )

        original_fstat = os.fstat

        before_fds = self.count_open_fds()

        def failing_fstat(fd):
            if fd != self.directory_fd:
                raise OSError(
                    "dummy fstat failure"
                )

            return original_fstat(fd)

        with patch(
            "core.secure_storage.os.fstat",
            side_effect=failing_fstat,
        ):
            with self.assertRaises(
                SecureStorageReadError
            ):
                self.read()

        self.assertEqual(
            self.count_open_fds(),
            before_fds,
        )

    def test_file_growth_during_read_rejected(self):
        self.create_raw_file(
            self.old_data
        )

        original_read = os.read

        before_fds = self.count_open_fds()

        modified = False

        def growing_read(fd, size):
            nonlocal modified

            if not modified:
                modified = True

                with self.file_path.open(
                    "ab"
                ) as target:
                    target.write(
                        b"x" * MAX_PRIVATE_FILE_BYTES
                    )

            return original_read(
                fd,
                size,
            )

        with patch(
            "core.secure_storage.os.read",
            side_effect=growing_read,
        ):
            with self.assertRaises(
                SecureStorageUnsafeError
            ):
                self.read()

        self.assertTrue(modified)

        self.assertGreater(
            self.file_path.stat().st_size,
            MAX_PRIVATE_FILE_BYTES,
        )

        self.assertEqual(
            self.count_open_fds(),
            before_fds,
        )

    def test_file_content_change_during_read_rejected(self):
        self.create_raw_file(
            self.old_data
        )

        original_read = os.read

        original_stat = self.file_path.stat()

        before_fds = self.count_open_fds()

        modified = False

        def changing_read(fd, size):
            nonlocal modified

            if not modified:
                modified = True

                self.file_path.write_bytes(
                    self.new_data
                )

                os.utime(
                    self.file_path,
                    ns=(
                        original_stat.st_atime_ns,
                        original_stat.st_mtime_ns
                        + 2_000_000_000,
                    ),
                )

            return original_read(
                fd,
                size,
            )

        with patch(
            "core.secure_storage.os.read",
            side_effect=changing_read,
        ):
            with self.assertRaises(
                SecureStorageUnsafeError
            ):
                self.read()

        self.assertTrue(modified)

        self.assertEqual(
            self.file_path.read_bytes(),
            self.new_data,
        )

        self.assertEqual(
            self.file_path.stat().st_size,
            original_stat.st_size,
        )

        self.assertEqual(
            self.count_open_fds(),
            before_fds,
        )

    def test_same_fd_used_for_validation_and_read(self):
        self.create_raw_file(
            self.old_data
        )

        original_open = os.open
        original_fstat = os.fstat
        original_read = os.read

        opened_fds = []
        validated_fds = []
        read_fds = []

        def tracked_open(
            path,
            flags,
            *args,
            **kwargs,
        ):
            self.assertEqual(
                kwargs.get("dir_fd"),
                self.directory_fd,
            )

            self.assertTrue(
                flags & os.O_NOFOLLOW
            )

            self.assertTrue(
                flags & os.O_NONBLOCK
            )

            self.assertTrue(
                flags & os.O_CLOEXEC
            )

            fd = original_open(
                path,
                flags,
                *args,
                **kwargs,
            )

            opened_fds.append(fd)

            return fd

        def tracked_fstat(fd):
            result = original_fstat(fd)

            if stat.S_ISREG(result.st_mode):
                validated_fds.append(fd)

            return result

        def tracked_read(fd, size):
            read_fds.append(fd)

            return original_read(
                fd,
                size,
            )

        before_fds = self.count_open_fds()

        with (
            patch(
                "core.secure_storage.os.open",
                side_effect=tracked_open,
            ),
            patch(
                "core.secure_storage.os.fstat",
                side_effect=tracked_fstat,
            ),
            patch(
                "core.secure_storage.os.read",
                side_effect=tracked_read,
            ),
        ):
            self.assertEqual(
                self.read(),
                self.old_data,
            )

        self.assertEqual(
            len(opened_fds),
            1,
        )

        self.assertGreaterEqual(
            len(validated_fds),
            2,
        )

        self.assertTrue(read_fds)

        self.assertEqual(
            set(validated_fds),
            set(opened_fds),
        )

        self.assertEqual(
            set(read_fds),
            set(opened_fds),
        )

        self.assertEqual(
            self.count_open_fds(),
            before_fds,
        )

    def test_repeated_file_reads(self):
        self.create_raw_file(
            self.old_data
        )

        before_fds = self.count_open_fds()

        for _ in range(100):
            self.assertEqual(
                self.read(),
                self.old_data,
            )

            self.assertIsNone(
                self.read("missing.json")
            )

        self.assertEqual(
            self.count_open_fds(),
            before_fds,
        )


class TestPrivateFileWriteOperations(SecureStorageTestCase):
    """
    機密ファイルのアトミック保存を検証する。

    正常保存、安全性検証、部分書き込み、
    永続化、障害発生時の既存データ保護、
    一時ファイルとFDの解放を確認する。
    """

    def assert_private_file(
        self,
        path: Path,
        expected_data: bytes,
    ):
        self.assertEqual(
            path.read_bytes(),
            expected_data,
        )

        file_stat = path.lstat()

        self.assertTrue(
            stat.S_ISREG(file_stat.st_mode)
        )

        self.assertEqual(
            stat.S_IMODE(file_stat.st_mode),
            PRIVATE_FILE_MODE,
        )

        self.assertEqual(
            file_stat.st_uid,
            os.geteuid(),
        )

        self.assertEqual(
            file_stat.st_nlink,
            1,
        )

    def assert_preserved_old_data(
        self,
        before_fds: int,
    ):
        self.assertEqual(
            self.read(),
            self.old_data,
        )

        self.assert_private_file(
            self.file_path,
            self.old_data,
        )

        self.assert_no_temporary_files()

        self.assertEqual(
            self.count_open_fds(),
            before_fds,
        )

    def test_create_private_file(self):
        before_fds = self.count_open_fds()

        self.write(self.old_data)

        self.assert_private_file(
            self.file_path,
            self.old_data,
        )

        self.assertEqual(
            self.read(),
            self.old_data,
        )

        self.assert_no_temporary_files()

        self.assertEqual(
            self.count_open_fds(),
            before_fds,
        )

    def test_atomic_replacement(self):
        self.write(self.old_data)

        old_fd = os.open(
            self.file_path,
            os.O_RDONLY
            | os.O_NOFOLLOW
            | os.O_CLOEXEC,
        )

        try:
            old_stat = os.fstat(old_fd)

            self.write(self.new_data)

            new_stat = self.file_path.stat()

            self.assertNotEqual(
                (old_stat.st_dev, old_stat.st_ino),
                (new_stat.st_dev, new_stat.st_ino),
            )

            self.assertEqual(
                os.read(old_fd, 1024),
                self.old_data,
            )

            self.assert_private_file(
                self.file_path,
                self.new_data,
            )

            self.assertEqual(
                self.read(),
                self.new_data,
            )

        finally:
            os.close(old_fd)

        self.assert_no_temporary_files()

    def test_empty_data(self):
        self.write(self.old_data)

        self.write(b"")

        self.assert_private_file(
            self.file_path,
            b"",
        )

        self.assertEqual(
            self.read(),
            b"",
        )

        self.assert_no_temporary_files()

    def test_binary_data(self):
        data = bytes(range(256))

        self.write(data)

        self.assert_private_file(
            self.file_path,
            data,
        )

        self.assertEqual(
            self.read(),
            data,
        )

        self.assert_no_temporary_files()

    def test_invalid_data_types_rejected(self):
        self.write(self.old_data)

        before_fds = self.count_open_fds()

        for data in (
            None,
            "invalid",
            123,
            {},
            [],
            bytearray(b"invalid"),
            memoryview(b"invalid"),
        ):
            with self.subTest(
                data_type=type(data).__name__
            ):
                with self.assertRaises(
                    SecureStorageWriteError
                ):
                    self.write(data)

                self.assert_preserved_old_data(
                    before_fds
                )

    def test_invalid_file_names_rejected(self):
        self.write(self.old_data)

        before_fds = self.count_open_fds()

        for name in (
            None,
            123,
            "",
            ".",
            "..",
            "../outside",
            "/absolute",
            "nested/path",
            "nested\\path",
            "invalid\x00name",
            "invalid\nname",
            "invalid\x7fname",
        ):
            with self.subTest(name=name):
                with self.assertRaises(
                    SecureStorageUnsafeError
                ):
                    self.write(
                        self.new_data,
                        name,
                    )

                self.assert_preserved_old_data(
                    before_fds
                )

    def test_data_below_size_limit(self):
        data = b"x" * (
            MAX_PRIVATE_FILE_BYTES - 1
        )

        self.write(data)

        self.assert_private_file(
            self.file_path,
            data,
        )

        self.assert_no_temporary_files()

    def test_data_at_size_limit(self):
        data = b"x" * MAX_PRIVATE_FILE_BYTES

        self.write(data)

        self.assert_private_file(
            self.file_path,
            data,
        )

        self.assertEqual(
            self.read(),
            data,
        )

        self.assert_no_temporary_files()

    def test_oversized_data_rejected(self):
        self.write(self.old_data)

        before_fds = self.count_open_fds()

        data = b"x" * (
            MAX_PRIVATE_FILE_BYTES + 1
        )

        with patch(
            "core.secure_storage.os.write"
        ) as mocked_write:
            with self.assertRaises(
                SecureStorageUnsafeError
            ):
                self.write(data)

            mocked_write.assert_not_called()

        self.assert_preserved_old_data(
            before_fds
        )

    def test_symbolic_link_rejected(self):
        target = self.private_root / "target.json"

        target.write_bytes(self.old_data)
        target.chmod(PRIVATE_FILE_MODE)

        self.file_path.symlink_to(target)

        before_fds = self.count_open_fds()

        with self.assertRaises(
            SecureStorageUnsafeError
        ):
            self.write(self.new_data)

        self.assertTrue(
            self.file_path.is_symlink()
        )

        self.assert_private_file(
            target,
            self.old_data,
        )

        self.assert_no_temporary_files()

        self.assertEqual(
            self.count_open_fds(),
            before_fds,
        )

    def test_dangling_symbolic_link_rejected(self):
        target = self.private_root / "missing.json"

        self.file_path.symlink_to(target)

        with self.assertRaises(
            SecureStorageUnsafeError
        ):
            self.write(self.new_data)

        self.assertTrue(
            self.file_path.is_symlink()
        )

        self.assertFalse(target.exists())

        self.assert_no_temporary_files()

    def test_hard_link_rejected(self):
        self.write(self.old_data)

        hardlink = (
            self.private_root / "hardlink.json"
        )

        os.link(
            self.file_path,
            hardlink,
        )

        before_fds = self.count_open_fds()

        try:
            for name in (
                self.file_name,
                hardlink.name,
            ):
                with self.subTest(name=name):
                    with self.assertRaises(
                        SecureStorageUnsafeError
                    ):
                        self.write(
                            self.new_data,
                            name,
                        )

            self.assertEqual(
                self.file_path.read_bytes(),
                self.old_data,
            )

            self.assertEqual(
                hardlink.read_bytes(),
                self.old_data,
            )

            self.assertEqual(
                self.file_path.stat().st_nlink,
                2,
            )

        finally:
            hardlink.unlink()

        self.assert_preserved_old_data(
            before_fds
        )

    def test_special_files_rejected(self):
        directory = (
            self.private_root / "directory"
        )

        fifo = self.private_root / "fifo"

        socket_path = (
            self.private_root / "socket"
        )

        directory.mkdir(
            mode=PRIVATE_DIRECTORY_MODE
        )

        os.mkfifo(
            fifo,
            PRIVATE_FILE_MODE,
        )

        with socket.socket(
            socket.AF_UNIX,
            socket.SOCK_STREAM,
        ) as unix_socket:
            unix_socket.bind(
                str(socket_path)
            )

            socket_path.chmod(
                PRIVATE_FILE_MODE
            )

            for path in (
                directory,
                fifo,
                socket_path,
            ):
                with self.subTest(
                    name=path.name
                ):
                    before = path.lstat()

                    with self.assertRaises(
                        SecureStorageUnsafeError
                    ):
                        self.write(
                            self.new_data,
                            path.name,
                        )

                    after = path.lstat()

                    self.assertEqual(
                        before.st_ino,
                        after.st_ino,
                    )

                    self.assertEqual(
                        before.st_mode,
                        after.st_mode,
                    )

        self.assert_no_temporary_files()

    def test_unsafe_file_permissions_rejected(self):
        self.write(self.old_data)

        before_fds = self.count_open_fds()

        for mode in (
            0o644,
            0o640,
            0o666,
            0o777,
            0o400,
            0o700,
            0o4600,
        ):
            with self.subTest(mode=oct(mode)):
                self.file_path.chmod(mode)

                try:
                    with self.assertRaises(
                        SecureStorageUnsafeError
                    ):
                        self.write(
                            self.new_data
                        )

                    self.assertEqual(
                        stat.S_IMODE(
                            self.file_path.stat().st_mode
                        ),
                        mode,
                    )

                    self.assertEqual(
                        self.file_path.read_bytes(),
                        self.old_data,
                    )

                finally:
                    self.file_path.chmod(
                        PRIVATE_FILE_MODE
                    )

        self.assert_preserved_old_data(
            before_fds
        )

    def test_file_owner_mismatch_rejected(self):
        self.write(self.old_data)

        before_fds = self.count_open_fds()

        original_stat = os.stat
        original_fstat = os.fstat

        def mismatched_result(result):
            if stat.S_ISREG(result.st_mode):
                return SimpleNamespace(
                    st_mode=result.st_mode,
                    st_uid=os.geteuid() + 1,
                    st_nlink=result.st_nlink,
                    st_size=result.st_size,
                    st_dev=result.st_dev,
                    st_ino=result.st_ino,
                    st_mtime_ns=result.st_mtime_ns,
                    st_ctime_ns=result.st_ctime_ns,
                )

            return result

        def mismatched_stat(*args, **kwargs):
            return mismatched_result(
                original_stat(*args, **kwargs)
            )

        def mismatched_fstat(fd):
            return mismatched_result(
                original_fstat(fd)
            )

        with (
            patch(
                "core.secure_storage.os.stat",
                side_effect=mismatched_stat,
            ),
            patch(
                "core.secure_storage.os.fstat",
                side_effect=mismatched_fstat,
            ),
        ):
            with self.assertRaises(
                SecureStorageUnsafeError
            ):
                self.write(self.new_data)

        self.assert_preserved_old_data(
            before_fds
        )

    def test_unsafe_directory_permissions_rejected(self):
        self.write(self.old_data)

        before_fds = self.count_open_fds()

        for mode in (
            0o755,
            0o770,
            0o777,
        ):
            with self.subTest(mode=oct(mode)):
                self.private_root.chmod(mode)

                try:
                    with self.assertRaises(
                        SecureStorageUnsafeError
                    ):
                        self.write(
                            self.new_data
                        )

                finally:
                    self.private_root.chmod(
                        PRIVATE_DIRECTORY_MODE
                    )

        self.assert_preserved_old_data(
            before_fds
        )

    def test_invalid_directory_fd_rejected(self):
        with self.assertRaises(
            SecureStorageReadError
        ):
            write_private_bytes_at(
                -1,
                self.file_name,
                self.old_data,
            )

        self.assertFalse(
            self.file_path.exists()
        )

    def test_restrictive_umask(self):
        before_fds = self.count_open_fds()

        previous_umask = os.umask(0o777)

        try:
            self.write(self.old_data)

        finally:
            os.umask(previous_umask)

        self.assert_private_file(
            self.file_path,
            self.old_data,
        )

        self.assert_no_temporary_files()

        self.assertEqual(
            self.count_open_fds(),
            before_fds,
        )

    def test_temporary_file_creation_failure(self):
        self.write(self.old_data)

        before_fds = self.count_open_fds()

        original_open = os.open

        sensitive_marker = (
            "dummy-sensitive-create-error"
        )

        def failing_open(
            path,
            flags,
            *args,
            **kwargs,
        ):
            if flags & os.O_CREAT:
                raise OSError(
                    sensitive_marker
                )

            return original_open(
                path,
                flags,
                *args,
                **kwargs,
            )

        with patch(
            "core.secure_storage.os.open",
            side_effect=failing_open,
        ):
            with self.assertRaises(
                SecureStorageWriteError
            ) as caught:
                self.write(self.new_data)

        self.assertNotIn(
            sensitive_marker,
            str(caught.exception),
        )

        self.assert_preserved_old_data(
            before_fds
        )

    def test_temporary_file_permission_failure(self):
        self.write(self.old_data)

        before_fds = self.count_open_fds()

        with patch(
            "core.secure_storage.os.fchmod",
            side_effect=OSError(
                "dummy chmod failure"
            ),
        ):
            with self.assertRaises(
                SecureStorageWriteError
            ):
                self.write(self.new_data)

        self.assert_preserved_old_data(
            before_fds
        )

    def test_partial_writes(self):
        self.write(self.old_data)

        before_fds = self.count_open_fds()

        original_write = os.write

        data = bytes(range(256))

        def partial_write(fd, content):
            return original_write(
                fd,
                content[:3],
            )

        with patch(
            "core.secure_storage.os.write",
            side_effect=partial_write,
        ) as mocked_write:
            self.write(data)

        self.assertGreater(
            mocked_write.call_count,
            1,
        )

        self.assert_private_file(
            self.file_path,
            data,
        )

        self.assert_no_temporary_files()

        self.assertEqual(
            self.count_open_fds(),
            before_fds,
        )

    def test_zero_or_invalid_write_count(self):
        self.write(self.old_data)

        before_fds = self.count_open_fds()

        for result in (
            0,
            -1,
            len(self.new_data) + 1,
        ):
            with self.subTest(result=result):
                with patch(
                    "core.secure_storage.os.write",
                    return_value=result,
                ):
                    with self.assertRaises(
                        SecureStorageWriteError
                    ):
                        self.write(
                            self.new_data
                        )

                self.assert_preserved_old_data(
                    before_fds
                )

    def test_failure_after_partial_write(self):
        self.write(self.old_data)

        before_fds = self.count_open_fds()

        original_write = os.write

        write_count = 0

        sensitive_marker = (
            "dummy-sensitive-write-error"
        )

        def failing_write(fd, content):
            nonlocal write_count

            write_count += 1

            if write_count == 1:
                return original_write(
                    fd,
                    content[:3],
                )

            raise OSError(
                sensitive_marker
            )

        with patch(
            "core.secure_storage.os.write",
            side_effect=failing_write,
        ):
            with self.assertRaises(
                SecureStorageWriteError
            ) as caught:
                self.write(self.new_data)

        self.assertEqual(write_count, 2)

        self.assertNotIn(
            sensitive_marker,
            str(caught.exception),
        )

        self.assert_preserved_old_data(
            before_fds
        )

    def test_temporary_file_fsync_failure(self):
        self.write(self.old_data)

        before_fds = self.count_open_fds()

        original_fsync = os.fsync

        def failing_fsync(fd):
            if fd != self.directory_fd:
                raise OSError(
                    "dummy file fsync failure"
                )

            return original_fsync(fd)

        with (
            patch(
                "core.secure_storage.os.fsync",
                side_effect=failing_fsync,
            ),
            patch(
                "core.secure_storage.os.replace"
            ) as mocked_replace,
        ):
            with self.assertRaises(
                SecureStorageWriteError
            ):
                self.write(self.new_data)

            mocked_replace.assert_not_called()

        self.assert_preserved_old_data(
            before_fds
        )

    def test_target_revalidated_before_replacement(self):
        self.write(self.old_data)

        before_fds = self.count_open_fds()

        original_fsync = os.fsync

        changed = False

        def changing_fsync(fd):
            nonlocal changed

            result = original_fsync(fd)

            if fd != self.directory_fd:
                self.file_path.chmod(0o644)

                changed = True

            return result

        try:
            with (
                patch(
                    "core.secure_storage.os.fsync",
                    side_effect=changing_fsync,
                ),
                patch(
                    "core.secure_storage.os.replace"
                ) as mocked_replace,
            ):
                with self.assertRaises(
                    SecureStorageUnsafeError
                ):
                    self.write(self.new_data)

                mocked_replace.assert_not_called()

            self.assertTrue(changed)

            self.assertEqual(
                stat.S_IMODE(
                    self.file_path.stat().st_mode
                ),
                0o644,
            )

            self.assertEqual(
                self.file_path.read_bytes(),
                self.old_data,
            )

        finally:
            self.file_path.chmod(
                PRIVATE_FILE_MODE
            )

        self.assert_preserved_old_data(
            before_fds
        )

    def test_replacement_failure(self):
        self.write(self.old_data)

        before_fds = self.count_open_fds()

        sensitive_marker = (
            "dummy-sensitive-replace-error"
        )

        with patch(
            "core.secure_storage.os.replace",
            side_effect=OSError(
                sensitive_marker
            ),
        ):
            with self.assertRaises(
                SecureStorageUncertainError
            ) as caught:
                self.write(self.new_data)

        self.assertNotIn(
            sensitive_marker,
            str(caught.exception),
        )

        self.assert_preserved_old_data(
            before_fds
        )

    def test_replacement_completed_but_error_reported(self):
        self.write(self.old_data)

        before_fds = self.count_open_fds()

        original_replace = os.replace

        def uncertain_replace(
            *args,
            **kwargs,
        ):
            original_replace(
                *args,
                **kwargs,
            )

            raise OSError(
                "dummy uncertain replacement"
            )

        with patch(
            "core.secure_storage.os.replace",
            side_effect=uncertain_replace,
        ):
            with self.assertRaises(
                SecureStorageUncertainError
            ):
                self.write(self.new_data)

        self.assert_private_file(
            self.file_path,
            self.new_data,
        )

        self.assertEqual(
            self.read(),
            self.new_data,
        )

        self.assert_no_temporary_files()

        self.assertEqual(
            self.count_open_fds(),
            before_fds,
        )

        # 同じ最新データの保存だけを再試行する。
        self.write(self.new_data)

        self.assertEqual(
            self.read(),
            self.new_data,
        )

        self.assert_no_temporary_files()

    def test_directory_fsync_failure(self):
        self.write(self.old_data)

        before_fds = self.count_open_fds()

        original_fsync = os.fsync

        def failing_fsync(fd):
            if fd == self.directory_fd:
                raise OSError(
                    "dummy directory fsync failure"
                )

            return original_fsync(fd)

        with patch(
            "core.secure_storage.os.fsync",
            side_effect=failing_fsync,
        ):
            with self.assertRaises(
                SecureStorageUncertainError
            ):
                self.write(self.new_data)

        self.assert_private_file(
            self.file_path,
            self.new_data,
        )

        self.assert_no_temporary_files()

        self.assertEqual(
            self.count_open_fds(),
            before_fds,
        )

        # 最新データの永続化を再試行する。
        self.write(self.new_data)

        self.assertEqual(
            self.read(),
            self.new_data,
        )

        self.assert_no_temporary_files()

    def test_temporary_file_cleanup_failure(self):
        self.write(self.old_data)

        before_fds = self.count_open_fds()

        original_unlink = os.unlink

        sensitive_marker = (
            "dummy-sensitive-cleanup-error"
        )

        def failing_unlink(
            path,
            *args,
            **kwargs,
        ):
            if (
                isinstance(path, str)
                and path.startswith(
                    ".avb-private-"
                )
                and path.endswith(".tmp")
            ):
                raise OSError(
                    sensitive_marker
                )

            return original_unlink(
                path,
                *args,
                **kwargs,
            )

        try:
            with (
                patch(
                    "core.secure_storage.os.write",
                    side_effect=OSError(
                        "dummy write failure"
                    ),
                ),
                patch(
                    "core.secure_storage.os.unlink",
                    side_effect=failing_unlink,
                ),
            ):
                with self.assertRaises(
                    SecureStorageUncertainError
                ) as caught:
                    self.write(self.new_data)

            self.assertNotIn(
                sensitive_marker,
                str(caught.exception),
            )

            self.assertEqual(
                self.read(),
                self.old_data,
            )

            temporary_files = list(
                self.private_root.glob(
                    ".avb-private-*.tmp"
                )
            )

            self.assertEqual(
                len(temporary_files),
                1,
            )

            temporary_stat = (
                temporary_files[0].lstat()
            )

            self.assertTrue(
                stat.S_ISREG(
                    temporary_stat.st_mode
                )
            )

            self.assertEqual(
                stat.S_IMODE(
                    temporary_stat.st_mode
                ),
                PRIVATE_FILE_MODE,
            )

            self.assertEqual(
                temporary_stat.st_uid,
                os.geteuid(),
            )

            self.assertEqual(
                temporary_stat.st_nlink,
                1,
            )

            self.assertEqual(
                self.count_open_fds(),
                before_fds,
            )

        finally:
            for path in self.private_root.glob(
                ".avb-private-*.tmp"
            ):
                path.unlink()

        self.assert_preserved_old_data(
            before_fds
        )

    def test_write_order_and_repeated_operations(self):
        self.write(self.old_data)

        before_fds = self.count_open_fds()

        original_open = os.open
        original_fsync = os.fsync
        original_replace = os.replace

        events = []

        def tracked_open(
            path,
            flags,
            *args,
            **kwargs,
        ):
            if flags & os.O_CREAT:
                self.assertTrue(
                    flags & os.O_EXCL
                )

                self.assertTrue(
                    flags & os.O_NOFOLLOW
                )

                self.assertTrue(
                    flags & os.O_CLOEXEC
                )

                self.assertEqual(
                    kwargs.get("dir_fd"),
                    self.directory_fd,
                )

                self.assertEqual(
                    args[0],
                    PRIVATE_FILE_MODE,
                )

                events.append(
                    "temporary_create"
                )

            return original_open(
                path,
                flags,
                *args,
                **kwargs,
            )

        def tracked_fsync(fd):
            if fd == self.directory_fd:
                events.append(
                    "directory_fsync"
                )

            else:
                file_stat = os.fstat(fd)

                self.assertTrue(
                    stat.S_ISREG(
                        file_stat.st_mode
                    )
                )

                self.assertEqual(
                    stat.S_IMODE(
                        file_stat.st_mode
                    ),
                    PRIVATE_FILE_MODE,
                )

                self.assertEqual(
                    file_stat.st_size,
                    len(self.new_data),
                )

                events.append(
                    "file_fsync"
                )

            return original_fsync(fd)

        def tracked_replace(
            source,
            destination,
            **kwargs,
        ):
            self.assertEqual(
                kwargs.get("src_dir_fd"),
                self.directory_fd,
            )

            self.assertEqual(
                kwargs.get("dst_dir_fd"),
                self.directory_fd,
            )

            self.assertEqual(
                destination,
                self.file_name,
            )

            self.assertTrue(
                source.startswith(
                    ".avb-private-"
                )
            )

            self.assertTrue(
                source.endswith(".tmp")
            )

            events.append("replace")

            return original_replace(
                source,
                destination,
                **kwargs,
            )

        with (
            patch(
                "core.secure_storage.os.open",
                side_effect=tracked_open,
            ),
            patch(
                "core.secure_storage.os.fsync",
                side_effect=tracked_fsync,
            ),
            patch(
                "core.secure_storage.os.replace",
                side_effect=tracked_replace,
            ),
        ):
            self.write(self.new_data)

        self.assertEqual(
            events,
            [
                "temporary_create",
                "file_fsync",
                "replace",
                "directory_fsync",
            ],
        )

        self.assert_private_file(
            self.file_path,
            self.new_data,
        )

        for index in range(100):
            data = (
                self.old_data
                if index % 2 == 0
                else self.new_data
            )

            self.write(data)

            self.assertEqual(
                self.read(),
                data,
            )

            self.assert_no_temporary_files()

        self.assertEqual(
            self.count_open_fds(),
            before_fds,
        )



class TestPrivateFileDeleteOperations(SecureStorageTestCase):
    """
    機密ファイルの安全な削除を検証する。

    削除対象の安全性、削除結果の不確実性、
    ディレクトリの永続化、再試行、
    ファイル記述子の解放を確認する。
    """

    def test_delete_existing_file(self):
        self.write(self.old_data)

        before_fds = self.count_open_fds()

        self.assertIs(
            self.delete(),
            True,
        )

        self.assertFalse(
            self.file_path.exists()
        )

        self.assertIsNone(
            self.read()
        )

        self.assert_no_temporary_files()

        self.assertEqual(
            self.count_open_fds(),
            before_fds,
        )

    def test_delete_missing_file(self):
        original_fsync = os.fsync

        with (
            patch(
                "core.secure_storage.os.unlink"
            ) as mocked_unlink,
            patch(
                "core.secure_storage.os.fsync",
                wraps=original_fsync,
            ) as mocked_fsync,
        ):
            self.assertIs(
                self.delete(),
                False,
            )

            mocked_unlink.assert_not_called()

            mocked_fsync.assert_called_once_with(
                self.directory_fd
            )

        self.assertFalse(
            self.file_path.exists()
        )

    def test_repeated_deletion(self):
        self.write(self.old_data)

        self.assertIs(
            self.delete(),
            True,
        )

        for _ in range(10):
            self.assertIs(
                self.delete(),
                False,
            )

        self.assertIsNone(
            self.read()
        )

    def test_invalid_file_names_rejected(self):
        self.write(self.old_data)

        before_fds = self.count_open_fds()

        invalid_names = (
            None,
            123,
            "",
            ".",
            "..",
            "../outside",
            "/absolute",
            "nested/path",
            "nested\\path",
            "invalid\x00name",
            "invalid\nname",
            "invalid\x7fname",
        )

        for name in invalid_names:
            with self.subTest(name=name):
                with (
                    patch(
                        "core.secure_storage.os.unlink"
                    ) as mocked_unlink,
                    patch(
                        "core.secure_storage.os.fsync"
                    ) as mocked_fsync,
                ):
                    with self.assertRaises(
                        SecureStorageUnsafeError
                    ):
                        self.delete(name)

                    mocked_unlink.assert_not_called()
                    mocked_fsync.assert_not_called()

        self.assertEqual(
            self.read(),
            self.old_data,
        )

        self.assertEqual(
            self.count_open_fds(),
            before_fds,
        )

    def test_symbolic_link_rejected(self):
        target = self.private_root / "target.json"

        target.write_bytes(self.old_data)
        target.chmod(PRIVATE_FILE_MODE)

        self.file_path.symlink_to(target)

        before_fds = self.count_open_fds()

        with patch(
            "core.secure_storage.os.unlink"
        ) as mocked_unlink:
            with self.assertRaises(
                SecureStorageUnsafeError
            ):
                self.delete()

            mocked_unlink.assert_not_called()

        self.assertTrue(
            self.file_path.is_symlink()
        )

        self.assertEqual(
            target.read_bytes(),
            self.old_data,
        )

        self.assertEqual(
            self.count_open_fds(),
            before_fds,
        )

    def test_dangling_symbolic_link_rejected(self):
        target = self.private_root / "missing.json"

        self.file_path.symlink_to(target)

        with patch(
            "core.secure_storage.os.unlink"
        ) as mocked_unlink:
            with self.assertRaises(
                SecureStorageUnsafeError
            ):
                self.delete()

            mocked_unlink.assert_not_called()

        self.assertTrue(
            self.file_path.is_symlink()
        )

        self.assertFalse(
            target.exists()
        )

    def test_hard_link_rejected(self):
        self.write(self.old_data)

        hardlink = (
            self.private_root / "hardlink.json"
        )

        os.link(
            self.file_path,
            hardlink,
        )

        before_fds = self.count_open_fds()

        try:
            for name in (
                self.file_name,
                hardlink.name,
            ):
                with self.subTest(name=name):
                    with patch(
                        "core.secure_storage.os.unlink"
                    ) as mocked_unlink:
                        with self.assertRaises(
                            SecureStorageUnsafeError
                        ):
                            self.delete(name)

                        mocked_unlink.assert_not_called()

            self.assertEqual(
                self.file_path.read_bytes(),
                self.old_data,
            )

            self.assertEqual(
                hardlink.read_bytes(),
                self.old_data,
            )

            self.assertEqual(
                self.file_path.stat().st_nlink,
                2,
            )

        finally:
            hardlink.unlink()

        self.assertEqual(
            self.read(),
            self.old_data,
        )

        self.assertEqual(
            self.count_open_fds(),
            before_fds,
        )

    def test_special_files_rejected(self):
        directory = (
            self.private_root / "directory"
        )

        fifo = self.private_root / "fifo"

        socket_path = (
            self.private_root / "socket"
        )

        directory.mkdir(
            mode=PRIVATE_DIRECTORY_MODE
        )

        os.mkfifo(
            fifo,
            PRIVATE_FILE_MODE,
        )

        with socket.socket(
            socket.AF_UNIX,
            socket.SOCK_STREAM,
        ) as unix_socket:
            unix_socket.bind(
                str(socket_path)
            )

            socket_path.chmod(
                PRIVATE_FILE_MODE
            )

            for path in (
                directory,
                fifo,
                socket_path,
            ):
                with self.subTest(
                    name=path.name
                ):
                    before = path.lstat()

                    with patch(
                        "core.secure_storage.os.unlink"
                    ) as mocked_unlink:
                        with self.assertRaises(
                            SecureStorageUnsafeError
                        ):
                            self.delete(path.name)

                        mocked_unlink.assert_not_called()

                    after = path.lstat()

                    self.assertEqual(
                        before.st_ino,
                        after.st_ino,
                    )

                    self.assertEqual(
                        before.st_mode,
                        after.st_mode,
                    )

    def test_unsafe_file_permissions_rejected(self):
        self.write(self.old_data)

        before_fds = self.count_open_fds()

        for mode in (
            0o644,
            0o640,
            0o666,
            0o777,
            0o400,
            0o700,
            0o4600,
        ):
            with self.subTest(mode=oct(mode)):
                self.file_path.chmod(mode)

                try:
                    with patch(
                        "core.secure_storage.os.unlink"
                    ) as mocked_unlink:
                        with self.assertRaises(
                            SecureStorageUnsafeError
                        ):
                            self.delete()

                        mocked_unlink.assert_not_called()

                    self.assertEqual(
                        stat.S_IMODE(
                            self.file_path.stat().st_mode
                        ),
                        mode,
                    )

                    self.assertEqual(
                        self.file_path.read_bytes(),
                        self.old_data,
                    )

                finally:
                    self.file_path.chmod(
                        PRIVATE_FILE_MODE
                    )

        self.assertEqual(
            self.read(),
            self.old_data,
        )

        self.assertEqual(
            self.count_open_fds(),
            before_fds,
        )

    def test_file_owner_mismatch_rejected(self):
        self.write(self.old_data)

        before_fds = self.count_open_fds()

        original_stat = os.stat

        def mismatched_stat(*args, **kwargs):
            result = original_stat(
                *args,
                **kwargs,
            )

            if stat.S_ISREG(result.st_mode):
                return SimpleNamespace(
                    st_mode=result.st_mode,
                    st_uid=os.geteuid() + 1,
                    st_nlink=result.st_nlink,
                    st_size=result.st_size,
                    st_dev=result.st_dev,
                    st_ino=result.st_ino,
                    st_mtime_ns=result.st_mtime_ns,
                    st_ctime_ns=result.st_ctime_ns,
                )

            return result

        with (
            patch(
                "core.secure_storage.os.stat",
                side_effect=mismatched_stat,
            ),
            patch(
                "core.secure_storage.os.unlink"
            ) as mocked_unlink,
        ):
            with self.assertRaises(
                SecureStorageUnsafeError
            ):
                self.delete()

            mocked_unlink.assert_not_called()

        self.assertEqual(
            self.read(),
            self.old_data,
        )

        self.assertEqual(
            self.count_open_fds(),
            before_fds,
        )

    def test_unsafe_directory_permissions_rejected(self):
        self.write(self.old_data)

        before_fds = self.count_open_fds()

        for mode in (
            0o755,
            0o770,
            0o777,
        ):
            with self.subTest(mode=oct(mode)):
                self.private_root.chmod(mode)

                try:
                    with patch(
                        "core.secure_storage.os.unlink"
                    ) as mocked_unlink:
                        with self.assertRaises(
                            SecureStorageUnsafeError
                        ):
                            self.delete()

                        mocked_unlink.assert_not_called()

                finally:
                    self.private_root.chmod(
                        PRIVATE_DIRECTORY_MODE
                    )

        self.assertEqual(
            self.read(),
            self.old_data,
        )

        self.assertEqual(
            self.count_open_fds(),
            before_fds,
        )

    def test_invalid_directory_fd_rejected(self):
        self.write(self.old_data)

        with patch(
            "core.secure_storage.os.unlink"
        ) as mocked_unlink:
            with self.assertRaises(
                SecureStorageReadError
            ):
                delete_private_file_at(
                    -1,
                    self.file_name,
                )

            mocked_unlink.assert_not_called()

        self.assertEqual(
            self.read(),
            self.old_data,
        )

    def test_unlink_failure(self):
        self.write(self.old_data)

        before_fds = self.count_open_fds()

        sensitive_marker = (
            "dummy-sensitive-unlink-error"
        )

        with (
            patch(
                "core.secure_storage.os.unlink",
                side_effect=OSError(
                    sensitive_marker
                ),
            ) as mocked_unlink,
            patch(
                "core.secure_storage.os.fsync"
            ) as mocked_fsync,
        ):
            with self.assertRaises(
                SecureStorageUncertainError
            ) as caught:
                self.delete()

            mocked_unlink.assert_called_once_with(
                self.file_name,
                dir_fd=self.directory_fd,
            )

            mocked_fsync.assert_not_called()

        self.assertNotIn(
            sensitive_marker,
            str(caught.exception),
        )

        self.assertEqual(
            self.read(),
            self.old_data,
        )

        self.assertEqual(
            self.count_open_fds(),
            before_fds,
        )

    def test_deletion_completed_but_error_reported(self):
        self.write(self.old_data)

        before_fds = self.count_open_fds()

        original_unlink = os.unlink

        sensitive_marker = (
            "dummy-sensitive-uncertain-unlink"
        )

        def uncertain_unlink(
            *args,
            **kwargs,
        ):
            original_unlink(
                *args,
                **kwargs,
            )

            raise OSError(
                sensitive_marker
            )

        with patch(
            "core.secure_storage.os.unlink",
            side_effect=uncertain_unlink,
        ):
            with self.assertRaises(
                SecureStorageUncertainError
            ) as caught:
                self.delete()

        self.assertNotIn(
            sensitive_marker,
            str(caught.exception),
        )

        self.assertFalse(
            self.file_path.exists()
        )

        self.assertIsNone(
            self.read()
        )

        # 削除済みでも永続化を再試行する。
        original_fsync = os.fsync

        with (
            patch(
                "core.secure_storage.os.unlink"
            ) as mocked_unlink,
            patch(
                "core.secure_storage.os.fsync",
                wraps=original_fsync,
            ) as mocked_fsync,
        ):
            self.assertIs(
                self.delete(),
                False,
            )

            mocked_unlink.assert_not_called()

            mocked_fsync.assert_called_once_with(
                self.directory_fd
            )

        self.assertEqual(
            self.count_open_fds(),
            before_fds,
        )

    def test_directory_fsync_failure(self):
        self.write(self.old_data)

        before_fds = self.count_open_fds()

        sensitive_marker = (
            "dummy-sensitive-delete-fsync-error"
        )

        with patch(
            "core.secure_storage.os.fsync",
            side_effect=OSError(
                sensitive_marker
            ),
        ):
            with self.assertRaises(
                SecureStorageUncertainError
            ) as caught:
                self.delete()

        self.assertNotIn(
            sensitive_marker,
            str(caught.exception),
        )

        self.assertFalse(
            self.file_path.exists()
        )

        self.assertIsNone(
            self.read()
        )

        self.assertEqual(
            self.count_open_fds(),
            before_fds,
        )

    def test_deletion_durability_retry(self):
        self.write(self.old_data)

        before_fds = self.count_open_fds()

        with patch(
            "core.secure_storage.os.fsync",
            side_effect=OSError(
                "dummy fsync failure"
            ),
        ):
            with self.assertRaises(
                SecureStorageUncertainError
            ):
                self.delete()

        self.assertFalse(
            self.file_path.exists()
        )

        # ファイルが存在しなくても、
        # fsyncに失敗した場合は成功としない。
        with (
            patch(
                "core.secure_storage.os.unlink"
            ) as mocked_unlink,
            patch(
                "core.secure_storage.os.fsync",
                side_effect=OSError(
                    "dummy repeated fsync failure"
                ),
            ) as mocked_fsync,
        ):
            with self.assertRaises(
                SecureStorageUncertainError
            ):
                self.delete()

            mocked_unlink.assert_not_called()

            mocked_fsync.assert_called_once_with(
                self.directory_fd
            )

        # 障害解消後に永続化を再試行する。
        original_fsync = os.fsync

        with (
            patch(
                "core.secure_storage.os.unlink"
            ) as mocked_unlink,
            patch(
                "core.secure_storage.os.fsync",
                wraps=original_fsync,
            ) as mocked_fsync,
        ):
            self.assertIs(
                self.delete(),
                False,
            )

            mocked_unlink.assert_not_called()

            mocked_fsync.assert_called_once_with(
                self.directory_fd
            )

        self.assertIsNone(
            self.read()
        )

        self.assertEqual(
            self.count_open_fds(),
            before_fds,
        )

    def test_delete_operation_order(self):
        self.write(self.old_data)

        original_stat = os.stat
        original_unlink = os.unlink
        original_fsync = os.fsync

        events = []

        def tracked_stat(
            path,
            *args,
            **kwargs,
        ):
            self.assertEqual(
                path,
                self.file_name,
            )

            self.assertEqual(
                kwargs.get("dir_fd"),
                self.directory_fd,
            )

            self.assertIs(
                kwargs.get("follow_symlinks"),
                False,
            )

            events.append(
                "validate_target"
            )

            return original_stat(
                path,
                *args,
                **kwargs,
            )

        def tracked_unlink(
            path,
            *args,
            **kwargs,
        ):
            self.assertEqual(
                path,
                self.file_name,
            )

            self.assertEqual(
                kwargs.get("dir_fd"),
                self.directory_fd,
            )

            events.append("unlink")

            return original_unlink(
                path,
                *args,
                **kwargs,
            )

        def tracked_fsync(fd):
            self.assertEqual(
                fd,
                self.directory_fd,
            )

            events.append(
                "directory_fsync"
            )

            return original_fsync(fd)

        with (
            patch(
                "core.secure_storage.os.stat",
                side_effect=tracked_stat,
            ),
            patch(
                "core.secure_storage.os.unlink",
                side_effect=tracked_unlink,
            ),
            patch(
                "core.secure_storage.os.fsync",
                side_effect=tracked_fsync,
            ),
        ):
            self.assertIs(
                self.delete(),
                True,
            )

        self.assertEqual(
            events,
            [
                "validate_target",
                "unlink",
                "directory_fsync",
            ],
        )

        self.assertIsNone(
            self.read()
        )

    def test_repeated_operations_without_fd_leak(self):
        before_fds = self.count_open_fds()

        for _ in range(100):
            self.write(self.old_data)

            self.assertIs(
                self.delete(),
                True,
            )

            self.assertIs(
                self.delete(),
                False,
            )

            self.assertIsNone(
                self.read()
            )

            self.assert_no_temporary_files()

        self.assertEqual(
            self.count_open_fds(),
            before_fds,
        )


class TestSecureStorageCompoundFaults(SecureStorageTestCase):
    """Synthetic Linux fault tests; no real credential files are used."""

    marker = "synthetic-os-error-only"

    def fault(self, code=errno.EIO):
        return OSError(code, self.marker)

    def assert_safe_error(self, expected, action):
        try:
            action()
        except SecureStorageError as exc:
            self.assertIs(type(exc), expected)
            self.assertNotIn(self.marker, str(exc))
            self.assertNotIn(self.marker, traceback.format_exc())
            return exc
        self.fail("Expected a secure-storage exception")

    def closing_fault(self):
        # Linux close errors can occur after the FD is released. Close the
        # real descriptor before raising, and detect any repeated attempt.
        real_close = os.close
        closed = []

        def close_once(fd):
            self.assertNotIn(fd, (self.parent_fd, self.directory_fd))
            self.assertNotIn(fd, closed)
            closed.append(fd)
            real_close(fd)
            raise self.fault()

        return closed, close_once

    def snapshot(self, path):
        info = path.lstat()
        return (
            path.read_bytes(), stat.S_IMODE(info.st_mode), info.st_ino,
            info.st_uid, info.st_nlink,
        )

    def test_open_errno_classification(self):
        self.write(self.old_data)
        original = self.snapshot(self.file_path)
        before_fds = self.count_open_fds()
        for action in (
            lambda: open_private_directory_at(self.parent_fd, "public"),
            self.read,
        ):
            for code, expected in (
                (errno.ELOOP, SecureStorageUnsafeError),
                (errno.ENOTDIR, SecureStorageUnsafeError),
                (errno.EIO, SecureStorageReadError),
                (errno.EACCES, SecureStorageReadError),
            ):
                with self.subTest(action=action, code=code):
                    with patch("core.secure_storage.os.open", side_effect=self.fault(code)):
                        self.assert_safe_error(expected, action)
                    self.assertEqual(self.snapshot(self.file_path), original)
                    self.assertEqual(self.count_open_fds(), before_fds)

    def test_directory_primary_exception_survives_close_failure(self):
        self.write(self.old_data)
        original = self.snapshot(self.file_path)
        before_fds = self.count_open_fds()
        inode = self.private_root.stat().st_ino
        for case, expected in (
            ("unsafe", SecureStorageUnsafeError),
            ("sync", SecureStorageUncertainError),
            ("stat", SecureStorageReadError),
        ):
            with self.subTest(case=case):
                closed, close_once = self.closing_fault()
                real_fstat = os.fstat

                def fail_private_fstat(fd):
                    if fd != self.parent_fd:
                        raise self.fault()
                    return real_fstat(fd)

                if case == "unsafe":
                    self.private_root.chmod(0o755)
                try:
                    with ExitStack() as stack:
                        stack.enter_context(patch("core.secure_storage.os.close", side_effect=close_once))
                        if case == "sync":
                            stack.enter_context(patch("core.secure_storage.os.fsync", side_effect=self.fault()))
                        if case == "stat":
                            stack.enter_context(patch("core.secure_storage.os.fstat", side_effect=fail_private_fstat))
                        self.assert_safe_error(
                            expected,
                            lambda: open_private_directory_at(self.parent_fd, "public", create=case == "sync"),
                        )
                    self.assertEqual(len(closed), 1)
                    self.assertEqual(self.private_root.stat().st_ino, inode)
                    self.assertEqual(self.snapshot(self.file_path), original)
                    self.assertEqual(self.count_open_fds(), before_fds)
                finally:
                    self.private_root.chmod(PRIVATE_DIRECTORY_MODE)

    def test_read_close_failure_and_primary_error(self):
        self.write(self.old_data)
        before_fds = self.count_open_fds()
        for case, expected in (
            ("success", SecureStorageReadError),
            ("read", SecureStorageReadError),
            ("unsafe", SecureStorageUnsafeError),
            ("handled-caller-error", SecureStorageReadError),
        ):
            with self.subTest(case=case):
                closed, close_once = self.closing_fault()
                if case == "unsafe":
                    self.file_path.chmod(0o644)
                original = self.snapshot(self.file_path)
                try:
                    with ExitStack() as stack:
                        stack.enter_context(patch("core.secure_storage.os.close", side_effect=close_once))
                        if case == "read":
                            stack.enter_context(patch("core.secure_storage.os.read", side_effect=self.fault()))
                        if case == "handled-caller-error":
                            # An active exception in the caller is not a
                            # primary failure of this read operation.
                            try:
                                raise RuntimeError("synthetic caller error")
                            except RuntimeError:
                                self.assert_safe_error(expected, self.read)
                        else:
                            self.assert_safe_error(expected, self.read)
                    self.assertEqual(len(closed), 1)
                    self.assertEqual(self.snapshot(self.file_path), original)
                    self.assertEqual(self.count_open_fds(), before_fds)
                finally:
                    self.file_path.chmod(PRIVATE_FILE_MODE)
        self.assertEqual(self.read(), self.old_data)

    def test_temporary_close_failure_and_primary_error(self):
        self.write(self.old_data)
        original = self.snapshot(self.file_path)
        before_fds = self.count_open_fds()
        real_fchmod = os.fchmod
        for case, expected in (
            ("success", SecureStorageWriteError),
            ("write", SecureStorageWriteError),
            ("sync", SecureStorageWriteError),
            ("unsafe", SecureStorageUnsafeError),
        ):
            with self.subTest(case=case):
                closed, close_once = self.closing_fault()
                with ExitStack() as stack:
                    stack.enter_context(patch("core.secure_storage.os.close", side_effect=close_once))
                    replace = stack.enter_context(patch("core.secure_storage.os.replace"))
                    if case == "write":
                        stack.enter_context(patch("core.secure_storage.os.write", side_effect=self.fault()))
                    elif case == "sync":
                        stack.enter_context(patch("core.secure_storage.os.fsync", side_effect=self.fault()))
                    elif case == "unsafe":
                        stack.enter_context(patch("core.secure_storage.os.fchmod", side_effect=lambda fd, mode: real_fchmod(fd, 0o640)))
                    self.assert_safe_error(expected, lambda: self.write(self.new_data))
                    replace.assert_not_called()
                self.assertEqual(len(closed), 1)
                self.assertEqual(self.snapshot(self.file_path), original)
                self.assert_no_temporary_files()
                self.assertEqual(self.count_open_fds(), before_fds)

    def test_random_name_generation_failure_is_sanitized(self):
        self.write(self.old_data)
        original = self.snapshot(self.file_path)
        before_fds = self.count_open_fds()
        with (
            patch("core.secure_storage.secrets.token_hex", side_effect=self.fault()) as random_name,
            patch("core.secure_storage.os.open") as opened,
            patch("core.secure_storage.os.replace") as replaced,
        ):
            self.assert_safe_error(SecureStorageWriteError, lambda: self.write(self.new_data))
            random_name.assert_called_once_with(16)
            opened.assert_not_called()
            replaced.assert_not_called()
        self.assertEqual(self.snapshot(self.file_path), original)
        self.assert_no_temporary_files()
        self.assertEqual(self.count_open_fds(), before_fds)

    def test_temporary_name_collision_is_bounded_and_non_destructive(self):
        self.write(self.old_data)
        original = self.snapshot(self.file_path)
        before_fds = self.count_open_fds()
        collision = self.private_root / (".avb-private-" + "a" * 32 + ".tmp")
        collision.write_bytes(b"synthetic collision")
        collision.chmod(PRIVATE_FILE_MODE)
        protected = self.snapshot(collision)
        try:
            with patch("core.secure_storage.secrets.token_hex", return_value="a" * 32) as random_name:
                self.assert_safe_error(SecureStorageWriteError, lambda: self.write(self.new_data))
                self.assertEqual(random_name.call_count, 10)
            self.assertEqual(self.snapshot(self.file_path), original)
            self.assertEqual(self.snapshot(collision), protected)
            with patch("core.secure_storage.secrets.token_hex", side_effect=["a" * 32, "b" * 32]) as random_name:
                self.write(self.new_data)
                self.assertEqual(random_name.call_count, 2)
            self.assertEqual(self.read(), self.new_data)
            self.assertEqual(self.snapshot(collision), protected)
            self.assertEqual(list(self.private_root.glob(".avb-private-*.tmp")), [collision])
        finally:
            collision.unlink()
        self.assert_no_temporary_files()
        self.assertEqual(self.count_open_fds(), before_fds)

    def test_cleanup_uncertainty_overrides_primary_and_close_failure(self):
        self.write(self.old_data)
        original = self.snapshot(self.file_path)
        before_fds = self.count_open_fds()
        closed, close_once = self.closing_fault()
        real_write = os.write
        writes = []

        def partial_then_fail(fd, data):
            if not writes:
                writes.append(fd)
                return real_write(fd, data[:3])
            raise self.fault()

        try:
            with (
                patch("core.secure_storage.os.write", side_effect=partial_then_fail),
                patch("core.secure_storage.os.close", side_effect=close_once),
                patch("core.secure_storage.os.unlink", side_effect=self.fault()),
            ):
                self.assert_safe_error(SecureStorageUncertainError, lambda: self.write(self.new_data))
            self.assertEqual(len(closed), 1)
            self.assertEqual(self.snapshot(self.file_path), original)
            residuals = list(self.private_root.glob(".avb-private-*.tmp"))
            self.assertEqual(len(residuals), 1)
            body, mode, _, owner, links = self.snapshot(residuals[0])
            self.assertEqual((body, mode, owner, links), (self.new_data[:3], PRIVATE_FILE_MODE, os.geteuid(), 1))
            self.assertEqual(self.count_open_fds(), before_fds)
        finally:
            for path in self.private_root.glob(".avb-private-*.tmp"):
                path.unlink()
        self.assert_no_temporary_files()



if __name__ == "__main__":
    unittest.main()
