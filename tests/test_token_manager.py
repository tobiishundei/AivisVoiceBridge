"""R4-B: ownership and lifecycle tests with isolated synthetic storage."""

import asyncio
import errno
from dataclasses import replace
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import traceback
import unittest
from unittest.mock import AsyncMock, Mock, patch

from core.secure_storage import (
    SecureStorageReadError,
    SecureStorageUnsafeError,
    SecureStorageUncertainError,
    SecureStorageWriteError,
)
from twitch.auth_schema import decode_auth_status, encode_auth_status, encode_stored_token
from twitch.auth_state import (
    AuthErrorCode, AuthState, OperationState, OwnershipState, PersistenceState,
)
from twitch import token_manager as tm
from twitch.public_token_storage import (
    DisconnectState, PublicTokenStorage, RefreshState, RejectionReason,
    StoredToken, ValidationState, open_public_token_directory_at,
)
from twitch.oauth import (
    OAuthClientMismatch, OAuthCommunicationError, OAuthInvalidToken,
    OAuthMissingScope, OAuthResponseError, OAuthTokens, TokenValidation, TwitchOAuthClient,
    TWITCH_SCOPES,
)


_CHILD = r'''
import asyncio, os, sys
sys.path.insert(0, sys.argv[1])
from twitch.token_manager import TokenManager
async def apply(value):
    raise AssertionError("unexpected application")
async def main():
    fd = os.open(sys.argv[2], os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        manager = TokenManager(fd, oauth=object(), apply_access_token=apply)
        status = await manager.start()
        print(status.ownership_state.value, flush=True)
        if sys.argv[3] == "hold":
            sys.stdin.readline()
        await manager.stop()
    finally:
        os.close(fd)
asyncio.run(main())
'''


class TokenManagerLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="avb-tm-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.root_fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        self.addCleanup(os.close, self.root_fd)
        self.oauth = Mock()
        self.apply = AsyncMock()
        self.now = 1700000000
        self.managers = []
        self.public = self.root / "tokens" / "public"

    async def asyncTearDown(self):
        for manager in reversed(self.managers):
            await manager.stop()
        self.oauth.assert_not_called()
        self.assertEqual(self.oauth.mock_calls, [])
        self.apply.assert_not_awaited()

    def manager(self, **kwargs):
        kwargs.setdefault("wall_time", lambda: self.now)
        manager = tm.TokenManager(self.root_fd, oauth=self.oauth,
                                  apply_access_token=self.apply, **kwargs)
        self.managers.append(manager)
        return manager

    def check_status(self, status, ownership, *, operation=OperationState.IDLE, code=None):
        self.assertEqual(status.ownership_state, ownership)
        self.assertEqual(status.operation_state, operation)
        self.assertEqual(status.error_code, code)
        self.assertFalse(status.authenticated)
        self.assertIsNone(status.generation)
        self.assertFalse(status.reauthentication_required)
        self.assertEqual(status.persistence_state, PersistenceState.NOT_APPLICABLE)
        self.assertEqual(decode_auth_status(encode_auth_status(status)), status)

    def read_status(self):
        return decode_auth_status((self.public / "auth_status.json").read_bytes())

    def child_command(self, mode):
        return [sys.executable, "-I", "-B", "-c", _CHILD,
                str(Path(__file__).resolve().parents[1]), str(self.root), mode]

    async def test_constructor_is_side_effect_free(self):
        manager = self.manager()
        status = manager.get_status()
        self.check_status(status, OwnershipState.NOT_ACQUIRED)
        self.assertEqual(status.state, AuthState.UNINITIALIZED)
        self.assertEqual(status.updated_at, self.now)
        self.assertFalse((self.root / "tokens").exists())
        self.assertIsNone(manager._saved_token)
        self.assertIsNone(manager._pending_token)
        self.assertIsNone(manager._applied_token)

    async def test_start_creates_private_lock_and_missing_token_status(self):
        manager = self.manager()
        status = await manager.start()
        self.check_status(status, OwnershipState.OWNED)
        self.assertEqual(status.state, AuthState.UNAUTHENTICATED)
        self.assertEqual(self.read_status(), status)
        self.assertEqual({p.name for p in self.public.iterdir()}, {"token.lock", "auth_status.json"})
        self.assertEqual(stat.S_IMODE(self.public.stat().st_mode), 0o700)
        for name in ("token.lock", "auth_status.json"):
            info = (self.public / name).stat()
            self.assertEqual(stat.S_IMODE(info.st_mode), 0o600)
            self.assertEqual(info.st_uid, os.geteuid())
            self.assertEqual(info.st_nlink, 1)
        self.assertFalse(os.get_inheritable(manager._lock_fd))
        self.assertFalse(os.get_inheritable(manager._directory_fd))

    async def test_existing_token_and_legacy_records_untouched(self):
        fd = open_public_token_directory_at(self.root_fd, create=True)
        os.close(fd)
        legacy = self.root / "tokens" / "user_token.json"
        token = self.public / "user_token.json"
        for path in (legacy, token):
            path.write_bytes(b"synthetic-invalid-record")
            path.chmod(0o600)
        before = [(p.read_bytes(), p.stat().st_ino, p.stat().st_mtime_ns) for p in (legacy, token)]
        manager = self.manager()
        await manager.start()
        await manager.stop()
        self.assertEqual(before, [(p.read_bytes(), p.stat().st_ino, p.stat().st_mtime_ns) for p in (legacy, token)])

    async def test_start_idempotent_and_stop_terminal(self):
        manager = self.manager()
        first = await manager.start()
        fd = manager._lock_fd
        self.assertEqual(await manager.start(), first)
        self.assertEqual(manager._lock_fd, fd)
        self.now += 10
        stopped = await manager.stop()
        self.check_status(stopped, OwnershipState.RELEASED, operation=OperationState.STOPPED)
        self.assertEqual(stopped.updated_at, self.now)
        self.check_status(self.read_status(), OwnershipState.OWNED, operation=OperationState.STOPPED)
        self.assertEqual(await manager.stop(), stopped)
        with self.assertRaises(tm.TokenManagerError):
            await manager.start()
        os.fstat(self.root_fd)
        self.assertIsNone(manager._storage)
        self.assertIsNone(manager._directory_fd)
        self.assertIsNone(manager._lock_fd)

    async def test_stop_before_start_does_not_create_storage(self):
        manager = self.manager()
        self.check_status(await manager.stop(), OwnershipState.NOT_ACQUIRED,
                          operation=OperationState.STOPPED)
        self.assertFalse((self.root / "tokens").exists())
        with self.assertRaises(tm.TokenManagerError):
            await manager.start()

    async def test_same_process_independent_manager_contention_and_retry(self):
        first, second = self.manager(), self.manager()
        await first.start()
        lock = self.public / "token.lock"
        inode = lock.stat().st_ino
        notification = (self.public / "auth_status.json").read_bytes()
        self.check_status(await second.start(), OwnershipState.BUSY, code=AuthErrorCode.LOCK_BUSY)
        self.assertIsNone(second._storage)
        self.assertEqual((self.public / "auth_status.json").read_bytes(), notification)
        await first.stop()
        self.check_status(await second.start(), OwnershipState.OWNED)
        self.assertEqual(lock.stat().st_ino, inode)
        await second.stop()
        self.assertEqual(lock.stat().st_ino, inode)

    async def test_busy_stop_cannot_overwrite_owner_status(self):
        factory = Mock(side_effect=AssertionError("storage opened without lock"))
        first, second = self.manager(), self.manager(storage_factory=factory)
        await first.start()
        before = (self.public / "auth_status.json").read_bytes()
        await second.start()
        factory.assert_not_called()
        self.check_status(await second.stop(), OwnershipState.BUSY,
                          operation=OperationState.STOPPED, code=AuthErrorCode.LOCK_BUSY)
        self.assertEqual((self.public / "auth_status.json").read_bytes(), before)

    async def test_other_process_rejected_while_owned(self):
        manager = self.manager()
        await manager.start()
        before = (self.public / "auth_status.json").read_bytes()
        result = await asyncio.to_thread(
            subprocess.run, self.child_command("once"), capture_output=True,
            text=True, check=True, timeout=15,
        )
        self.assertEqual(result.stdout.strip(), "busy")
        self.assertEqual(result.stderr, "")
        self.assertEqual((self.public / "auth_status.json").read_bytes(), before)

    async def test_process_exit_releases_lock_without_unlink(self):
        child = await asyncio.create_subprocess_exec(
            *self.child_command("hold"), stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        try:
            line = await asyncio.wait_for(child.stdout.readline(), timeout=15)
            self.assertEqual(line.strip(), b"owned")
            lock = self.public / "token.lock"
            inode = lock.stat().st_ino
            manager = self.manager()
            self.check_status(await manager.start(), OwnershipState.BUSY, code=AuthErrorCode.LOCK_BUSY)
            # Abrupt process termination, with no application-level stop.
            child.kill()
            await asyncio.wait_for(child.communicate(), timeout=15)
            self.check_status(await manager.start(), OwnershipState.OWNED)
            self.assertEqual(lock.stat().st_ino, inode)
        finally:
            if child.returncode is None:
                child.kill()
                await asyncio.wait_for(child.communicate(), timeout=15)

    async def test_concurrent_start_stop_serialized(self):
        manager = self.manager()
        statuses = await asyncio.gather(*(manager.start() for _ in range(8)))
        self.assertTrue(all(s.ownership_state is OwnershipState.OWNED for s in statuses))
        stops = await asyncio.gather(*(manager.stop() for _ in range(8)))
        self.assertTrue(all(s.ownership_state is OwnershipState.RELEASED for s in stops))
        self.assertEqual(len(set(stops)), 1)

    async def test_cancel_waiting_start_or_stop_does_not_change_state(self):
        manager = self.manager()
        for operation in (manager.start, manager.stop):
            before = manager.get_status()
            async with manager._operation_lock:
                task = asyncio.create_task(operation())
                await asyncio.sleep(0)
                self.assertFalse(task.done())
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                self.assertEqual(manager.get_status(), before)
        self.check_status(await manager.start(), OwnershipState.OWNED)
        async with manager._operation_lock:
            task = asyncio.create_task(manager.stop())
            await asyncio.sleep(0)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.check_status(manager.get_status(), OwnershipState.OWNED)

    async def test_cancellation_during_storage_factory_releases_lock(self):
        def fail(fd):
            raise asyncio.CancelledError
        manager = self.manager(storage_factory=fail)
        with self.assertRaises(asyncio.CancelledError):
            await manager.start()
        self.check_status(manager.get_status(), OwnershipState.ERROR, code=AuthErrorCode.INTERNAL_ERROR)
        self.assertIsNone(manager._lock_fd)
        self.check_status(await self.manager().start(), OwnershipState.OWNED)

    async def test_status_write_failure_is_independent_and_retry_on_stop(self):
        storage = Mock(spec=PublicTokenStorage)
        storage.load_stored_token.return_value = None
        storage.save_auth_status.side_effect = [SecureStorageWriteError("synthetic"), None]
        manager = self.manager(storage_factory=Mock(return_value=storage))
        self.check_status(await manager.start(), OwnershipState.OWNED,
                          code=AuthErrorCode.STATUS_WRITE_FAILED)
        self.assertTrue(manager.status_write_failed)
        storage.load_stored_token.assert_called_once_with()
        storage.load_auth_status.assert_not_called()
        storage.save_stored_token.assert_not_called()
        self.check_status(await manager.stop(), OwnershipState.RELEASED,
                          operation=OperationState.STOPPED)
        self.assertFalse(manager.status_write_failed)
        self.assertEqual(storage.save_auth_status.call_count, 2)
        self.assertFalse(storage.save_auth_status.call_args.args[0].authenticated)

    async def test_stop_status_failure_still_releases_lock(self):
        storage = Mock(spec=PublicTokenStorage)
        storage.load_stored_token.return_value = None
        storage.save_auth_status.side_effect = [None, SecureStorageUncertainError("synthetic")]
        manager = self.manager(storage_factory=lambda fd: storage)
        await manager.start()
        self.check_status(await manager.stop(), OwnershipState.RELEASED,
                          operation=OperationState.STOPPED, code=AuthErrorCode.STATUS_WRITE_FAILED)
        self.check_status(await self.manager().start(), OwnershipState.OWNED)

    async def test_unsafe_storage_directory_blocks_without_status_write(self):
        tokens = self.root / "tokens"
        tokens.mkdir()
        tokens.chmod(0o775)
        manager = self.manager()
        self.check_status(await manager.start(), OwnershipState.ERROR, code=AuthErrorCode.STORAGE_UNSAFE)
        self.assertEqual(stat.S_IMODE(tokens.stat().st_mode), 0o775)
        self.assertFalse(self.public.exists())

    async def test_unsafe_lock_entries_rejected_without_repair(self):
        fd = open_public_token_directory_at(self.root_fd, create=True)
        os.close(fd)
        lock = self.public / "token.lock"
        target = self.public / "other"
        target.write_bytes(b"synthetic")
        target.chmod(0o600)
        for kind in ("symlink", "dangling", "hardlink", "directory", "fifo", "mode"):
            with self.subTest(kind=kind):
                if kind == "symlink": lock.symlink_to(target)
                elif kind == "dangling": lock.symlink_to(self.public / "missing")
                elif kind == "hardlink": os.link(target, lock)
                elif kind == "directory": lock.mkdir(mode=0o700)
                elif kind == "fifo": os.mkfifo(lock, 0o600)
                else:
                    lock.write_bytes(b"synthetic")
                    lock.chmod(0o644)
                before = lock.lstat()
                manager = self.manager()
                self.check_status(await manager.start(), OwnershipState.ERROR, code=AuthErrorCode.STORAGE_UNSAFE)
                after = lock.lstat()
                self.assertEqual((before.st_ino, before.st_mode), (after.st_ino, after.st_mode))
                self.assertFalse((self.public / "auth_status.json").exists())
                if kind == "directory": lock.rmdir()
                else: lock.unlink()
        self.assertEqual(target.read_bytes(), b"synthetic")

    async def test_restrictive_umask_fails_closed_without_chmod(self):
        fd = open_public_token_directory_at(self.root_fd, create=True)
        os.close(fd)
        manager = self.manager()
        old = os.umask(0o777)
        try:
            self.check_status(await manager.start(), OwnershipState.ERROR, code=AuthErrorCode.STORAGE_UNSAFE)
        finally:
            os.umask(old)
        self.assertEqual(stat.S_IMODE((self.public / "token.lock").stat().st_mode), 0)
        self.assertFalse((self.public / "auth_status.json").exists())

    async def test_flock_error_and_retry_no_status_write(self):
        manager = self.manager()
        with patch.object(tm.fcntl, "flock", side_effect=OSError(errno.EIO, "synthetic")):
            self.check_status(await manager.start(), OwnershipState.ERROR, code=AuthErrorCode.LOCK_ERROR)
        self.assertFalse((self.public / "auth_status.json").exists())
        self.check_status(await manager.start(), OwnershipState.OWNED)

    async def test_identity_change_stops_without_notification_overwrite(self):
        manager = self.manager()
        await manager.start()
        # Simulates a non-cooperating same-UID change; detection is not a
        # promise of protection from arbitrary same-UID races.
        lock = self.public / "token.lock"
        lock.rename(self.public / "old-lock")
        lock.touch(mode=0o600)
        before = (self.public / "auth_status.json").read_bytes()
        self.check_status(await manager.start(), OwnershipState.ERROR, code=AuthErrorCode.STORAGE_UNSAFE)
        self.assertEqual((self.public / "auth_status.json").read_bytes(), before)
        self.assertIsNone(manager._lock_fd)

    async def test_stop_close_failure_reported_without_retry(self):
        manager = self.manager()
        await manager.start()
        lock_fd = manager._lock_fd
        directory_fd = manager._directory_fd
        real_close = os.close
        seen = []
        def close(fd):
            real_close(fd)
            if fd in (lock_fd, directory_fd):
                seen.append(fd)
            if fd == lock_fd:
                raise OSError(errno.EIO, "synthetic")
        with patch.object(manager, "_publish_status"), patch.object(tm.os, "close", side_effect=close):
            stopped = await manager.stop()
        self.check_status(stopped, OwnershipState.ERROR, operation=OperationState.STOPPED,
                          code=AuthErrorCode.SHUTDOWN_INCOMPLETE)
        self.assertEqual(seen, [lock_fd, directory_fd])
        self.check_status(await self.manager().start(), OwnershipState.OWNED)

    async def test_clock_failure_at_stop_still_releases_lock(self):
        clock = Mock(return_value=self.now)
        manager = self.manager(wall_time=clock)
        await manager.start()
        clock.side_effect = ValueError("synthetic")
        self.check_status(await manager.stop(), OwnershipState.RELEASED,
                          operation=OperationState.STOPPED, code=AuthErrorCode.INTERNAL_ERROR)
        self.check_status(await self.manager().start(), OwnershipState.OWNED)

    async def test_repeated_lifetimes_no_fd_leak(self):
        before = set(os.listdir("/proc/self/fd"))
        for _ in range(12):
            manager = self.manager()
            await manager.start()
            await manager.stop()
        self.assertEqual(set(os.listdir("/proc/self/fd")), before)

    async def test_cross_loop_rejected(self):
        manager = self.manager()
        await manager.start()
        def other_loop():
            with self.assertRaises(tm.TokenManagerError):
                asyncio.run(manager.stop())
        await asyncio.to_thread(other_loop)
        self.check_status(manager.get_status(), OwnershipState.OWNED)


class TokenLockFaultTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="avb-lock-")
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)
        self.fd = os.open(self.path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        self.addCleanup(os.close, self.fd)

    def test_lock_fsync_failure_preserves_inode_and_releases(self):
        marker = "synthetic-os-message"
        for position in (1, 2):
            with self.subTest(position=position):
                real = os.fsync
                calls = []
                def sync(fd):
                    calls.append(fd)
                    if len(calls) == position:
                        raise OSError(errno.EIO, marker)
                    real(fd)
                with patch.object(tm.os, "fsync", side_effect=sync):
                    try:
                        tm._acquire_token_lock_at(self.fd)
                    except SecureStorageUncertainError:
                        self.assertNotIn(marker, traceback.format_exc())
                    else:
                        self.fail("expected uncertain persistence")
                inode = (self.path / "token.lock").stat().st_ino
                fd = tm._acquire_token_lock_at(self.fd)
                try:
                    self.assertEqual(os.fstat(fd).st_ino, inode)
                finally:
                    os.close(fd)

    def test_lock_open_io_error_is_sanitized(self):
        marker = "synthetic-os-message"
        with patch.object(tm.os, "open", side_effect=OSError(errno.EIO, marker)):
            try:
                tm._acquire_token_lock_at(self.fd)
            except tm.TokenManagerError:
                self.assertNotIn(marker, traceback.format_exc())
            else:
                self.fail("expected lock error")

    def test_lock_owner_mismatch_rejected(self):
        fd = tm._acquire_token_lock_at(self.fd)
        os.close(fd)
        real = os.stat
        def inspect(*args, **kwargs):
            info = real(*args, **kwargs)
            fields = list(info)
            fields[stat.ST_UID] = os.geteuid() + 1
            return os.stat_result(fields)
        with patch.object(tm.os, "stat", side_effect=inspect):
            with self.assertRaises(SecureStorageUnsafeError):
                tm._acquire_token_lock_at(self.fd)

    def test_existing_lock_content_not_truncated(self):
        lock = self.path / "token.lock"
        lock.write_bytes(b"synthetic-existing-lock")
        lock.chmod(0o600)
        inode = lock.stat().st_ino
        fd = tm._acquire_token_lock_at(self.fd)
        os.close(fd)
        self.assertEqual(lock.stat().st_ino, inode)
        self.assertEqual(lock.read_bytes(), b"synthetic-existing-lock")

    def test_invalid_clock_and_descriptor_are_safe(self):
        for value in (True, -1, float("nan"), float("inf"), 1 << 63, "invalid"):
            with self.subTest(value_type=type(value).__name__):
                with self.assertRaises(tm.TokenManagerError):
                    tm.TokenManager(self.fd, oauth=object(), apply_access_token=AsyncMock(), wall_time=lambda: value)
        for value in (True, -1, "invalid"):
            with self.assertRaises(tm.TokenManagerError):
                tm.TokenManager(value, oauth=object(), apply_access_token=AsyncMock())


class TokenManagerValidationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="avb-tmv-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        self.addCleanup(os.close, self.fd)
        self.directory_fd = open_public_token_directory_at(self.fd, create=True)
        self.addCleanup(os.close, self.directory_fd)
        self.storage = PublicTokenStorage(self.directory_fd)
        self.public = self.root / "tokens" / "public"
        self.now = 1700000000
        self.mono = 100.0
        self.oauth = Mock(spec=TwitchOAuthClient)
        self.oauth.client_id = "synthetic-client"
        self.oauth.validate_token = AsyncMock(return_value=self.result())
        self.oauth.refresh_token = AsyncMock(side_effect=AssertionError("unexpected refresh"))
        self.apply = AsyncMock()
        self.managers = []
        self.token = StoredToken(schema_version=1, auth_method="device_code",
            client_id=self.oauth.client_id, generation=7, expected_user_id="synthetic-user",
            user_id="synthetic-user", login="synthetic-login", access_token="synthetic-access",
            refresh_token="synthetic-refresh", token_type="bearer", scopes=TWITCH_SCOPES,
            issued_at=self.now-100, expires_at=self.now+500, validated_at=self.now-60,
            updated_at=self.now-60, validation_state=ValidationState.VERIFIED,
            refresh_state=RefreshState.IDLE, disconnect_state=DisconnectState.NONE,
            rejection_reason=None)

    async def asyncTearDown(self):
        for manager in reversed(self.managers):
            await manager.stop()
        self.oauth.refresh_token.assert_not_awaited()

    def result(self, **kwargs):
        fields = dict(client_id="synthetic-client", user_id="synthetic-user",
                      login="synthetic-login", scopes=TWITCH_SCOPES, expires_in=400)
        fields.update(kwargs)
        return TokenValidation(**fields)

    def manager(self, **kwargs):
        kwargs.setdefault("wall_time", lambda: self.now)
        kwargs.setdefault("monotonic", lambda: self.mono)
        manager = tm.TokenManager(self.fd, oauth=self.oauth,
                                  apply_access_token=self.apply, **kwargs)
        self.managers.append(manager)
        return manager

    def pending(self, expected=None):
        return replace(self.token, validation_state=ValidationState.PENDING,
            expected_user_id=expected, user_id=None, login=None, scopes=(), validated_at=None)

    def seed(self, token=None):
        self.storage.save_stored_token(self.token if token is None else token)

    def check(self, status, state, *, code=None, authenticated=False,
              persistence=PersistenceState.SYNCED, pending=False, reauth=False,
              ownership=OwnershipState.OWNED, operation=OperationState.IDLE):
        self.assertIs(status.state, state)
        self.assertIs(status.error_code, code)
        self.assertIs(status.authenticated, authenticated)
        self.assertIs(status.persistence_state, persistence)
        self.assertIs(status.persistence_pending, pending)
        self.assertIs(status.reauthentication_required, reauth)
        self.assertIs(status.ownership_state, ownership)
        self.assertIs(status.operation_state, operation)
        self.assertEqual(decode_auth_status(encode_auth_status(status)), status)

    async def test_verified_start_saves_before_apply_and_notifies_active_generation(self):
        self.seed()
        legacy = self.root / "tokens" / "user_token.json"
        legacy.write_bytes(b"synthetic legacy")
        manager = self.manager()
        async def validate(value):
            self.assertEqual(value, self.token.access_token)
            self.assertEqual(self.storage.load_stored_token(), self.token)
            self.assertFalse(manager.get_status().authenticated)
            self.assertIs(manager.get_status().operation_state, OperationState.VALIDATING)
            return self.result(login="updated-login", scopes=TWITCH_SCOPES+("extra:scope",))
        async def apply(value):
            self.assertEqual(value, self.token.access_token)
            saved = self.storage.load_stored_token()
            self.assertEqual(saved.login, "updated-login")
            self.assertEqual(saved.validated_at, self.now)
            self.assertIs(saved.validation_state, ValidationState.VERIFIED)
            self.assertEqual(manager._saved_token, saved)
            self.assertIsNone(manager._pending_token)
            self.assertFalse(manager.get_status().authenticated)
            self.assertIs(manager.get_status().operation_state, OperationState.APPLYING)
        self.oauth.validate_token.side_effect = validate
        self.apply.side_effect = apply
        status = await manager.start()
        self.check(status, AuthState.AUTHENTICATED, authenticated=True)
        self.assertEqual(status.generation, 7)
        self.assertEqual(status.login, "updated-login")
        self.assertIsNone(status.display_name)
        self.assertEqual(status.expires_at, self.now+400)
        self.assertEqual(self.storage.load_auth_status(), status)
        self.assertEqual(manager._saved_token, manager._applied_token)
        self.assertEqual(self.storage.load_stored_token().refresh_token, self.token.refresh_token)
        self.assertEqual(legacy.read_bytes(), b"synthetic legacy")
        self.assertEqual(await manager.start(), status)
        self.oauth.validate_token.assert_awaited_once_with(self.token.access_token)
        self.apply.assert_awaited_once_with(self.token.access_token)

    async def test_pending_start_pins_first_user_and_preserves_generation(self):
        for expected in (None, self.token.expected_user_id):
            with self.subTest(pinned=expected is not None):
                self.seed(self.pending(expected))
                manager = self.manager()
                status = await manager.start()
                self.check(status, AuthState.AUTHENTICATED, authenticated=True)
                saved = self.storage.load_stored_token()
                self.assertEqual(saved.expected_user_id, self.token.user_id)
                self.assertEqual(saved.generation, self.token.generation)
                await manager.stop()

    async def test_stale_auth_status_is_not_authority(self):
        self.seed()
        first = self.manager()
        previous = await first.start()
        await first.stop()
        self.storage.delete_stored_token()
        self.storage.save_auth_status(previous)
        self.oauth.validate_token.reset_mock()
        self.apply.reset_mock()
        manager = self.manager()
        self.check(await manager.start(), AuthState.UNAUTHENTICATED,
                   persistence=PersistenceState.NOT_APPLICABLE)
        self.oauth.validate_token.assert_not_awaited()
        self.apply.assert_not_awaited()

    async def test_all_persisted_stop_markers_precede_validation(self):
        for refresh in RefreshState:
            for disconnect in DisconnectState:
                if refresh is RefreshState.IDLE and disconnect is DisconnectState.NONE:
                    continue
                with self.subTest(refresh=refresh, disconnect=disconnect):
                    token = replace(self.token, refresh_state=refresh, disconnect_state=disconnect)
                    self.seed(token)
                    manager = self.manager()
                    status = await manager.start()
                    if disconnect is not DisconnectState.NONE:
                        code = (AuthErrorCode.DISCONNECT_FAILED if disconnect is DisconnectState.LOCAL_PENDING
                                else AuthErrorCode.REVOCATION_UNCERTAIN)
                        self.check(status, AuthState.BLOCKED, code=code)
                    else:
                        self.check(status, AuthState.REAUTHENTICATION_REQUIRED,
                                   code=AuthErrorCode.REFRESH_UNCERTAIN, reauth=True)
                    self.assertEqual(await manager.validate(), status)
                    self.assertEqual(self.storage.load_stored_token(), token)
                    await manager.stop()
        self.oauth.validate_token.assert_not_awaited()
        self.apply.assert_not_awaited()

    async def test_rejected_tokens_never_automatically_validate(self):
        for reason in RejectionReason:
            with self.subTest(reason=reason):
                token = replace(self.token, validation_state=ValidationState.REJECTED, rejection_reason=reason)
                self.seed(token)
                manager = self.manager()
                access = reason is RejectionReason.ACCESS_TOKEN_INVALID
                self.check(await manager.start(), AuthState.DEGRADED if access else AuthState.REAUTHENTICATION_REQUIRED,
                           code=AuthErrorCode(reason.value), reauth=not access)
                self.assertEqual(self.storage.load_stored_token(), token)
                await manager.stop()
        self.oauth.validate_token.assert_not_awaited()
        self.apply.assert_not_awaited()

    async def test_saved_client_mismatch_is_not_rewritten(self):
        token = replace(self.token, client_id="different-client")
        self.seed(token)
        manager = self.manager()
        self.check(await manager.start(), AuthState.REAUTHENTICATION_REQUIRED,
                   code=AuthErrorCode.CLIENT_MISMATCH, reauth=True)
        self.assertEqual(self.storage.load_stored_token(), token)
        self.oauth.validate_token.assert_not_awaited()
        self.apply.assert_not_awaited()

    async def test_corrupt_unsupported_and_unsafe_files_are_preserved(self):
        path = self.public / "user_token.json"
        for data, mode, code in ((b"{",0o600,AuthErrorCode.STORAGE_INVALID),
            (b'{"schema_version":999}',0o600,AuthErrorCode.SCHEMA_UNSUPPORTED),
            (encode_stored_token(self.token),0o644,AuthErrorCode.STORAGE_UNSAFE)):
            with self.subTest(code=code):
                path.write_bytes(data)
                path.chmod(mode)
                before = path.stat()
                manager = self.manager()
                self.check(await manager.start(), AuthState.BLOCKED, code=code,
                           persistence=PersistenceState.NOT_APPLICABLE)
                self.assertEqual(path.read_bytes(), data)
                self.assertEqual((path.stat().st_ino, path.stat().st_mode), (before.st_ino,before.st_mode))
                await manager.stop()
        self.oauth.validate_token.assert_not_awaited()
        self.apply.assert_not_awaited()

    async def test_explicit_validation_can_retry_read_failure(self):
        self.seed()
        manager = self.manager()
        with patch.object(PublicTokenStorage, "load_stored_token", side_effect=SecureStorageReadError("synthetic")):
            self.check(await manager.start(), AuthState.BLOCKED,
                       code=AuthErrorCode.STORAGE_READ_FAILED, persistence=PersistenceState.NOT_APPLICABLE)
        self.oauth.validate_token.assert_not_awaited()
        self.check(await manager.validate(), AuthState.AUTHENTICATED, authenticated=True)

    async def test_definite_oauth_rejections_are_persisted_and_not_applied(self):
        for exc, reason in ((OAuthInvalidToken,RejectionReason.ACCESS_TOKEN_INVALID),
                            (OAuthClientMismatch,RejectionReason.CLIENT_MISMATCH),
                            (OAuthMissingScope,RejectionReason.SCOPE_MISSING)):
            with self.subTest(reason=reason):
                self.seed()
                self.oauth.validate_token.side_effect = exc("synthetic private response")
                manager = self.manager()
                access = reason is RejectionReason.ACCESS_TOKEN_INVALID
                self.check(await manager.start(), AuthState.DEGRADED if access else AuthState.REAUTHENTICATION_REQUIRED,
                           code=AuthErrorCode(reason.value), reauth=not access)
                stored = self.storage.load_stored_token()
                self.assertIs(stored.validation_state, ValidationState.REJECTED)
                self.assertIs(stored.rejection_reason, reason)
                self.assertEqual(stored.generation, self.token.generation)
                self.assertNotIn(b"synthetic private response", (self.public/"auth_status.json").read_bytes())
                await manager.stop()
        self.apply.assert_not_awaited()

    async def test_returned_identity_and_scope_mismatch_block_application(self):
        for result, reason in ((self.result(client_id="other-client"), RejectionReason.CLIENT_MISMATCH),
            (self.result(user_id="other-user"), RejectionReason.USER_MISMATCH),
            (self.result(scopes=("user:write:chat",)), RejectionReason.SCOPE_MISSING)):
            with self.subTest(reason=reason):
                self.seed(self.pending(self.token.expected_user_id))
                self.oauth.validate_token.return_value = result
                manager = self.manager()
                status = await manager.start()
                self.check(status, AuthState.REAUTHENTICATION_REQUIRED, code=AuthErrorCode(reason.value), reauth=True)
                self.assertIsNone(status.user_id)
                self.assertEqual(self.storage.load_stored_token().rejection_reason, reason)
                await manager.stop()
        self.apply.assert_not_awaited()

    async def test_invalid_oauth_result_does_not_replace_saved_token(self):
        cases = (object(), self.result(expires_in=True), self.result(expires_in=-1),
                 self.result(expires_in=1<<63), self.result(user_id="bad user"),
                 self.result(login=""), self.result(scopes=[*TWITCH_SCOPES]),
                 self.result(scopes=TWITCH_SCOPES+("bad scope",)))
        for result in cases:
            with self.subTest(result_type=type(result).__name__):
                self.seed()
                self.oauth.validate_token.return_value = result
                manager = self.manager()
                self.check(await manager.start(), AuthState.DEGRADED, code=AuthErrorCode.OAUTH_RESPONSE_ERROR)
                self.assertEqual(self.storage.load_stored_token(), self.token)
                await manager.stop()
        self.apply.assert_not_awaited()

    async def test_zero_or_elapsed_lifetime_never_applies(self):
        for seconds in (0,1):
            self.seed()
            async def validate(value):
                self.mono += 1
                return self.result(expires_in=seconds)
            self.oauth.validate_token.side_effect = validate
            manager = self.manager()
            self.check(await manager.start(), AuthState.DEGRADED, code=AuthErrorCode.ACCESS_TOKEN_INVALID)
            self.assertIs(self.storage.load_stored_token().validation_state, ValidationState.REJECTED)
            await manager.stop()
        self.apply.assert_not_awaited()

    async def test_temporary_startup_failure_does_not_use_historical_validation(self):
        for exc, code in ((OAuthCommunicationError,AuthErrorCode.NETWORK_ERROR),
                          (OAuthResponseError,AuthErrorCode.OAUTH_RESPONSE_ERROR)):
            self.seed()
            self.oauth.validate_token.side_effect = exc("synthetic private response")
            manager = self.manager()
            self.check(await manager.start(), AuthState.DEGRADED, code=code)
            self.assertEqual(self.storage.load_stored_token(), self.token)
            self.assertIsNone(manager._applied_token)
            await manager.stop()
        self.apply.assert_not_awaited()

    async def test_transient_revalidation_retains_only_bounded_applied_token(self):
        self.seed()
        manager = self.manager()
        await manager.start()
        active = manager._applied_token
        self.oauth.validate_token.side_effect = OAuthCommunicationError("synthetic")
        self.mono += 399
        self.check(await manager.validate(), AuthState.DEGRADED, code=AuthErrorCode.NETWORK_ERROR, authenticated=True)
        self.assertIs(manager._applied_token, active)
        self.mono += 1
        self.check(manager.get_status(), AuthState.DEGRADED, code=AuthErrorCode.NETWORK_ERROR)
        self.assertIsNone(manager._applied_token)
        self.check(await manager.validate(), AuthState.DEGRADED, code=AuthErrorCode.NETWORK_ERROR)
        self.apply.assert_awaited_once()

    async def test_hourly_limit_wall_clock_and_monotonic_rollback_fail_closed(self):
        for fault in ("hourly", "wall", "mono"):
            with self.subTest(fault=fault):
                self.now = 1700000000
                self.mono = 100.0
                self.seed()
                self.oauth.validate_token.return_value = self.result(expires_in=7200)
                manager = self.manager()
                await manager.start()
                if fault == "hourly":
                    self.mono += 3599
                    self.assertTrue(manager.get_status().authenticated)
                    self.mono += 1
                    self.now -= 100  # wall rollback cannot extend monotonic limit
                elif fault == "wall":
                    self.now += 7200
                else:
                    self.mono -= 1
                self.assertFalse(manager.get_status().authenticated)
                self.assertIsNone(manager._applied_token)
                self.now = 1700000000
                self.mono = 100000.0
                self.assertFalse(manager.get_status().authenticated)
                await manager.stop()

    async def test_wall_clock_before_issuance_blocks_validation_result(self):
        self.seed(replace(self.token, issued_at=self.now+1, expires_at=self.now+500))
        manager = self.manager()
        self.check(await manager.start(), AuthState.BLOCKED, code=AuthErrorCode.INTERNAL_ERROR)
        self.oauth.validate_token.assert_not_awaited()
        self.apply.assert_not_awaited()

    async def test_verified_save_failures_keep_pending_without_apply_or_reload(self):
        for exc, code, persistence, state in (
            (SecureStorageWriteError, AuthErrorCode.STORAGE_WRITE_FAILED, PersistenceState.PENDING, AuthState.DEGRADED),
            (SecureStorageUncertainError, AuthErrorCode.STORAGE_UNCERTAIN, PersistenceState.UNCERTAIN, AuthState.DEGRADED),
            (SecureStorageUnsafeError, AuthErrorCode.STORAGE_UNSAFE, PersistenceState.FAILED, AuthState.BLOCKED)):
            with self.subTest(code=code):
                self.seed()
                self.oauth.validate_token.reset_mock()
                manager = self.manager()
                with patch.object(PublicTokenStorage, "save_stored_token", side_effect=exc("synthetic")) as save:
                    status = await manager.start()
                    self.check(status, state, code=code, persistence=persistence, pending=True)
                    self.assertEqual(await manager.validate(), status)
                    self.assertEqual(save.call_count, 1)
                self.assertIsNotNone(manager._pending_token)
                self.assertEqual(manager._saved_token, self.token)
                self.assertEqual(self.storage.load_stored_token(), self.token)
                self.oauth.validate_token.assert_awaited_once()
                self.assertIs((await manager.stop()).error_code, AuthErrorCode.SHUTDOWN_INCOMPLETE)
        self.apply.assert_not_awaited()

    async def test_save_result_unknown_after_real_replace_still_not_applied(self):
        self.seed()
        original = PublicTokenStorage.save_stored_token
        def uncertain(storage, token):
            original(storage, token)
            raise SecureStorageUncertainError("synthetic")
        manager = self.manager()
        with patch.object(PublicTokenStorage,"save_stored_token",uncertain):
            status = await manager.start()
        self.check(status, AuthState.DEGRADED, code=AuthErrorCode.STORAGE_UNCERTAIN,
                   persistence=PersistenceState.UNCERTAIN, pending=True)
        self.assertEqual(self.storage.load_stored_token(), manager._pending_token)
        self.assertEqual(manager._saved_token, self.token)
        self.apply.assert_not_awaited()

    async def test_rejected_save_failure_disables_old_applied_generation(self):
        self.seed()
        manager = self.manager()
        await manager.start()
        self.oauth.validate_token.side_effect = OAuthMissingScope("synthetic")
        with patch.object(PublicTokenStorage,"save_stored_token",side_effect=SecureStorageWriteError("synthetic")):
            self.check(await manager.validate(), AuthState.REAUTHENTICATION_REQUIRED,
                code=AuthErrorCode.STORAGE_WRITE_FAILED, reauth=True,
                persistence=PersistenceState.PENDING, pending=True)
        self.assertIsNone(manager._applied_token)
        self.assertIs(manager._pending_token.rejection_reason, RejectionReason.SCOPE_MISSING)
        self.apply.assert_awaited_once()

    async def test_revalidation_save_failure_may_retain_only_previous_applied_snapshot(self):
        self.seed()
        manager = self.manager()
        await manager.start()
        old = manager._applied_token
        self.now += 10
        self.mono += 10
        self.oauth.validate_token.return_value = self.result(login="new-login")
        with patch.object(PublicTokenStorage,"save_stored_token",side_effect=SecureStorageWriteError("synthetic")):
            status = await manager.validate()
        self.check(status, AuthState.DEGRADED, code=AuthErrorCode.STORAGE_WRITE_FAILED,
                   persistence=PersistenceState.PENDING, pending=True, authenticated=True)
        self.assertEqual(status.login, old.login)
        self.assertEqual(status.validated_at, old.validated_at)
        self.assertEqual(manager._pending_token.login, "new-login")
        self.assertIs(manager._applied_token, old)
        self.apply.assert_awaited_once()

    async def test_shorter_revalidated_lifetime_caps_old_snapshot_on_save_failure(self):
        self.seed()
        manager = self.manager()
        await manager.start()
        old = manager._applied_token
        self.mono += 10
        self.now += 10
        self.oauth.validate_token.return_value = self.result(expires_in=5)
        with patch.object(PublicTokenStorage, "save_stored_token", side_effect=SecureStorageWriteError("synthetic")):
            status = await manager.validate()
        self.check(status, AuthState.DEGRADED, code=AuthErrorCode.STORAGE_WRITE_FAILED,
                   persistence=PersistenceState.PENDING, pending=True, authenticated=True)
        self.assertEqual(status.expires_at, self.now+5)
        self.assertEqual(status.validated_at, old.validated_at)
        self.assertIs(manager._applied_token, old)
        self.mono += 5
        self.assertFalse(manager.get_status().authenticated)
        self.assertIsNone(manager._applied_token)
        self.assertIsNotNone(manager._pending_token)
        self.apply.assert_awaited_once()

    async def test_cancel_during_save_result_unknown_keeps_pending_on_explicit_validation(self):
        self.seed()
        manager = self.manager()
        await manager.start()
        with patch.object(PublicTokenStorage, "save_stored_token", side_effect=asyncio.CancelledError):
            with self.assertRaises(asyncio.CancelledError):
                await manager.validate()
        status = manager.get_status()
        self.check(status, AuthState.DEGRADED, code=AuthErrorCode.AUTHORIZATION_CANCELLED,
                   persistence=PersistenceState.UNCERTAIN, pending=True)
        self.assertEqual(self.storage.load_auth_status(), status)
        self.assertIsNotNone(manager._pending_token)
        self.assertIsNone(manager._applied_token)
        self.apply.assert_awaited_once()

    async def test_unexpected_adapter_exception_is_sanitized_and_blocks(self):
        self.seed()
        manager = self.manager()
        self.oauth.validate_token.side_effect = RuntimeError("synthetic private response")
        self.check(await manager.start(), AuthState.BLOCKED, code=AuthErrorCode.INTERNAL_ERROR)
        self.assertEqual(self.storage.load_stored_token(), self.token)
        self.assertNotIn(b"synthetic private response", (self.public/"auth_status.json").read_bytes())
        self.apply.assert_not_awaited()

    async def test_apply_failure_never_reports_old_token_as_active(self):
        self.seed()
        manager = self.manager()
        await manager.start()
        self.apply.side_effect = RuntimeError("synthetic private response")
        self.check(await manager.validate(), AuthState.DEGRADED, code=AuthErrorCode.TOKEN_APPLY_FAILED)
        self.assertIsNone(manager._applied_token)
        self.assertIsNone(manager._pending_token)
        self.assertIs(self.storage.load_stored_token().validation_state, ValidationState.VERIFIED)
        self.assertNotIn(b"synthetic private response", (self.public/"auth_status.json").read_bytes())
        self.apply.side_effect = None
        self.check(await manager.validate(), AuthState.AUTHENTICATED, authenticated=True)

    async def test_expiry_during_apply_cannot_report_authenticated(self):
        self.seed()
        manager = self.manager()
        async def apply(value):
            self.mono += 400
        self.apply.side_effect = apply
        self.check(await manager.start(), AuthState.DEGRADED, code=AuthErrorCode.ACCESS_TOKEN_INVALID)
        self.assertIsNone(manager._applied_token)
        self.apply.assert_awaited_once()

    async def test_expiry_during_save_prevents_application(self):
        self.seed()
        manager = self.manager()
        original = PublicTokenStorage.save_stored_token
        def save(storage, token):
            original(storage, token)
            self.mono += 400
        with patch.object(PublicTokenStorage, "save_stored_token", save):
            self.check(await manager.start(), AuthState.DEGRADED, code=AuthErrorCode.ACCESS_TOKEN_INVALID)
        self.apply.assert_not_awaited()
        self.assertIs(self.storage.load_stored_token().validation_state, ValidationState.VERIFIED)

    async def test_cancel_startup_application_does_not_report_authentication(self):
        self.seed()
        manager = self.manager()
        event = asyncio.Event()
        async def apply(value):
            event.set()
            await asyncio.Future()
        self.apply.side_effect = apply
        task = asyncio.create_task(manager.start())
        await asyncio.wait_for(event.wait(), 5)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.check(manager.get_status(), AuthState.DEGRADED, code=AuthErrorCode.AUTHORIZATION_CANCELLED,
                   persistence=PersistenceState.NOT_APPLICABLE, ownership=OwnershipState.RELEASED)
        self.assertIsNone(manager._lock_fd)
        self.assertIsNone(manager._applied_token)
        self.assertFalse(self.storage.load_auth_status().authenticated)
        self.assertIs(self.storage.load_stored_token().validation_state, ValidationState.VERIFIED)
        self.apply.side_effect = None
        self.check(await manager.start(), AuthState.AUTHENTICATED, authenticated=True)

    async def test_status_write_failure_does_not_undo_verified_save_or_apply(self):
        self.seed()
        manager = self.manager()
        with patch.object(PublicTokenStorage,"save_auth_status",side_effect=SecureStorageWriteError("synthetic")):
            status = await manager.start()
        self.check(status, AuthState.AUTHENTICATED, authenticated=True, code=AuthErrorCode.STATUS_WRITE_FAILED)
        self.assertTrue(manager.status_write_failed)
        self.assertEqual(manager._saved_token, self.storage.load_stored_token())
        self.apply.assert_awaited_once()
        self.check(await manager.validate(), AuthState.AUTHENTICATED, authenticated=True)
        self.assertFalse(manager.status_write_failed)

    async def test_stop_after_authentication_publishes_schema_valid_snapshot(self):
        self.seed()
        manager = self.manager()
        await manager.start()
        token = self.storage.load_stored_token()
        stopped = await manager.stop()
        self.check(stopped, AuthState.UNAUTHENTICATED, operation=OperationState.STOPPED,
                   ownership=OwnershipState.RELEASED)
        disk = self.storage.load_auth_status()
        self.assertEqual(disk, replace(stopped, ownership_state=OwnershipState.OWNED))
        self.assertEqual(self.storage.load_stored_token(), token)
        self.assertIsNone(manager._applied_token)
        with self.assertRaises(tm.TokenManagerError):
            await manager.validate()

    async def test_cancel_startup_validation_releases_lock_and_allows_explicit_restart(self):
        self.seed()
        manager = self.manager()
        event = asyncio.Event()
        async def validate(value):
            event.set()
            await asyncio.Future()
        self.oauth.validate_token.side_effect = validate
        task = asyncio.create_task(manager.start())
        await asyncio.wait_for(event.wait(), 5)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertIsNone(manager._lock_fd)
        self.check(manager.get_status(), AuthState.DEGRADED,
                   code=AuthErrorCode.AUTHORIZATION_CANCELLED,
                   persistence=PersistenceState.NOT_APPLICABLE, ownership=OwnershipState.RELEASED)
        self.assertEqual(self.storage.load_stored_token(), self.token)
        self.oauth.validate_token.side_effect = None
        self.check(await manager.start(), AuthState.AUTHENTICATED, authenticated=True)

    async def test_cancel_apply_during_explicit_validation_keeps_owner_but_not_authentication(self):
        self.seed()
        manager = self.manager()
        await manager.start()
        event = asyncio.Event()
        async def apply(value):
            event.set()
            await asyncio.Future()
        self.apply.side_effect = apply
        task = asyncio.create_task(manager.validate())
        await asyncio.wait_for(event.wait(), 5)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.check(manager.get_status(), AuthState.DEGRADED, code=AuthErrorCode.AUTHORIZATION_CANCELLED)
        self.assertIsNone(manager._applied_token)
        self.assertEqual(self.storage.load_auth_status(), manager.get_status())
        self.assertIsNotNone(manager._lock_fd)
        self.apply.side_effect = None
        self.check(await manager.validate(), AuthState.AUTHENTICATED, authenticated=True)

    async def test_lock_identity_change_during_validation_blocks_save_and_apply(self):
        self.seed()
        manager = self.manager()
        async def validate(value):
            path = self.public/"token.lock"
            path.rename(self.public/"old-lock")
            path.touch(mode=0o600)
            return self.result()
        self.oauth.validate_token.side_effect = validate
        status = await manager.start()
        self.check(status, AuthState.BLOCKED, code=AuthErrorCode.STORAGE_UNSAFE,
                   persistence=PersistenceState.NOT_APPLICABLE, ownership=OwnershipState.ERROR)
        self.assertEqual(self.storage.load_stored_token(), self.token)
        self.apply.assert_not_awaited()

    async def test_stop_and_validation_are_serialized_and_busy_manager_never_loads(self):
        self.seed()
        manager = self.manager()
        enter, release = asyncio.Event(), asyncio.Event()
        async def validate(value):
            enter.set()
            await release.wait()
            return self.result()
        self.oauth.validate_token.side_effect = validate
        start = asyncio.create_task(manager.start())
        await asyncio.wait_for(enter.wait(), 5)
        second = self.manager(storage_factory=Mock(side_effect=AssertionError("must not create storage")))
        self.assertIs((await second.start()).ownership_state, OwnershipState.BUSY)
        stop = asyncio.create_task(manager.stop())
        await asyncio.sleep(0)
        self.assertFalse(stop.done())
        release.set()
        self.assertTrue((await start).authenticated)
        self.assertFalse((await stop).authenticated)
        self.oauth.validate_token.assert_awaited_once()
        self.apply.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()


class TokenManagerRefreshTests(unittest.IsolatedAsyncioTestCase):
    # Reuse fixtures, not the existing TestCase's test methods.
    result = TokenManagerValidationTests.result
    manager = TokenManagerValidationTests.manager
    seed = TokenManagerValidationTests.seed
    pending = TokenManagerValidationTests.pending
    check = TokenManagerValidationTests.check

    async def asyncSetUp(self):
        await TokenManagerValidationTests.asyncSetUp(self)
        self.oauth.refresh_token = AsyncMock(return_value=self.pair())

    async def asyncTearDown(self):
        for manager in reversed(self.managers):
            if manager._rotation_pending and manager._lock_fd is not None:
                await manager.retry_persistence()
            await manager.stop()
            self.assertIsNone(manager._lock_fd)
            self.assertIsNone(manager._directory_fd)

    def pair(self, **kwargs):
        fields = dict(access_token="synthetic-access-next", refresh_token="synthetic-refresh-next",
                      expires_in=800)
        fields.update(kwargs)
        return OAuthTokens(**fields)

    async def owned(self, token=None):
        self.seed(token)
        manager = self.manager()
        await manager.start()
        return manager

    def advance(self, seconds, *, wall=True):
        self.mono += seconds
        if wall:
            self.now += seconds

    async def test_refresh_persists_marker_pair_and_verified_model_before_apply(self):
        manager = await self.owned()
        events = []
        original = PublicTokenStorage.save_stored_token
        def save(storage, token):
            events.append(("save", token.generation, token.refresh_state, token.validation_state))
            original(storage, token)
        async def rotate(value):
            self.assertEqual(value, self.token.refresh_token)
            marker = self.storage.load_stored_token()
            self.assertIs(marker.refresh_state, RefreshState.IN_PROGRESS)
            self.assertEqual(marker.generation, 7)
            self.assertTrue(manager.get_status().authenticated)
            self.assertEqual(manager.get_status().generation, 7)
            events.append("refresh")
            return self.pair()
        async def validate(value):
            token = self.storage.load_stored_token()
            self.assertEqual(value, token.access_token)
            self.assertIs(token.validation_state, ValidationState.PENDING)
            self.assertEqual(token.expected_user_id, self.token.expected_user_id)
            self.assertEqual(token.generation, 8)
            self.assertIsNone(token.validated_at)
            self.assertEqual(token.scopes, ())
            events.append("validate")
            return self.result(expires_in=600)
        async def apply(value):
            token = self.storage.load_stored_token()
            self.assertEqual(value, token.access_token)
            self.assertIs(token.validation_state, ValidationState.VERIFIED)
            self.assertFalse(manager.get_status().authenticated)
            events.append("apply")
        self.oauth.refresh_token.side_effect = rotate
        self.oauth.validate_token.side_effect = validate
        self.apply.side_effect = apply
        with patch.object(PublicTokenStorage, "save_stored_token", save):
            status = await manager.refresh()
        self.check(status, AuthState.AUTHENTICATED, authenticated=True)
        self.assertEqual(status.generation, 8)
        self.assertEqual(events, [
            ("save", 7, RefreshState.IN_PROGRESS, ValidationState.VERIFIED), "refresh",
            ("save", 8, RefreshState.IDLE, ValidationState.PENDING), "validate",
            ("save", 8, RefreshState.IDLE, ValidationState.VERIFIED), "apply"])
        self.assertEqual(self.storage.load_stored_token(), manager._applied_token)
        self.assertEqual(manager._saved_token.refresh_token, self.pair().refresh_token)
        self.assertNotIn(self.pair().refresh_token, repr(status))
        self.assertNotIn(self.pair().access_token, repr(status))

    async def test_marker_failure_cannot_send_and_retry_is_persistence_only(self):
        for exc in (SecureStorageWriteError, SecureStorageUncertainError):
            with self.subTest(exc=exc):
                manager = await self.owned()
                self.oauth.refresh_token.reset_mock()
                self.oauth.validate_token.reset_mock()
                self.apply.reset_mock()
                with patch.object(PublicTokenStorage, "save_stored_token", side_effect=exc("synthetic")):
                    status = await manager.refresh()
                self.assertTrue(status.persistence_pending)
                self.assertTrue(status.authenticated)
                self.assertEqual(status.generation, 7)
                self.assertIs(manager._pending_token.refresh_state, RefreshState.IN_PROGRESS)
                self.oauth.refresh_token.assert_not_awaited()
                self.assertEqual(await manager.refresh(), status)
                self.assertEqual(await manager.validate(), status)
                await manager.retry_persistence()
                self.oauth.refresh_token.assert_not_awaited()
                self.oauth.validate_token.assert_not_awaited()
                self.apply.assert_not_awaited()
                self.assertIs(self.storage.load_stored_token().refresh_state, RefreshState.IN_PROGRESS)
                self.assertTrue((await manager.refresh()).authenticated)
                self.oauth.refresh_token.assert_awaited_once_with(self.token.refresh_token)
                await manager.stop()

    async def test_marker_uncertain_after_real_replace_still_prevents_send(self):
        manager = await self.owned()
        original = PublicTokenStorage.save_stored_token
        def uncertain(storage, token):
            original(storage, token)
            raise SecureStorageUncertainError("synthetic")
        with patch.object(PublicTokenStorage, "save_stored_token", uncertain):
            status = await manager.refresh()
        self.assertIs(status.persistence_state, PersistenceState.UNCERTAIN)
        self.assertIs(self.storage.load_stored_token().refresh_state, RefreshState.IN_PROGRESS)
        self.oauth.refresh_token.assert_not_awaited()
        await manager.stop()
        replacement = self.manager()
        self.assertTrue((await replacement.start()).reauthentication_required)
        await replacement.refresh()
        self.oauth.refresh_token.assert_not_awaited()

    async def test_invalid_refresh_is_rejected_and_never_replayed(self):
        manager = await self.owned()
        self.oauth.refresh_token.side_effect = OAuthInvalidToken("synthetic")
        status = await manager.refresh()
        self.check(status, AuthState.REAUTHENTICATION_REQUIRED,
                   code=AuthErrorCode.REFRESH_TOKEN_INVALID, reauth=True)
        token = self.storage.load_stored_token()
        self.assertIs(token.rejection_reason, RejectionReason.REFRESH_TOKEN_INVALID)
        self.assertIs(token.refresh_state, RefreshState.IDLE)
        await manager.refresh()
        self.advance(3600)
        await manager.maintain()
        await manager.stop()
        await self.manager().start()
        self.oauth.refresh_token.assert_awaited_once()

    async def test_ambiguous_response_never_replayed_in_same_or_new_manager(self):
        for exc in (OAuthCommunicationError, OAuthResponseError, RuntimeError):
            with self.subTest(exc=exc):
                manager = await self.owned()
                self.oauth.refresh_token.reset_mock()
                self.oauth.refresh_token.side_effect = exc("synthetic-raw-marker")
                status = await manager.refresh()
                self.check(status, AuthState.REAUTHENTICATION_REQUIRED,
                           code=AuthErrorCode.REFRESH_UNCERTAIN, reauth=True)
                self.assertIs(self.storage.load_stored_token().refresh_state, RefreshState.UNCERTAIN)
                self.assertNotIn("synthetic-raw-marker", repr(status))
                await manager.refresh()
                await manager.validate()
                await manager.maintain()
                await manager.stop()
                next_manager = self.manager()
                self.assertTrue((await next_manager.start()).reauthentication_required)
                await next_manager.refresh()
                self.oauth.refresh_token.assert_awaited_once()
                await next_manager.stop()
                await asyncio.sleep(0)

    async def test_uncertain_marker_write_failure_keeps_durable_in_progress(self):
        manager = await self.owned()
        original = PublicTokenStorage.save_stored_token
        def save(storage, token):
            if token.refresh_state is RefreshState.UNCERTAIN:
                raise SecureStorageWriteError("synthetic")
            original(storage, token)
        self.oauth.refresh_token.side_effect = OAuthCommunicationError("synthetic")
        with patch.object(PublicTokenStorage, "save_stored_token", save):
            status = await manager.refresh()
        self.assertTrue(status.reauthentication_required)
        self.assertTrue(status.persistence_pending)
        self.assertIs(self.storage.load_stored_token().refresh_state, RefreshState.IN_PROGRESS)
        self.assertIs(manager._pending_token.refresh_state, RefreshState.UNCERTAIN)
        self.advance(5)
        status = await manager.maintain()
        self.check(status, AuthState.REAUTHENTICATION_REQUIRED, code=AuthErrorCode.REFRESH_UNCERTAIN, reauth=True)
        await manager.refresh()
        self.oauth.refresh_token.assert_awaited_once()

    async def test_cancelled_refresh_persists_uncertainty_and_propagates_cancel(self):
        manager = await self.owned()
        entered = asyncio.Event()
        async def rotate(value):
            entered.set()
            await asyncio.Event().wait()
        self.oauth.refresh_token.side_effect = rotate
        task = asyncio.create_task(manager.refresh())
        await entered.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(manager.get_status().reauthentication_required)
        self.assertFalse(manager.get_status().authenticated)
        self.assertIs(self.storage.load_stored_token().refresh_state, RefreshState.UNCERTAIN)
        await manager.refresh()
        self.oauth.refresh_token.assert_awaited_once()

    async def test_malformed_refresh_results_fail_closed_without_fabricating_lifetime(self):
        for result in (None, self.pair(expires_in=True), self.pair(expires_in=0),
                       self.pair(expires_in=-1), self.pair(expires_in=1 << 63),
                       self.pair(refresh_token=""), self.pair(access_token="x y"),
                       self.pair(access_token="a"*65536)):
            with self.subTest(kind=type(result).__name__):
                manager = await self.owned()
                self.oauth.refresh_token.reset_mock()
                self.oauth.refresh_token.return_value = result
                status = await manager.refresh()
                self.assertIs(status.error_code, AuthErrorCode.REFRESH_UNCERTAIN)
                self.assertFalse(status.authenticated)
                token = self.storage.load_stored_token()
                self.assertEqual(token.generation, 7)
                self.assertIs(token.refresh_state, RefreshState.UNCERTAIN)
                await manager.refresh()
                self.oauth.refresh_token.assert_awaited_once()
                await manager.stop()
                await asyncio.sleep(0)

    async def test_rotated_save_failure_retains_pair_and_old_active_generation(self):
        manager = await self.owned()
        self.oauth.validate_token.reset_mock()
        self.apply.reset_mock()
        original = PublicTokenStorage.save_stored_token
        def save(storage, token):
            if token.generation == 8:
                raise SecureStorageWriteError("synthetic")
            original(storage, token)
        with patch.object(PublicTokenStorage, "save_stored_token", save):
            status = await manager.refresh()
            self.check(status, AuthState.DEGRADED, authenticated=True, pending=True,
                       persistence=PersistenceState.PENDING, code=AuthErrorCode.STORAGE_WRITE_FAILED)
            self.assertEqual(status.generation, 7)
            retained = manager._pending_token
            self.assertEqual(retained.generation, 8)
            self.assertEqual(retained.refresh_token, self.pair().refresh_token)
            self.assertEqual(await manager.refresh(), status)
            self.assertEqual(await manager.validate(), status)
        self.assertIs(self.storage.load_stored_token().refresh_state, RefreshState.IN_PROGRESS)
        self.oauth.validate_token.assert_not_awaited()
        self.apply.assert_not_awaited()
        await manager.retry_persistence()
        self.assertEqual(self.storage.load_stored_token(), retained)
        self.oauth.validate_token.assert_not_awaited()
        self.apply.assert_not_awaited()
        self.oauth.refresh_token.assert_awaited_once()
        status = await manager.validate()
        self.assertTrue(status.authenticated)
        self.assertEqual(status.generation, 8)
        self.oauth.validate_token.assert_awaited_once_with(retained.access_token)
        self.apply.assert_awaited_once_with(retained.access_token)

    async def test_rotated_save_result_unknown_after_real_replace(self):
        manager = await self.owned()
        original = PublicTokenStorage.save_stored_token
        def save(storage, token):
            original(storage, token)
            if token.generation == 8:
                raise SecureStorageUncertainError("synthetic")
        self.oauth.validate_token.reset_mock()
        self.apply.reset_mock()
        with patch.object(PublicTokenStorage, "save_stored_token", save):
            status = await manager.refresh()
        self.assertIs(status.persistence_state, PersistenceState.UNCERTAIN)
        retained = manager._pending_token
        self.assertEqual(self.storage.load_stored_token(), retained)
        self.assertEqual(manager._saved_token.generation, 7)
        await manager.retry_persistence()
        self.assertEqual(self.storage.load_stored_token(), retained)
        self.oauth.refresh_token.assert_awaited_once()
        self.oauth.validate_token.assert_not_awaited()
        self.apply.assert_not_awaited()

    async def test_rotated_unsafe_storage_blocks_without_automatic_retry(self):
        manager = await self.owned()
        original = PublicTokenStorage.save_stored_token
        def save(storage, token):
            if token.generation == 8:
                raise SecureStorageUnsafeError("synthetic")
            original(storage, token)
        with patch.object(PublicTokenStorage, "save_stored_token", save) as unused:
            status = await manager.refresh()
        self.check(status, AuthState.BLOCKED, code=AuthErrorCode.STORAGE_UNSAFE,
                   persistence=PersistenceState.FAILED, pending=True)
        retained = manager._pending_token
        self.advance(1000)
        with patch.object(PublicTokenStorage, "save_stored_token") as save:
            await manager.maintain()
            save.assert_not_called()
        self.assertIs(manager._pending_token, retained)
        await manager.retry_persistence()
        self.assertEqual(self.storage.load_stored_token(), retained)
        self.oauth.refresh_token.assert_awaited_once()

    async def test_validation_failure_after_rotation_retries_validation_not_refresh(self):
        manager = await self.owned()
        self.oauth.validate_token.side_effect = OAuthCommunicationError("synthetic")
        status = await manager.refresh()
        self.assertTrue(status.authenticated)
        self.assertEqual(status.generation, 7)
        self.assertEqual(self.storage.load_stored_token().generation, 8)
        self.assertIs(self.storage.load_stored_token().validation_state, ValidationState.PENDING)
        self.assertEqual(manager._next_attempt, self.mono + 30)
        await manager.maintain()
        self.assertEqual(self.oauth.validate_token.await_count, 2)
        self.oauth.validate_token.side_effect = None
        self.advance(30)
        status = await manager.maintain()
        self.assertTrue(status.authenticated)
        self.assertEqual(status.generation, 8)
        self.oauth.refresh_token.assert_awaited_once()

    async def test_rotated_identity_mismatch_does_not_apply_or_refresh(self):
        manager = await self.owned()
        self.oauth.validate_token.return_value = self.result(user_id="different-user")
        status = await manager.refresh()
        self.check(status, AuthState.REAUTHENTICATION_REQUIRED,
                   code=AuthErrorCode.USER_MISMATCH, reauth=True)
        saved = self.storage.load_stored_token()
        self.assertEqual(saved.generation, 8)
        self.assertIs(saved.rejection_reason, RejectionReason.USER_MISMATCH)
        self.apply.assert_awaited_once()
        await manager.refresh()
        await manager.maintain()
        self.oauth.refresh_token.assert_awaited_once()

    async def test_generation_overflow_blocks_before_marker_or_refresh(self):
        manager = await self.owned(replace(self.token, generation=(1 << 63)-1))
        before = self.storage.load_stored_token()
        self.check(await manager.refresh(), AuthState.BLOCKED, code=AuthErrorCode.INTERNAL_ERROR)
        self.assertEqual(self.storage.load_stored_token(), before)
        self.oauth.refresh_token.assert_not_awaited()

    async def test_access_invalid_pinned_token_can_refresh_but_other_rejections_cannot(self):
        for reason in RejectionReason:
            with self.subTest(reason=reason):
                self.oauth.refresh_token.reset_mock()
                manager = await self.owned(replace(self.token, validation_state=ValidationState.REJECTED,
                                                   rejection_reason=reason))
                status = await manager.refresh()
                if reason is RejectionReason.ACCESS_TOKEN_INVALID:
                    self.assertTrue(status.authenticated)
                    self.oauth.refresh_token.assert_awaited_once()
                else:
                    self.assertFalse(status.authenticated)
                    self.oauth.refresh_token.assert_not_awaited()
                await manager.stop()

    async def test_persisted_in_progress_uncertain_disconnect_and_unpinned_are_never_sent(self):
        for token in (replace(self.token, refresh_state=RefreshState.IN_PROGRESS),
                      replace(self.token, refresh_state=RefreshState.UNCERTAIN),
                      replace(self.token, disconnect_state=DisconnectState.LOCAL_PENDING),
                      replace(self.token, client_id="another-client"),
                      replace(self.pending(), validation_state=ValidationState.REJECTED,
                              rejection_reason=RejectionReason.ACCESS_TOKEN_INVALID)):
            manager = await self.owned(token)
            await manager.refresh()
            await manager.maintain()
            self.oauth.refresh_token.assert_not_awaited()
            await manager.stop()

    async def test_cancel_during_new_pair_save_defers_shutdown_and_preserves_pair(self):
        manager = await self.owned()
        original = PublicTokenStorage.save_stored_token
        def save(storage, token):
            if token.generation == 8:
                raise asyncio.CancelledError
            original(storage, token)
        with patch.object(PublicTokenStorage, "save_stored_token", save):
            with self.assertRaises(asyncio.CancelledError):
                await manager.refresh()
        retained = manager._pending_token
        self.assertTrue(manager._rotation_pending)
        self.assertEqual(retained.refresh_token, self.pair().refresh_token)
        status = await manager.stop()
        self.assertIs(status.error_code, AuthErrorCode.SHUTDOWN_INCOMPLETE)
        self.assertIs(status.ownership_state, OwnershipState.OWNED)
        self.assertFalse(status.authenticated)
        self.assertIs(manager._pending_token, retained)
        self.assertFalse(manager._stopped)
        await manager.retry_persistence()
        self.assertEqual(self.storage.load_stored_token(), retained)
        self.oauth.validate_token.reset_mock()
        await manager.maintain()
        await manager.validate()
        await manager.refresh()
        self.oauth.validate_token.assert_not_awaited()
        self.oauth.refresh_token.assert_awaited_once()
        self.assertIs((await manager.stop()).ownership_state, OwnershipState.RELEASED)

    async def test_ownership_loss_after_response_retains_pair_and_fences_manager(self):
        manager = await self.owned()
        async def rotate(value):
            os.rename(self.public/"token.lock", self.public/"old.lock")
            (self.public/"token.lock").touch(mode=0o600)
            return self.pair()
        self.oauth.refresh_token.side_effect = rotate
        status = await manager.refresh()
        self.assertIs(status.state, AuthState.BLOCKED)
        self.assertIs(status.ownership_state, OwnershipState.ERROR)
        self.assertFalse(status.authenticated)
        self.assertTrue(status.persistence_pending)
        self.assertEqual(manager._pending_token.refresh_token, self.pair().refresh_token)
        self.assertTrue(manager._rotation_fenced)
        self.assertIs(self.storage.load_stored_token().refresh_state, RefreshState.IN_PROGRESS)
        self.assertIsNone(manager._lock_fd)
        with self.assertRaises(tm.TokenManagerError):
            await manager.start()
        with self.assertRaises(tm.TokenManagerError):
            await manager.retry_persistence()
        self.oauth.refresh_token.assert_awaited_once()
        self.assertEqual(decode_auth_status(encode_auth_status(status)), status)

    async def test_periodic_refresh_margin_exact_monotonic_boundary_with_wall_rollback(self):
        manager = await self.owned()
        self.advance(99, wall=False)
        await manager.maintain()
        self.oauth.refresh_token.assert_not_awaited()
        self.advance(1, wall=False)
        status = await manager.maintain()
        self.assertTrue(status.authenticated)
        self.assertEqual(status.generation, 8)
        self.oauth.refresh_token.assert_awaited_once()

    async def test_hourly_validation_without_refresh_for_long_lived_token(self):
        self.oauth.validate_token.return_value = self.result(expires_in=7200)
        manager = await self.owned()
        self.advance(3599)
        await manager.maintain()
        self.oauth.validate_token.assert_awaited_once()
        self.advance(1)
        self.assertTrue((await manager.maintain()).authenticated)
        self.assertEqual(self.oauth.validate_token.await_count, 2)
        self.oauth.refresh_token.assert_not_awaited()

    async def test_validation_retry_backoff_and_expired_status_notification(self):
        self.oauth.validate_token.return_value = self.result(expires_in=7200)
        manager = await self.owned()
        self.oauth.validate_token.side_effect = OAuthCommunicationError("synthetic")
        # Explicit validation starts backoff before the hourly deadline.
        await manager.validate()
        for expected in (30,60,120,240,300,300):
            self.assertEqual(manager._next_attempt, self.mono+expected)
            count = self.oauth.validate_token.await_count
            self.advance(expected-1)
            await manager.maintain()
            self.assertEqual(self.oauth.validate_token.await_count, count)
            self.advance(1)
            await manager.maintain()
            self.assertEqual(self.oauth.validate_token.await_count, count+1)
        self.advance(3600)
        self.assertFalse((await manager.maintain()).authenticated)
        self.assertFalse(self.storage.load_auth_status().authenticated)
        self.oauth.refresh_token.assert_not_awaited()

    async def test_save_retry_backoff_caps_and_no_other_oauth_while_pending(self):
        manager = await self.owned()
        original = PublicTokenStorage.save_stored_token
        def save(storage, token):
            if token.generation == 8:
                raise SecureStorageWriteError("synthetic")
            original(storage, token)
        with patch.object(PublicTokenStorage, "save_stored_token", save):
            await manager.refresh()
            retained = manager._pending_token
            for expected in (5,10,20,40,60,60):
                self.assertEqual(manager._next_attempt, self.mono+expected)
                self.advance(expected)
                await manager.maintain()
                self.assertIs(manager._pending_token, retained)
                self.oauth.refresh_token.assert_awaited_once()
                self.oauth.validate_token.assert_awaited_once()
                self.apply.assert_awaited_once()
        self.advance(60)
        await manager.maintain()
        self.assertEqual(self.storage.load_stored_token(), retained)
        self.oauth.validate_token.assert_awaited_once()
        await manager.maintain()
        self.assertEqual(self.oauth.validate_token.await_count, 2)

    async def test_short_lived_new_generation_has_automatic_refresh_cooldown(self):
        manager = await self.owned()
        self.oauth.validate_token.return_value = self.result(expires_in=10)
        self.assertTrue((await manager.refresh()).authenticated)
        await manager.maintain()
        self.oauth.refresh_token.assert_awaited_once()
        self.advance(10)
        await manager.maintain()
        self.oauth.refresh_token.assert_awaited_once()

    async def test_concurrent_refresh_calls_coalesce_same_generation(self):
        manager = await self.owned()
        entered, release = asyncio.Event(), asyncio.Event()
        async def rotate(value):
            entered.set()
            await release.wait()
            return self.pair()
        self.oauth.refresh_token.side_effect = rotate
        first = asyncio.create_task(manager.refresh())
        await entered.wait()
        second = asyncio.create_task(manager.refresh())
        await asyncio.sleep(0)
        release.set()
        a,b = await asyncio.gather(first,second)
        self.assertEqual(a.generation, 8)
        self.assertEqual(b.generation, 8)
        self.oauth.refresh_token.assert_awaited_once()

    async def test_maintenance_task_single_owner_and_stop_wakes_it(self):
        manager = await self.owned()
        with patch.object(tm, "_MAINTENANCE_POLL", 0.01):
            task = asyncio.create_task(manager.run_maintenance())
            try:
                for _ in range(100):
                    if manager._maintenance_running:
                        break
                    await asyncio.sleep(0.001)
                self.assertTrue(manager._maintenance_running)
                with self.assertRaises(tm.TokenManagerError):
                    await manager.run_maintenance()
                self.advance(100)
                for _ in range(100):
                    if manager.get_status().generation == 8:
                        break
                    await asyncio.sleep(0.01)
                self.assertEqual(manager.get_status().generation, 8)
                await manager.stop()
                await asyncio.wait_for(task, 2)
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
        self.assertFalse(manager._maintenance_running)
        self.oauth.refresh_token.assert_awaited_once()

    async def test_expiry_seen_by_status_is_published_during_backoff(self):
        manager = await self.owned()
        # Arrange a transient retry after the active deadline, then read status
        # before maintenance gets to run. It must still publish expiry.
        self.advance(390)
        self.oauth.validate_token.side_effect = OAuthCommunicationError("synthetic")
        await manager.validate()
        self.advance(10)
        self.assertFalse(manager.get_status().authenticated)
        self.assertTrue(self.storage.load_auth_status().authenticated)
        count = self.oauth.validate_token.await_count
        await manager.maintain()
        self.assertFalse(self.storage.load_auth_status().authenticated)
        self.assertEqual(self.oauth.validate_token.await_count, count)

    async def test_verified_rotation_save_failure_retries_same_model_only(self):
        manager = await self.owned()
        original = PublicTokenStorage.save_stored_token
        def save(storage, token):
            if token.generation == 8 and token.validation_state is ValidationState.VERIFIED:
                raise SecureStorageWriteError("synthetic")
            original(storage, token)
        with patch.object(PublicTokenStorage, "save_stored_token", save):
            status = await manager.refresh()
        self.assertTrue(status.authenticated)
        self.assertEqual(status.generation, 7)
        self.assertEqual(self.storage.load_stored_token().generation, 8)
        self.assertIs(self.storage.load_stored_token().validation_state, ValidationState.PENDING)
        candidate = manager._pending_token
        self.assertIs(candidate.validation_state, ValidationState.VERIFIED)
        self.assertFalse(manager._rotation_pending)  # new pair already durable
        self.oauth.validate_token.reset_mock()
        self.apply.reset_mock()
        await manager.retry_persistence()
        self.assertEqual(self.storage.load_stored_token(), candidate)
        self.oauth.validate_token.assert_not_awaited()
        self.apply.assert_not_awaited()
        self.oauth.refresh_token.assert_awaited_once()
        self.assertTrue((await manager.validate()).authenticated)

    async def test_maintenance_cancellation_during_refresh_does_not_replay(self):
        manager = await self.owned()
        self.advance(100)
        entered = asyncio.Event()
        async def rotate(value):
            entered.set()
            await asyncio.Event().wait()
        self.oauth.refresh_token.side_effect = rotate
        task = asyncio.create_task(manager.run_maintenance())
        try:
            await asyncio.wait_for(entered.wait(), 2)
        finally:
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertFalse(manager._maintenance_running)
        self.assertTrue(manager.get_status().reauthentication_required)
        self.assertIs(self.storage.load_stored_token().refresh_state, RefreshState.UNCERTAIN)
        await manager.maintain()
        await manager.refresh()
        self.oauth.refresh_token.assert_awaited_once()

    async def test_cancelled_marker_save_never_sends_until_confirmed(self):
        manager = await self.owned()
        with patch.object(PublicTokenStorage, "save_stored_token", side_effect=asyncio.CancelledError):
            with self.assertRaises(asyncio.CancelledError):
                await manager.refresh()
        self.oauth.refresh_token.assert_not_awaited()
        self.assertTrue(manager.get_status().persistence_pending)
        self.assertIs(manager._pending_token.refresh_state, RefreshState.IN_PROGRESS)
        await manager.retry_persistence()
        self.oauth.refresh_token.assert_not_awaited()
        await manager.refresh()
        self.oauth.refresh_token.assert_awaited_once()

    async def test_refresh_response_received_after_clock_error_still_saves_valid_pair(self):
        manager = await self.owned()
        before = self.now
        async def rotate(value):
            self.now = -1  # no usable current wall clock after the request
            return self.pair()
        self.oauth.refresh_token.side_effect = rotate
        status = await manager.refresh()
        self.assertFalse(status.authenticated)
        self.assertIs(status.state, AuthState.BLOCKED)
        saved = self.storage.load_stored_token()
        self.assertEqual(saved.generation, 8)
        self.assertEqual(saved.refresh_token, self.pair().refresh_token)
        self.assertEqual(saved.issued_at, before)
        self.assertIs(saved.validation_state, ValidationState.PENDING)
        self.oauth.refresh_token.assert_awaited_once()
        self.apply.assert_awaited_once()
        self.now = before
        self.assertTrue((await manager.validate()).authenticated)

    async def test_refresh_uncertain_marker_unsafe_write_blocks_without_replay(self):
        manager = await self.owned()
        self.oauth.refresh_token.side_effect = OAuthCommunicationError("synthetic")
        original = PublicTokenStorage.save_stored_token
        def save(storage, token):
            if token.refresh_state is RefreshState.UNCERTAIN:
                raise SecureStorageUnsafeError("synthetic")
            original(storage, token)
        with patch.object(PublicTokenStorage, "save_stored_token", save):
            status = await manager.refresh()
        self.check(status, AuthState.BLOCKED, code=AuthErrorCode.STORAGE_UNSAFE,
                   persistence=PersistenceState.FAILED, pending=True, reauth=True)
        self.assertIs(self.storage.load_stored_token().refresh_state, RefreshState.IN_PROGRESS)
        self.advance(600)
        await manager.maintain()
        self.assertIs(manager._pending_token.refresh_state, RefreshState.UNCERTAIN)
        await manager.retry_persistence()
        self.assertIs(self.storage.load_stored_token().refresh_state, RefreshState.UNCERTAIN)
        await manager.refresh()
        self.oauth.refresh_token.assert_awaited_once()


class TokenManagerRecoveryTests(unittest.IsolatedAsyncioTestCase):
    """R5-B: explicit recovery and residual cleanup, no real credentials."""

    result = TokenManagerValidationTests.result
    manager = TokenManagerValidationTests.manager
    seed = TokenManagerValidationTests.seed
    check = TokenManagerValidationTests.check
    pair = TokenManagerRefreshTests.pair

    async def asyncSetUp(self):
        await TokenManagerValidationTests.asyncSetUp(self)
        self.oauth.refresh_token = AsyncMock(return_value=self.pair())

    async def asyncTearDown(self):
        for manager in reversed(self.managers):
            if manager._rotation_pending and manager._rotation_fenced:
                await manager.abandon_fenced_pending(confirm=True)
            elif (manager._rotation_pending or manager._delete_pending) and manager._lock_fd is not None:
                await manager.retry_persistence()
            await manager.stop()
            self.assertIsNone(manager._lock_fd)
            self.assertIsNone(manager._directory_fd)

    async def owned(self, token=None):
        if token is not None:
            self.seed(token)
        manager = self.manager()
        await manager.start()
        return manager

    def marker(self, disconnect=DisconnectState.LOCAL_PENDING, **kwargs):
        return replace(self.token, disconnect_state=disconnect, **kwargs)

    def residual(self, digit="a", data=b"synthetic-private-residual"):
        p = self.public / (".avb-private-" + digit * 32 + ".tmp")
        p.write_bytes(data)
        p.chmod(0o600)
        return p

    def no_oauth(self):
        self.oauth.validate_token.assert_not_awaited()
        self.oauth.refresh_token.assert_not_awaited()
        self.oauth.revoke_token.assert_not_called()
        self.apply.assert_not_awaited()

    async def test_restart_local_marker_requires_explicit_recovery_and_clears_identity(self):
        legacy = self.root / "tokens" / "user_token.json"
        legacy.write_bytes(b"synthetic-legacy")
        for refresh in RefreshState:
            with self.subTest(refresh=refresh):
                token = self.marker(refresh_state=refresh)
                manager = await self.owned(token)
                inode = (self.public / "token.lock").stat().st_ino
                self.check(manager.get_status(), AuthState.BLOCKED, code=AuthErrorCode.DISCONNECT_FAILED)
                await manager.maintain()
                self.assertEqual(self.storage.load_stored_token(), token)
                self.check(await manager.recover(), AuthState.UNAUTHENTICATED,
                           persistence=PersistenceState.NOT_APPLICABLE)
                self.assertIsNone(self.storage.load_stored_token())
                status = self.storage.load_auth_status()
                self.assertIsNone(status.user_id)
                self.assertIsNone(status.generation)
                self.assertEqual((self.public / "token.lock").stat().st_ino, inode)
                self.assertEqual(legacy.read_bytes(), b"synthetic-legacy")
                await manager.stop()
                await asyncio.sleep(0)
        self.no_oauth()

    async def test_remote_markers_and_refresh_uncertainty_never_send_or_delete(self):
        cases = [(self.marker(d, refresh_state=r), AuthErrorCode.REVOCATION_UNCERTAIN)
                 for d in (DisconnectState.REVOKE_PENDING, DisconnectState.REVOKE_UNCERTAIN)
                 for r in RefreshState]
        cases += [(replace(self.token, refresh_state=r), AuthErrorCode.REFRESH_UNCERTAIN)
                  for r in (RefreshState.IN_PROGRESS, RefreshState.UNCERTAIN)]
        for token, code in cases:
            with self.subTest(disconnect=token.disconnect_state, refresh=token.refresh_state):
                manager = await self.owned(token)
                with patch.object(PublicTokenStorage, "delete_stored_token", side_effect=AssertionError("unexpected delete")) as deletion:
                    status = await manager.recover()
                    self.assertEqual(status.error_code, code)
                    self.assertFalse(status.authenticated)
                    self.assertEqual(decode_auth_status(encode_auth_status(status)), status)
                    await manager.retry_persistence()
                    await manager.refresh()
                    await manager.maintain()
                    self.assertIs((await manager.validate()).error_code, code)
                    deletion.assert_not_called()
                self.assertEqual(self.storage.load_stored_token(), token)
                await manager.stop()
                await asyncio.sleep(0)
        self.no_oauth()

    async def test_local_delete_failure_blocks_oauth_and_defers_stop_until_retry(self):
        token = self.marker()
        manager = await self.owned(token)
        with patch.object(PublicTokenStorage, "delete_stored_token", side_effect=SecureStorageWriteError("synthetic")) as deletion:
            self.check(await manager.recover(), AuthState.BLOCKED, code=AuthErrorCode.DISCONNECT_FAILED,
                       persistence=PersistenceState.FAILED, pending=True)
            self.assertEqual(self.storage.load_stored_token(), token)
            await manager.validate(); await manager.refresh(); await manager.maintain()
            deletion.assert_called_once()
            status = await manager.stop()
            self.assertIs(status.error_code, AuthErrorCode.SHUTDOWN_INCOMPLETE)
            self.assertTrue(status.persistence_pending)
            self.assertIsNotNone(manager._lock_fd)
        with patch.object(PublicTokenStorage, "save_stored_token", side_effect=AssertionError("unexpected save")) as save:
            self.check(await manager.retry_persistence(), AuthState.UNAUTHENTICATED,
                       persistence=PersistenceState.NOT_APPLICABLE)
            save.assert_not_called()
        self.assertIsNone(self.storage.load_stored_token())
        self.assertIs((await manager.stop()).ownership_state, OwnershipState.RELEASED)
        self.no_oauth()

    async def test_delete_after_effect_uncertainty_retries_absence_without_restoring_token(self):
        manager = await self.owned(self.marker())
        original = PublicTokenStorage.delete_stored_token
        def uncertain(storage):
            original(storage)
            raise SecureStorageUncertainError("synthetic")
        with patch.object(PublicTokenStorage, "delete_stored_token", uncertain):
            self.check(await manager.recover(), AuthState.BLOCKED, code=AuthErrorCode.STORAGE_UNCERTAIN,
                       persistence=PersistenceState.UNCERTAIN, pending=True)
        self.assertIsNone(self.storage.load_stored_token())
        with patch.object(PublicTokenStorage, "save_stored_token", side_effect=AssertionError("unexpected save")) as save:
            self.check(await manager.retry_persistence(), AuthState.UNAUTHENTICATED,
                       persistence=PersistenceState.NOT_APPLICABLE)
            save.assert_not_called()
        self.no_oauth()

    async def test_delete_cancel_after_effect_remains_pending_until_explicit_confirmation(self):
        manager = await self.owned(self.marker())
        original = PublicTokenStorage.delete_stored_token
        def cancelled(storage):
            original(storage)
            raise asyncio.CancelledError
        with patch.object(PublicTokenStorage, "delete_stored_token", cancelled):
            with self.assertRaises(asyncio.CancelledError):
                await manager.recover()
        self.check(manager.get_status(), AuthState.BLOCKED, code=AuthErrorCode.STORAGE_UNCERTAIN,
                   persistence=PersistenceState.UNCERTAIN, pending=True)
        self.assertIsNone(self.storage.load_stored_token())
        self.check(await manager.recover(), AuthState.UNAUTHENTICATED,
                   persistence=PersistenceState.NOT_APPLICABLE)
        self.no_oauth()

    async def test_local_marker_unsafe_target_is_not_removed_or_repaired(self):
        manager = await self.owned(self.marker())
        p = self.public / "user_token.json"
        before = p.read_bytes()
        p.chmod(0o644)
        try:
            self.check(await manager.recover(), AuthState.BLOCKED, code=AuthErrorCode.STORAGE_UNSAFE,
                       persistence=PersistenceState.FAILED, pending=True)
            self.assertEqual(p.read_bytes(), before)
            self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o644)
        finally:
            p.chmod(0o600)
        await manager.retry_persistence()
        self.no_oauth()

    async def test_corrupt_storage_is_preserved_and_explicit_recovery_can_retry_read(self):
        p = self.public / "user_token.json"
        p.write_bytes(b"synthetic-malformed-json")
        p.chmod(0o600)
        manager = await self.owned()
        self.check(await manager.recover(), AuthState.BLOCKED, code=AuthErrorCode.STORAGE_INVALID,
                   persistence=PersistenceState.NOT_APPLICABLE)
        self.assertEqual(p.read_bytes(), b"synthetic-malformed-json")
        self.no_oauth()
        # A user has explicitly resolved the problem while no other writer is
        # running; recovery only rereads, not silently repairs corruption.
        self.seed(self.token)
        self.assertTrue((await manager.recover()).authenticated)
        self.oauth.validate_token.assert_awaited_once()

    async def test_pending_save_recovery_performs_only_same_save(self):
        self.seed()
        manager = self.manager()
        with patch.object(PublicTokenStorage, "save_stored_token", side_effect=SecureStorageWriteError("synthetic")):
            status = await manager.start()
        self.assertTrue(status.persistence_pending)
        pending = manager._pending_token
        self.oauth.validate_token.assert_awaited_once()
        self.apply.assert_not_awaited()
        status = await manager.recover()
        self.assertFalse(status.authenticated)
        self.assertFalse(status.persistence_pending)
        self.assertEqual(self.storage.load_stored_token(), pending)
        self.oauth.validate_token.assert_awaited_once()
        self.oauth.refresh_token.assert_not_awaited()
        self.apply.assert_not_awaited()

    async def test_live_unsent_marker_recover_does_not_send_or_consume(self):
        manager = await self.owned(self.token)
        with patch.object(PublicTokenStorage, "save_stored_token", side_effect=SecureStorageWriteError("synthetic")):
            self.assertTrue((await manager.refresh()).persistence_pending)
        await manager.recover()
        marker = manager._unsent_marker
        self.assertIsNotNone(marker)
        self.assertEqual(self.storage.load_stored_token(), marker)
        await manager.recover()
        self.assertIs(manager._unsent_marker, marker)
        self.oauth.refresh_token.assert_not_awaited()
        self.assertTrue((await manager.refresh()).authenticated)
        self.oauth.refresh_token.assert_awaited_once()

    async def test_fenced_pair_abandonment_requires_exact_confirmation_and_never_writes(self):
        manager = await self.owned(self.token)
        async def rotate(value):
            os.rename(self.public / "token.lock", self.public / "old.lock")
            (self.public / "token.lock").touch(mode=0o600)
            return self.pair()
        self.oauth.refresh_token.side_effect = rotate
        self.assertTrue((await manager.refresh()).persistence_pending)
        saved = (self.public / "user_token.json").read_bytes()
        notice = (self.public / "auth_status.json").read_bytes()
        candidate = manager._pending_token
        for confirmation in (False, 1, "yes"):
            with self.assertRaises(tm.TokenManagerError):
                await manager.abandon_fenced_pending(confirm=confirmation)
            self.assertIs(manager._pending_token, candidate)
        self.assertIs((await manager.stop()).error_code, AuthErrorCode.SHUTDOWN_INCOMPLETE)
        status = await manager.abandon_fenced_pending(confirm=True)
        self.check(status, AuthState.REAUTHENTICATION_REQUIRED, code=AuthErrorCode.REFRESH_UNCERTAIN,
                   persistence=PersistenceState.NOT_APPLICABLE, reauth=True,
                   ownership=OwnershipState.ERROR, operation=OperationState.STOPPED)
        self.assertIsNone(manager._pending_token)
        self.assertEqual((self.public / "user_token.json").read_bytes(), saved)
        self.assertEqual((self.public / "auth_status.json").read_bytes(), notice)
        for action in (manager.start, manager.recover, manager.retry_persistence):
            with self.assertRaises(tm.TokenManagerError):
                await action()
        self.oauth.refresh_token.assert_awaited_once()
        self.assertEqual(await manager.stop(), status)

    async def test_owned_manager_cannot_abandon_and_ownership_loss_is_terminal(self):
        manager = await self.owned()
        with self.assertRaises(tm.TokenManagerError):
            await manager.abandon_fenced_pending(confirm=True)
        lock = self.public / "token.lock"
        lock.rename(self.public / "old.lock")
        lock.touch(mode=0o600)
        before = (self.public / "auth_status.json").read_bytes()
        status = await manager.recover()
        self.assertIs(status.ownership_state, OwnershipState.ERROR)
        with self.assertRaises(tm.TokenManagerError):
            await manager.start()
        self.assertEqual((self.public / "auth_status.json").read_bytes(), before)
        self.no_oauth()

    async def test_residual_scan_then_confirmed_cleanup_never_reads_contents(self):
        manager = await self.owned()
        a, b = self.residual("a"), self.residual("b")
        other = self.public / "unrelated.tmp"
        other.write_bytes(b"synthetic-other")
        lock = self.public / "token.lock"
        inode = lock.stat().st_ino
        with patch.object(tm.os, "open", side_effect=AssertionError("unexpected open")), \
             patch.object(tm.os, "read", side_effect=AssertionError("unexpected read")):
            scan = await manager.cleanup_residual_files()
            self.assertEqual(scan, tm.ResidualCleanupResult(inspected=2, eligible=2))
            self.assertTrue(a.exists() and b.exists())
            result = await manager.cleanup_residual_files(confirm=True)
            self.assertEqual(result, tm.ResidualCleanupResult(inspected=2, eligible=2, removed=2))
        self.assertFalse(a.exists() or b.exists())
        self.assertEqual(other.read_bytes(), b"synthetic-other")
        self.assertEqual(lock.stat().st_ino, inode)
        self.assertIsNone(self.storage.load_stored_token())
        self.no_oauth()

    async def test_residual_batch_aborts_on_any_unsafe_or_malformed_candidate(self):
        manager = await self.owned()
        safe = self.residual("a")
        wrong_mode = self.residual("b"); wrong_mode.chmod(0o644)
        target = self.public / "unrelated"; target.write_bytes(b"synthetic-target"); target.chmod(0o600)
        link = self.public / (".avb-private-" + "c"*32 + ".tmp"); link.symlink_to(target)
        hard = self.public / (".avb-private-" + "d"*32 + ".tmp"); os.link(target, hard)
        fifo = self.public / (".avb-private-" + "e"*32 + ".tmp"); os.mkfifo(fifo, 0o600)
        directory = self.public / (".avb-private-" + "f"*32 + ".tmp"); directory.mkdir(mode=0o700)
        malformed = self.public / ".avb-private-invalid.tmp"; malformed.write_bytes(b"synthetic")
        result = await manager.cleanup_residual_files(confirm=True)
        self.assertEqual(result, tm.ResidualCleanupResult(inspected=7, eligible=1, review_required=6,
                                                        error_code=AuthErrorCode.STORAGE_UNSAFE))
        self.assertTrue(all(p.exists() for p in (safe, wrong_mode, link, hard, fifo, directory, malformed)))
        self.assertEqual(target.read_bytes(), b"synthetic-target")
        self.assertEqual(stat.S_IMODE(wrong_mode.stat().st_mode), 0o644)
        self.no_oauth()

    async def test_residual_uncertain_deletion_stops_batch_and_retry_confirms_absence(self):
        manager = await self.owned()
        a, b = self.residual("a"), self.residual("b")
        original = tm.delete_private_file_at
        def uncertain(fd, name):
            original(fd, name)
            raise SecureStorageUncertainError("synthetic")
        with patch.object(tm, "delete_private_file_at", uncertain):
            result = await manager.cleanup_residual_files(confirm=True)
        self.assertEqual(result, tm.ResidualCleanupResult(inspected=2, eligible=2, removed=0,
                                                        error_code=AuthErrorCode.STORAGE_UNCERTAIN))
        self.assertFalse(a.exists())
        self.assertTrue(b.exists())
        result = await manager.cleanup_residual_files(confirm=True)
        self.assertEqual(result, tm.ResidualCleanupResult(inspected=1, eligible=1, removed=1))
        self.assertFalse(b.exists())
        with patch.object(tm.os, "fsync", side_effect=OSError(errno.EIO, "synthetic")):
            result = await manager.cleanup_residual_files(confirm=True)
            self.assertIs(result.error_code, AuthErrorCode.STORAGE_UNCERTAIN)
        self.assertEqual(await manager.cleanup_residual_files(confirm=True), tm.ResidualCleanupResult())
        self.no_oauth()

    async def test_residual_read_failure_is_sanitized_and_never_deletes(self):
        manager = await self.owned()
        p = self.residual()
        with patch.object(tm.os, "listdir", side_effect=OSError(errno.EIO, "synthetic-private-error")):
            result = await manager.cleanup_residual_files(confirm=True)
        self.assertEqual(result, tm.ResidualCleanupResult(error_code=AuthErrorCode.STORAGE_READ_FAILED))
        self.assertNotIn("synthetic-private-error", repr(result))
        self.assertTrue(p.exists())
        self.no_oauth()

    async def test_residual_cleanup_cannot_run_while_pending_or_without_ownership(self):
        manager = self.manager()
        p = self.residual()
        with self.assertRaises(tm.TokenManagerError):
            await manager.cleanup_residual_files(confirm=True)
        self.seed()
        with patch.object(PublicTokenStorage, "save_stored_token", side_effect=SecureStorageWriteError("synthetic")):
            await manager.start()
        with self.assertRaises(tm.TokenManagerError):
            await manager.cleanup_residual_files(confirm=True)
        self.assertTrue(p.exists())
        await manager.retry_persistence()
        with self.assertRaises(tm.TokenManagerError):
            await manager.cleanup_residual_files(confirm=1)
        self.assertTrue(p.exists())
        self.assertEqual((await manager.cleanup_residual_files(confirm=True)).removed, 1)

    async def test_residual_cleanup_checks_ownership_between_deletions(self):
        manager = await self.owned()
        a, b = self.residual("a"), self.residual("b")
        original = tm.delete_private_file_at
        def lost(fd, name):
            result = original(fd, name)
            (self.public / "token.lock").rename(self.public / "old.lock")
            (self.public / "token.lock").touch(mode=0o600)
            return result
        notice = (self.public / "auth_status.json").read_bytes()
        with patch.object(tm, "delete_private_file_at", lost):
            result = await manager.cleanup_residual_files(confirm=True)
        self.assertEqual(result, tm.ResidualCleanupResult(inspected=2, eligible=2, removed=1,
                                                        error_code=AuthErrorCode.STORAGE_UNSAFE))
        self.assertFalse(a.exists())
        self.assertTrue(b.exists())
        self.assertIs(manager.get_status().ownership_state, OwnershipState.ERROR)
        self.assertEqual((self.public / "auth_status.json").read_bytes(), notice)
        self.no_oauth()

    async def test_local_delete_real_fsync_fault_and_independent_notice_failure(self):
        manager = await self.owned(self.marker())
        original = PublicTokenStorage.delete_stored_token
        def fsync_fault(storage):
            with patch.object(tm.os, "fsync", side_effect=OSError(errno.EIO, "synthetic")):
                return original(storage)
        with patch.object(PublicTokenStorage, "delete_stored_token", fsync_fault):
            self.check(await manager.recover(), AuthState.BLOCKED, code=AuthErrorCode.STORAGE_UNCERTAIN,
                       persistence=PersistenceState.UNCERTAIN, pending=True)
        self.assertIsNone(self.storage.load_stored_token())
        with patch.object(PublicTokenStorage, "save_auth_status", side_effect=SecureStorageWriteError("synthetic")):
            status = await manager.retry_persistence()
            self.check(status, AuthState.UNAUTHENTICATED, code=AuthErrorCode.STATUS_WRITE_FAILED,
                       persistence=PersistenceState.NOT_APPLICABLE)
            self.assertTrue(manager.status_write_failed)
        self.assertIsNone(self.storage.load_stored_token())
        self.no_oauth()

    async def test_residual_preview_detects_ownership_loss_during_scan(self):
        manager = await self.owned()
        p = self.residual()
        original = tm._validate_private_target_at
        def lost(fd, name):
            result = original(fd, name)
            (self.public / "token.lock").rename(self.public / "old.lock")
            (self.public / "token.lock").touch(mode=0o600)
            return result
        notice = (self.public / "auth_status.json").read_bytes()
        with patch.object(tm, "_validate_private_target_at", lost):
            result = await manager.cleanup_residual_files()
        self.assertIs(result.error_code, AuthErrorCode.STORAGE_UNSAFE)
        self.assertIs(manager.get_status().ownership_state, OwnershipState.ERROR)
        self.assertTrue(p.exists())
        self.assertEqual((self.public / "auth_status.json").read_bytes(), notice)
        self.no_oauth()


class TokenManagerAuthorizationTests(unittest.IsolatedAsyncioTestCase):
    """R5-C: Device Code authorization, with only synthetic credentials."""

    result = TokenManagerValidationTests.result
    manager = TokenManagerValidationTests.manager
    seed = TokenManagerValidationTests.seed
    check = TokenManagerValidationTests.check
    pair = TokenManagerRefreshTests.pair
    owned = TokenManagerRecoveryTests.owned

    async def asyncSetUp(self):
        await TokenManagerValidationTests.asyncSetUp(self)
        self.oauth.request_device_code = AsyncMock(return_value=self.device())
        self.oauth.wait_for_authorization = AsyncMock(return_value=self.pair())
        self.prompts = []

    async def asyncTearDown(self):
        await TokenManagerRecoveryTests.asyncTearDown(self)
        self.oauth.refresh_token.assert_not_awaited()
        self.oauth.revoke_token.assert_not_called()

    def device(self, **kwargs):
        values = dict(device_code="synthetic-private-device", user_code="SYNTHETIC-CODE",
                      verification_uri="https://www.twitch.tv/activate",
                      expires_at=self.mono + 120, interval=5)
        values.update(kwargs)
        return tm.DeviceAuthorization(**values)

    def no_device_request(self):
        self.oauth.request_device_code.assert_not_awaited()
        self.oauth.wait_for_authorization.assert_not_awaited()
        self.assertEqual(self.prompts, [])

    def assert_safe_status(self, status):
        data = encode_auth_status(status)
        self.assertEqual(decode_auth_status(data), status)
        for value in (self.device().device_code, self.device().user_code,
                      self.pair().access_token, self.pair().refresh_token):
            self.assertNotIn(value.encode(), data)
            self.assertNotIn(value, repr(status))

    async def test_initial_authorization_persists_pending_then_verified_before_apply(self):
        manager = await self.owned()
        legacy = self.root / "tokens" / "user_token.json"
        legacy.write_bytes(b"synthetic legacy")
        events = []
        original = PublicTokenStorage.save_stored_token
        def save(storage, token):
            events.append(token.validation_state)
            original(storage, token)
        def prompt(value):
            self.assertIs(type(value), tm.AuthorizationPrompt)
            self.assertEqual(value.verification_uri, "https://www.twitch.tv/activate")
            self.assertEqual(value.user_code, self.device().user_code)
            self.assertEqual(value.expires_in, 120)
            self.assertFalse(hasattr(value, "device_code"))
            self.assertNotIn(value.user_code, repr(value))
            self.assertNotIn(self.device().device_code, repr(value))
            status = self.storage.load_auth_status()
            self.assertIs(status.operation_state, OperationState.AUTHORIZING)
            self.assertFalse(status.authenticated)
            self.assert_safe_status(status)
            events.append("prompt")
        async def wait(device):
            self.assertEqual(device, self.device())
            self.assertIsNone(self.storage.load_stored_token())
            events.append("poll")
            return self.pair()
        async def validate(value):
            saved = self.storage.load_stored_token()
            self.assertIs(saved.validation_state, ValidationState.PENDING)
            self.assertEqual(saved.generation, 1)
            self.assertIsNone(saved.expected_user_id)
            self.assertIsNone(saved.validated_at)
            self.assertEqual(value, self.pair().access_token)
            self.assertFalse(manager.get_status().authenticated)
            events.append("validate")
            return self.result()
        async def apply(value):
            self.assertEqual(value, self.pair().access_token)
            self.assertIs(self.storage.load_stored_token().validation_state, ValidationState.VERIFIED)
            self.assertFalse(manager.get_status().authenticated)
            events.append("apply")
        self.oauth.wait_for_authorization.side_effect = wait
        self.oauth.validate_token.side_effect = validate
        self.apply.side_effect = apply
        with patch.object(PublicTokenStorage, "save_stored_token", save):
            status = await manager.authorize(prompt)
        self.assertEqual(events, ["prompt", "poll", ValidationState.PENDING,
                         "validate", ValidationState.VERIFIED, "apply"])
        self.check(status, AuthState.AUTHENTICATED, authenticated=True)
        self.assertEqual(status.generation, 1)
        self.assertEqual(self.storage.load_stored_token().expected_user_id, self.token.expected_user_id)
        self.assert_safe_status(status)
        self.assertEqual(legacy.read_bytes(), b"synthetic legacy")

    async def test_reauthorization_pins_user_resets_series_and_stops_old_access_first(self):
        manager = await self.owned(self.token)
        old = self.storage.load_stored_token()
        async def request():
            self.assertFalse(manager.get_status().authenticated)
            self.assertIsNone(manager._applied_token)
            self.assertEqual(self.storage.load_stored_token(), old)
            return self.device()
        async def validate(value):
            self.assertEqual(value, self.pair().access_token)
            saved = self.storage.load_stored_token()
            self.assertEqual(saved.expected_user_id, old.expected_user_id)
            self.assertEqual(saved.generation, 1)
            self.assertIsNone(saved.user_id)
            return self.result()
        self.oauth.request_device_code.side_effect = request
        self.oauth.validate_token.side_effect = validate
        self.apply.reset_mock()
        status = await manager.authorize(self.prompts.append)
        self.check(status, AuthState.AUTHENTICATED, authenticated=True)
        self.assertEqual(status.generation, 1)
        self.apply.assert_awaited_once_with(self.pair().access_token)
        self.assertEqual(len(self.prompts), 1)

    async def test_explicit_reauthorization_from_uncertain_refresh_never_replays_old_pair(self):
        for state in (RefreshState.IN_PROGRESS, RefreshState.UNCERTAIN):
            with self.subTest(state=state):
                manager = await self.owned(replace(self.token, refresh_state=state))
                self.assertTrue(manager.get_status().reauthentication_required)
                self.oauth.validate_token.reset_mock()
                status = await manager.authorize(self.prompts.append)
                self.check(status, AuthState.AUTHENTICATED, authenticated=True)
                self.assertEqual(status.generation, 1)
                self.oauth.validate_token.assert_awaited_once_with(self.pair().access_token)
                await manager.stop()
            await asyncio.sleep(0)

    async def test_reauthorization_wrong_user_is_rejected_with_previous_pin(self):
        manager = await self.owned(self.token)
        self.oauth.validate_token.return_value = self.result(user_id="synthetic-other-user")
        self.apply.reset_mock()
        status = await manager.authorize(self.prompts.append)
        self.check(status, AuthState.REAUTHENTICATION_REQUIRED, code=AuthErrorCode.USER_MISMATCH, reauth=True)
        rejected = self.storage.load_stored_token()
        self.assertIs(rejected.rejection_reason, RejectionReason.USER_MISMATCH)
        self.assertEqual(rejected.expected_user_id, self.token.expected_user_id)
        self.apply.assert_not_awaited()
        self.assertIsNone(manager._applied_token)

    async def test_client_and_disconnect_markers_block_authorization_without_replacement(self):
        for token in (replace(self.token, client_id="synthetic-other-client"),
                      *(replace(self.token, disconnect_state=x) for x in DisconnectState if x is not DisconnectState.NONE)):
            with self.subTest(disconnect=token.disconnect_state):
                manager = await self.owned(token)
                before = (self.public / "user_token.json").read_bytes()
                status = await manager.authorize(self.prompts.append)
                self.assertFalse(status.authenticated)
                self.assertEqual((self.public / "user_token.json").read_bytes(), before)
                self.no_device_request()
                await manager.stop()
            await asyncio.sleep(0)

    async def test_corrupt_and_unsafe_stored_files_block_authorization(self):
        path = self.public / "user_token.json"
        for data, mode in ((b"synthetic invalid json", 0o600), (encode_stored_token(self.token), 0o644)):
            with self.subTest(mode=mode):
                path.write_bytes(data); path.chmod(mode)
                manager = await self.owned()
                self.assertIs(manager.get_status().state, AuthState.BLOCKED)
                status = await manager.authorize(self.prompts.append)
                self.assertFalse(status.authenticated)
                self.assertEqual(path.read_bytes(), data)
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), mode)
                self.no_device_request()
                await manager.stop()
            await asyncio.sleep(0)

    async def test_authorize_requires_owned_running_manager(self):
        first, second = self.manager(), self.manager()
        with self.assertRaises(tm.TokenManagerError):
            await first.authorize(self.prompts.append)
        await first.start(); await second.start()
        with self.assertRaises(tm.TokenManagerError):
            await second.authorize(self.prompts.append)
        await first.stop()
        with self.assertRaises(tm.TokenManagerError):
            await first.authorize(self.prompts.append)
        self.no_device_request()

    async def test_device_request_failures_and_poll_failures_have_safe_fixed_codes(self):
        manager = await self.owned(self.token)
        before = (self.public / "user_token.json").read_bytes()
        errors = ((tm.OAuthAuthorizationDenied, AuthErrorCode.AUTHORIZATION_DENIED),
                  (tm.OAuthDeviceCodeExpired, AuthErrorCode.AUTHORIZATION_EXPIRED),
                  (OAuthCommunicationError, AuthErrorCode.NETWORK_ERROR),
                  (OAuthResponseError, AuthErrorCode.OAUTH_RESPONSE_ERROR))
        self.apply.reset_mock(); self.oauth.validate_token.reset_mock()
        for phase in ("request", "poll"):
            for error, code in errors:
                with self.subTest(phase=phase, code=code):
                    self.oauth.request_device_code.side_effect = error("synthetic-private-error") if phase=="request" else None
                    self.oauth.wait_for_authorization.side_effect = error("synthetic-private-error") if phase=="poll" else None
                    status = await manager.authorize(self.prompts.append)
                    self.check(status, AuthState.REAUTHENTICATION_REQUIRED, code=code, reauth=True)
                    self.assert_safe_status(status)
                    self.assertNotIn(b"synthetic-private-error", (self.public / "auth_status.json").read_bytes())
                    self.assertEqual((self.public / "user_token.json").read_bytes(), before)
                    await manager.maintain()
                await asyncio.sleep(0)
        self.apply.assert_not_awaited(); self.oauth.validate_token.assert_not_awaited()

    async def test_invalid_device_adapter_responses_never_notify_or_poll(self):
        manager = await self.owned()
        for device in (object(), self.device(interval=0), self.device(interval=True),
                       self.device(expires_at=float("nan")), self.device(expires_at=True),
                       self.device(device_code=""), self.device(user_code="bad code"),
                       self.device(user_code=self.device().device_code),
                       self.device(verification_uri="https://invalid.example/activate"),
                       self.device(expires_at=self.mono)):
            with self.subTest(kind=type(device).__name__):
                self.oauth.request_device_code.return_value = device
                status = await manager.authorize(self.prompts.append)
                self.assertFalse(status.authenticated)
                self.assertIn(status.error_code, (AuthErrorCode.OAUTH_RESPONSE_ERROR, AuthErrorCode.AUTHORIZATION_EXPIRED))
                self.assert_safe_status(status)
                self.assertIsNone(self.storage.load_stored_token())
            await asyncio.sleep(0)
        self.oauth.wait_for_authorization.assert_not_awaited()
        self.assertEqual(self.prompts, [])

    async def test_prompt_url_query_is_removed_and_only_user_code_is_disclosed(self):
        manager = await self.owned()
        self.oauth.request_device_code.return_value = self.device(
            verification_uri="https://www.twitch.tv/activate?extra=synthetic-private-device")
        status = await manager.authorize(self.prompts.append)
        self.assertTrue(status.authenticated)
        self.assertEqual(len(self.prompts), 1)
        self.assertEqual(self.prompts[0].verification_uri, "https://www.twitch.tv/activate")
        self.assertEqual(self.prompts[0].user_code, self.device().user_code)
        self.assert_safe_status(status)

    async def test_callback_failure_async_callback_and_expiry_during_callback(self):
        manager = await self.owned()
        async def wrong_async(prompt):
            self.fail("async callback executed")
        with self.assertRaises(tm.TokenManagerError):
            await manager.authorize(wrong_async)
        def raises(prompt):
            raise RuntimeError("synthetic-private-error")
        def expired(prompt):
            self.mono += 121
        for callback, code in ((raises, AuthErrorCode.INTERNAL_ERROR),
                               (lambda p: wrong_async(p), AuthErrorCode.INTERNAL_ERROR),
                               (expired, AuthErrorCode.AUTHORIZATION_EXPIRED)):
            with self.subTest(code=code):
                self.oauth.request_device_code.return_value = self.device()
                status = await manager.authorize(callback)
                self.assertIs(status.error_code, code)
                self.assertFalse(status.authenticated)
                self.assert_safe_status(status)
        self.oauth.wait_for_authorization.assert_not_awaited()
        self.assertIsNone(self.storage.load_stored_token())

    async def test_malformed_new_pair_preserves_existing_record(self):
        manager = await self.owned(self.token)
        before = (self.public / "user_token.json").read_bytes()
        self.apply.reset_mock(); self.oauth.validate_token.reset_mock()
        for pair in (object(), self.pair(expires_in=0), self.pair(expires_in=True),
                     self.pair(expires_in=1<<63), self.pair(refresh_token=""),
                     self.pair(access_token="bad token")):
            with self.subTest(kind=type(pair).__name__):
                self.oauth.wait_for_authorization.return_value = pair
                status = await manager.authorize(self.prompts.append)
                self.check(status, AuthState.REAUTHENTICATION_REQUIRED,
                           code=AuthErrorCode.OAUTH_RESPONSE_ERROR, reauth=True)
                self.assertEqual((self.public / "user_token.json").read_bytes(), before)
                self.assertIsNone(manager._pending_token)
            await asyncio.sleep(0)
        self.apply.assert_not_awaited(); self.oauth.validate_token.assert_not_awaited()

    async def test_pending_new_pair_blocks_repeat_authorization_and_retries_only_save(self):
        manager = await self.owned()
        with patch.object(PublicTokenStorage, "save_stored_token", side_effect=SecureStorageWriteError("synthetic")):
            status = await manager.authorize(self.prompts.append)
            self.check(status, AuthState.DEGRADED, code=AuthErrorCode.STORAGE_WRITE_FAILED,
                       persistence=PersistenceState.PENDING, pending=True)
            candidate = manager._pending_token
            self.assertTrue(manager._rotation_pending)
            self.assertTrue(manager._authorization_pending)
            self.assertEqual(candidate.generation, 1)
            self.assertIs(candidate.validation_state, ValidationState.PENDING)
            await manager.authorize(self.prompts.append)
            await manager.validate()
        self.oauth.request_device_code.assert_awaited_once()
        self.oauth.wait_for_authorization.assert_awaited_once()
        self.oauth.validate_token.assert_not_awaited(); self.apply.assert_not_awaited()
        status = await manager.retry_persistence()
        self.assertFalse(status.authenticated)
        self.assertEqual(self.storage.load_stored_token(), candidate)
        self.assertFalse(manager._authorization_pending)
        self.oauth.validate_token.assert_not_awaited()
        self.assertTrue((await manager.validate()).authenticated)

    async def test_reauthorization_save_failure_defers_stop_and_never_restores_old_pair(self):
        manager = await self.owned(self.token)
        old = self.storage.load_stored_token()
        self.apply.reset_mock(); self.oauth.validate_token.reset_mock()
        with patch.object(PublicTokenStorage, "save_stored_token", side_effect=SecureStorageWriteError("synthetic")):
            status = await manager.authorize(self.prompts.append)
        self.assertFalse(status.authenticated)
        candidate = manager._pending_token
        self.assertEqual(self.storage.load_stored_token(), old)
        self.assertIsNone(manager._applied_token)
        status = await manager.stop()
        self.assertIs(status.error_code, AuthErrorCode.SHUTDOWN_INCOMPLETE)
        self.assertIsNotNone(manager._lock_fd)
        await manager.authorize(self.prompts.append)
        self.oauth.request_device_code.assert_awaited_once()
        await manager.retry_persistence()
        self.assertEqual(self.storage.load_stored_token(), candidate)
        self.assertIs((await manager.stop()).ownership_state, OwnershipState.RELEASED)
        self.apply.assert_not_awaited(); self.oauth.validate_token.assert_not_awaited()

    async def test_pending_save_uncertain_after_replacement_can_retry_same_pair(self):
        manager = await self.owned()
        original = PublicTokenStorage.save_stored_token
        def fail_after(storage, token):
            original(storage, token)
            raise SecureStorageUncertainError("synthetic after-effect")
        with patch.object(PublicTokenStorage, "save_stored_token", fail_after):
            status = await manager.authorize(self.prompts.append)
        self.check(status, AuthState.DEGRADED, code=AuthErrorCode.STORAGE_UNCERTAIN,
                   persistence=PersistenceState.UNCERTAIN, pending=True)
        self.assertEqual(self.storage.load_stored_token(), manager._pending_token)
        candidate = manager._pending_token
        await manager.retry_persistence()
        self.assertEqual(self.storage.load_stored_token(), candidate)
        self.oauth.wait_for_authorization.assert_awaited_once()
        self.oauth.validate_token.assert_not_awaited(); self.apply.assert_not_awaited()

    async def test_verified_save_failure_does_not_apply_and_pending_disk_survives_restart(self):
        manager = await self.owned()
        original = PublicTokenStorage.save_stored_token
        def fail_verified(storage, token):
            if token.validation_state is ValidationState.VERIFIED:
                raise SecureStorageWriteError("synthetic")
            original(storage, token)
        with patch.object(PublicTokenStorage, "save_stored_token", fail_verified):
            status = await manager.authorize(self.prompts.append)
        self.assertFalse(status.authenticated)
        self.assertIs(self.storage.load_stored_token().validation_state, ValidationState.PENDING)
        self.assertIs(manager._pending_token.validation_state, ValidationState.VERIFIED)
        self.apply.assert_not_awaited()
        await manager.stop()
        self.assertIs(self.storage.load_stored_token().validation_state, ValidationState.PENDING)
        other = self.manager()
        self.assertTrue((await other.start()).authenticated)
        self.oauth.wait_for_authorization.assert_awaited_once()

    async def test_authorization_wait_cancellation_keeps_original_and_blocks_automatic_refresh(self):
        manager = await self.owned(self.token)
        old = self.storage.load_stored_token()
        self.oauth.validate_token.reset_mock(); self.apply.reset_mock()
        entered = asyncio.Event()
        async def wait(auth):
            entered.set()
            await asyncio.Event().wait()
        self.oauth.wait_for_authorization.side_effect = wait
        task = asyncio.create_task(manager.authorize(self.prompts.append))
        await asyncio.wait_for(entered.wait(), 5)
        task.cancel("synthetic-private-cancel")
        with self.assertRaises(asyncio.CancelledError) as exc:
            await task
        self.assertNotIn("synthetic-private-cancel", str(exc.exception))
        self.check(manager.get_status(), AuthState.REAUTHENTICATION_REQUIRED,
                   code=AuthErrorCode.AUTHORIZATION_CANCELLED, reauth=True)
        self.assertEqual(self.storage.load_stored_token(), old)
        await manager.maintain()
        self.oauth.validate_token.assert_not_awaited(); self.apply.assert_not_awaited()
        self.assertIs((await manager.stop()).ownership_state, OwnershipState.RELEASED)

    async def test_device_request_cancellation_never_polls(self):
        manager = await self.owned()
        entered = asyncio.Event()
        async def request():
            entered.set()
            await asyncio.Event().wait()
        self.oauth.request_device_code.side_effect = request
        task = asyncio.create_task(manager.authorize(self.prompts.append))
        await asyncio.wait_for(entered.wait(), 5)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertIs(manager.get_status().error_code, AuthErrorCode.AUTHORIZATION_CANCELLED)
        self.assertFalse(manager.get_status().authenticated)
        self.oauth.wait_for_authorization.assert_not_awaited()
        self.assertIsNone(self.storage.load_stored_token())

    async def test_cancel_during_new_pair_persist_retains_candidate(self):
        manager = await self.owned()
        with patch.object(PublicTokenStorage, "save_stored_token", side_effect=asyncio.CancelledError):
            with self.assertRaises(asyncio.CancelledError):
                await manager.authorize(self.prompts.append)
        self.assertTrue(manager._rotation_pending)
        self.assertTrue(manager._authorization_pending)
        self.assertIs(manager._pending_token.validation_state, ValidationState.PENDING)
        self.assertIs(manager.get_status().persistence_state, PersistenceState.UNCERTAIN)
        self.assertFalse(manager.get_status().authenticated)
        self.assertIs((await manager.stop()).error_code, AuthErrorCode.SHUTDOWN_INCOMPLETE)
        await manager.retry_persistence()
        self.assertIs(self.storage.load_stored_token().validation_state, ValidationState.PENDING)
        self.oauth.validate_token.assert_not_awaited(); self.apply.assert_not_awaited()

    async def test_cancel_during_validation_or_apply_keeps_durable_pair(self):
        for phase in ("validate", "apply"):
            with self.subTest(phase=phase):
                manager = await self.owned()
                self.oauth.validate_token.side_effect = asyncio.CancelledError if phase=="validate" else None
                self.apply.side_effect = asyncio.CancelledError if phase=="apply" else None
                with self.assertRaises(asyncio.CancelledError):
                    await manager.authorize(self.prompts.append)
                self.assertFalse(manager.get_status().authenticated)
                self.assertIs(self.storage.load_stored_token().validation_state,
                              ValidationState.PENDING if phase=="validate" else ValidationState.VERIFIED)
                self.assertFalse(manager._rotation_pending)
                await manager.stop()
                self.storage.delete_stored_token()
            await asyncio.sleep(0)

    async def test_ownership_loss_after_new_pair_retains_fenced_pair_until_consent(self):
        manager = await self.owned()
        async def wait(auth):
            (self.public / "token.lock").rename(self.public / "old.lock")
            (self.public / "token.lock").touch(mode=0o600)
            return self.pair()
        self.oauth.wait_for_authorization.side_effect = wait
        status = await manager.authorize(self.prompts.append)
        self.assertIs(status.ownership_state, OwnershipState.ERROR)
        self.assertFalse(status.authenticated)
        self.assertTrue(manager._authorization_pending)
        self.assertTrue(manager._rotation_fenced)
        self.assertEqual(manager._pending_token.refresh_token, self.pair().refresh_token)
        self.assertIsNone(self.storage.load_stored_token())
        self.assertIs((await manager.stop()).error_code, AuthErrorCode.SHUTDOWN_INCOMPLETE)
        with self.assertRaises(tm.TokenManagerError):
            await manager.start()
        status = await manager.abandon_fenced_pending(confirm=True)
        self.assertIs(status.error_code, AuthErrorCode.SHUTDOWN_INCOMPLETE)
        self.assertTrue(status.reauthentication_required)
        self.assertIsNone(manager._pending_token)
        self.oauth.validate_token.assert_not_awaited(); self.apply.assert_not_awaited()

    async def test_clock_failure_after_response_preserves_schema_valid_new_pair(self):
        manager = await self.owned()
        issued = self.now
        async def wait(auth):
            self.now = -1
            return self.pair()
        self.oauth.wait_for_authorization.side_effect = wait
        status = await manager.authorize(self.prompts.append)
        self.assertFalse(status.authenticated)
        saved = self.storage.load_stored_token()
        self.assertEqual(saved.issued_at, issued)
        self.assertIs(saved.validation_state, ValidationState.PENDING)
        self.assertEqual(saved.refresh_token, self.pair().refresh_token)
        self.apply.assert_not_awaited()
        self.now = issued + 2

    async def test_same_generation_queued_operations_do_not_cross_authorization_series(self):
        manager = await self.owned(replace(self.token, generation=1))
        self.oauth.validate_token.reset_mock(); self.apply.reset_mock()
        entered, release = asyncio.Event(), asyncio.Event()
        async def wait(auth):
            entered.set(); await release.wait(); return self.pair()
        self.oauth.wait_for_authorization.side_effect = wait
        first = asyncio.create_task(manager.authorize(self.prompts.append))
        await asyncio.wait_for(entered.wait(), 5)
        queued = [asyncio.create_task(call()) for call in (
            manager.refresh, manager.validate, manager.recover,
            lambda: manager.authorize(self.prompts.append),
        )]
        await asyncio.sleep(0)
        release.set()
        results = await asyncio.wait_for(asyncio.gather(first, *queued), 5)
        self.assertTrue(all(s.authenticated and s.generation==1 for s in results))
        self.oauth.request_device_code.assert_awaited_once()
        self.oauth.wait_for_authorization.assert_awaited_once()
        self.oauth.validate_token.assert_awaited_once_with(self.pair().access_token)
        self.apply.assert_awaited_once_with(self.pair().access_token)

    async def test_state_notice_failure_is_independent_of_authorization_success(self):
        manager = await self.owned()
        with patch.object(PublicTokenStorage, "save_auth_status", side_effect=SecureStorageWriteError("synthetic-private-error")):
            status = await manager.authorize(self.prompts.append)
        self.assertTrue(status.authenticated)
        self.assertIs(status.error_code, AuthErrorCode.STATUS_WRITE_FAILED)
        self.assertTrue(manager.status_write_failed)
        self.assertIs(self.storage.load_stored_token().validation_state, ValidationState.VERIFIED)
        self.assert_safe_status(status)

    async def test_real_oauth_client_pending_slow_down_and_success_through_mock_http(self):
        # Exercise the real request, polling and validation implementations;
        # only HTTP responses and time are synthetic. No network sockets.
        from types import SimpleNamespace
        from unittest.mock import MagicMock
        from twitch import oauth as oauth_module
        session = MagicMock()
        def response(status, body):
            result = MagicMock(status=status)
            result.json = AsyncMock(return_value=body)
            ctx = MagicMock()
            ctx.__aenter__ = AsyncMock(return_value=result)
            ctx.__aexit__ = AsyncMock(return_value=False)
            return ctx
        device = self.device()
        pair = self.pair()
        responses = [response(200, dict(device_code=device.device_code, user_code=device.user_code,
                                      verification_uri=device.verification_uri, expires_in=120, interval=5)),
                     response(400, {"message": "authorization_pending"}),
                     response(400, {"message": "slow_down"}),
                     response(200, dict(access_token=pair.access_token, refresh_token=pair.refresh_token,
                                        expires_in=pair.expires_in, token_type="bearer")),
                     response(200, dict(client_id=self.oauth.client_id, user_id=self.token.user_id,
                                        login=self.token.login, scopes=list(TWITCH_SCOPES), expires_in=400))]
        def request(method, uri, **kwargs):
            self.assertFalse(kwargs["allow_redirects"])
            self.assertNotIn("client_secret", kwargs.get("data") or {})
            if uri.endswith("/validate"):
                self.assertIs(self.storage.load_stored_token().validation_state, ValidationState.PENDING)
            else:
                self.assertIsNone(self.storage.load_stored_token())
            return responses.pop(0)
        session.request.side_effect = request
        client = TwitchOAuthClient(self.oauth.client_id, session)
        manager = tm.TokenManager(self.fd, oauth=client, apply_access_token=self.apply,
                                  wall_time=lambda: self.now, monotonic=lambda: self.mono)
        self.managers.append(manager)
        await manager.start()
        intervals = []
        async def sleep(seconds):
            intervals.append(seconds)
            self.now += seconds
            self.mono += seconds
            await asyncio.sleep(0)
        # Replace module references, not global asyncio.sleep/time.monotonic.
        fake_asyncio = SimpleNamespace(sleep=sleep, timeout=asyncio.timeout,
                                      TimeoutError=asyncio.TimeoutError, CancelledError=asyncio.CancelledError)
        with patch.object(oauth_module, "time", SimpleNamespace(monotonic=lambda:self.mono)), \
             patch.object(oauth_module, "asyncio", fake_asyncio):
            status = await manager.authorize(self.prompts.append)
        self.check(status, AuthState.AUTHENTICATED, authenticated=True)
        self.assertEqual(intervals, [5, 5, 10])
        self.assertEqual(len(responses), 0)
        self.assertEqual(len(self.prompts), 1)
        calls = session.request.call_args_list
        self.assertEqual([c.args[1].rsplit("/",1)[1] for c in calls],
                         ["device", "token", "token", "token", "validate"])
        for call in calls[1:4]:
            self.assertEqual(call.kwargs["data"]["grant_type"], oauth_module.DEVICE_GRANT_TYPE)
            self.assertEqual(call.kwargs["data"]["device_code"], device.device_code)
        self.apply.assert_awaited_once_with(pair.access_token)
        self.assert_safe_status(status)

    async def test_delete_confirmation_and_live_unsent_marker_block_authorization(self):
        manager = await self.owned(replace(self.token, disconnect_state=DisconnectState.LOCAL_PENDING))
        with patch.object(PublicTokenStorage, "delete_stored_token", side_effect=SecureStorageUncertainError("synthetic")):
            await manager.recover()
            self.assertTrue(manager._delete_pending)
            await manager.authorize(self.prompts.append)
        self.no_device_request()
        await manager.retry_persistence()
        await manager.stop()
        manager = await self.owned(self.token)
        with patch.object(PublicTokenStorage, "save_stored_token", side_effect=SecureStorageWriteError("synthetic")):
            await manager.refresh()
        await manager.retry_persistence()
        self.assertIsNotNone(manager._unsent_marker)
        before = self.storage.load_stored_token()
        await manager.authorize(self.prompts.append)
        self.assertEqual(self.storage.load_stored_token(), before)
        self.no_device_request()

    async def test_cancel_and_ownership_loss_during_poll_preserves_cancellation_and_peer_notice(self):
        manager = await self.owned()
        async def wait(auth):
            (self.public / "token.lock").rename(self.public / "old.lock")
            (self.public / "token.lock").touch(mode=0o600)
            raise asyncio.CancelledError("synthetic-private-cancel")
        self.oauth.wait_for_authorization.side_effect = wait
        with self.assertRaises(asyncio.CancelledError) as exc:
            await manager.authorize(self.prompts.append)
        self.assertNotIn("synthetic-private-cancel", str(exc.exception))
        self.assertIs(manager.get_status().ownership_state, OwnershipState.ERROR)
        self.assertFalse(manager.get_status().authenticated)
        self.assertIsNone(self.storage.load_stored_token())
        self.assertIs(self.storage.load_auth_status().operation_state, OperationState.AUTHORIZING)
        with self.assertRaises(tm.TokenManagerError):
            await manager.start()

    async def test_concurrent_requests_after_denied_reauthorization_do_not_reapply_old_pair(self):
        manager = await self.owned(replace(self.token, generation=1))
        old = self.storage.load_stored_token()
        self.oauth.validate_token.reset_mock(); self.apply.reset_mock()
        entered, release = asyncio.Event(), asyncio.Event()
        async def wait(auth):
            entered.set(); await release.wait()
            raise tm.OAuthAuthorizationDenied("synthetic")
        self.oauth.wait_for_authorization.side_effect = wait
        first = asyncio.create_task(manager.authorize(self.prompts.append))
        await asyncio.wait_for(entered.wait(), 5)
        queued = [asyncio.create_task(call()) for call in (manager.refresh, manager.validate, manager.recover,
                                                         lambda:manager.authorize(self.prompts.append))]
        await asyncio.sleep(0); release.set()
        results = await asyncio.wait_for(asyncio.gather(first, *queued), 5)
        self.assertTrue(all(s.reauthentication_required and not s.authenticated for s in results))
        self.oauth.request_device_code.assert_awaited_once()
        self.oauth.validate_token.assert_not_awaited(); self.apply.assert_not_awaited()
        self.assertEqual(self.storage.load_stored_token(), old)


class TokenManagerDisconnectTests(unittest.IsolatedAsyncioTestCase):
    """R5-D: explicit local deletion and single-attempt remote revocation."""

    result = TokenManagerValidationTests.result
    manager = TokenManagerValidationTests.manager
    seed = TokenManagerValidationTests.seed
    check = TokenManagerValidationTests.check
    pair = TokenManagerRefreshTests.pair
    owned = TokenManagerRecoveryTests.owned
    device = TokenManagerAuthorizationTests.device

    async def asyncSetUp(self):
        await TokenManagerValidationTests.asyncSetUp(self)
        self.oauth.revoke_token = AsyncMock(return_value=None)
        self.oauth.request_device_code = AsyncMock(return_value=self.device())
        self.oauth.wait_for_authorization = AsyncMock(return_value=self.pair())

    async def asyncTearDown(self):
        # Resolve only explicitly retained persistence candidates for cleanup.
        for manager in reversed(self.managers):
            if manager._rotation_fenced and manager._rotation_pending:
                await manager.abandon_fenced_pending(confirm=True)
            elif manager._lock_fd is not None:
                if manager._pending_token is not None or manager._delete_pending:
                    await manager.retry_persistence()
            await manager.stop()
            self.assertIsNone(manager._lock_fd)
            self.assertIsNone(manager._directory_fd)

    async def active(self):
        manager = await self.owned(self.token)
        self.assertTrue(manager.get_status().authenticated)
        self.oauth.validate_token.reset_mock()
        self.apply.reset_mock()
        return manager

    def assert_local_complete(self, status, *, code=None):
        self.check(status, AuthState.UNAUTHENTICATED, code=code,
                   persistence=PersistenceState.NOT_APPLICABLE)
        self.assertIsNone(self.storage.load_stored_token())
        for key in ("user_id", "login", "display_name", "generation", "validated_at", "expires_at"):
            self.assertIsNone(getattr(status, key))
        self.assertEqual(decode_auth_status(encode_auth_status(status)), status)

    def no_other_oauth(self):
        self.oauth.refresh_token.assert_not_awaited()
        self.oauth.validate_token.assert_not_awaited()
        self.oauth.request_device_code.assert_not_awaited()
        self.oauth.wait_for_authorization.assert_not_awaited()
        self.apply.assert_not_awaited()

    async def test_local_disconnect_persists_marker_before_delete_without_network(self):
        manager = await self.active()
        legacy = self.root / "tokens" / "user_token.json"
        legacy.write_bytes(b"synthetic-legacy")
        inode = (self.public / "token.lock").stat().st_ino
        original = PublicTokenStorage.delete_stored_token
        def delete(storage):
            self.assertIs(self.storage.load_stored_token().disconnect_state, DisconnectState.LOCAL_PENDING)
            notice = self.storage.load_auth_status()
            self.assertFalse(notice.authenticated)
            self.assertIs(notice.operation_state, OperationState.DISCONNECTING)
            return original(storage)
        with patch.object(PublicTokenStorage, "delete_stored_token", delete):
            self.assert_local_complete(await manager.disconnect_local(confirm=True))
        self.assertEqual(legacy.read_bytes(), b"synthetic-legacy")
        self.assertEqual((self.public / "token.lock").stat().st_ino, inode)
        self.assertIsNone(manager._applied_token)
        self.assertIsNone(manager._pending_token)
        self.assertFalse(manager._delete_pending)
        self.oauth.revoke_token.assert_not_awaited()
        self.no_other_oauth()

    async def test_confirmation_required_and_absent_token_is_noop(self):
        manager = await self.owned()
        for call in (manager.disconnect_local, manager.revoke_and_disconnect):
            for value in (False, 1, "yes", None):
                with self.subTest(value=value):
                    with self.assertRaises(tm.TokenManagerError):
                        await call(confirm=value)
            self.assert_local_complete(await call(confirm=True))
        self.oauth.revoke_token.assert_not_awaited()
        self.no_other_oauth()

    async def test_local_marker_write_failure_defers_stop_and_never_deletes(self):
        manager = await self.active()
        before = self.storage.load_stored_token()
        with patch.object(PublicTokenStorage, "save_stored_token", side_effect=SecureStorageWriteError("synthetic")), \
             patch.object(PublicTokenStorage, "delete_stored_token") as deletion:
            self.check(await manager.disconnect_local(confirm=True), AuthState.BLOCKED,
                       code=AuthErrorCode.STORAGE_WRITE_FAILED, persistence=PersistenceState.PENDING, pending=True)
            self.assertEqual(self.storage.load_stored_token(), before)
            self.assertIs((await manager.stop()).error_code, AuthErrorCode.SHUTDOWN_INCOMPLETE)
            self.assertIsNotNone(manager._lock_fd)
            deletion.assert_not_called()
        with patch.object(PublicTokenStorage, "delete_stored_token") as deletion:
            status = await manager.retry_persistence()
            self.assertFalse(status.authenticated)
            self.assertIs(self.storage.load_stored_token().disconnect_state, DisconnectState.LOCAL_PENDING)
            deletion.assert_not_called()
        self.assert_local_complete(await manager.recover())
        self.assertIs((await manager.stop()).ownership_state, OwnershipState.RELEASED)
        self.oauth.revoke_token.assert_not_awaited()
        self.no_other_oauth()

    async def test_revoke_marker_write_failure_retry_only_saves_then_explicit_first_send(self):
        manager = await self.active()
        with patch.object(PublicTokenStorage, "save_stored_token", side_effect=SecureStorageWriteError("synthetic")), \
             patch.object(PublicTokenStorage, "delete_stored_token") as deletion:
            status = await manager.revoke_and_disconnect(confirm=True)
            self.assertTrue(status.persistence_pending)
            self.assertFalse(status.authenticated)
            self.assertIs(self.storage.load_stored_token().disconnect_state, DisconnectState.NONE)
            deletion.assert_not_called()
        status = await manager.retry_persistence()
        self.assertIs(status.error_code, AuthErrorCode.REVOCATION_FAILED)
        self.assertIs(self.storage.load_stored_token().disconnect_state, DisconnectState.REVOKE_PENDING)
        await manager.recover()
        await manager.maintain()
        self.oauth.revoke_token.assert_not_awaited()
        self.assert_local_complete(await manager.revoke_and_disconnect(confirm=True))
        self.oauth.revoke_token.assert_awaited_once_with(self.token.access_token)
        self.no_other_oauth()

    async def test_revoke_marker_replace_then_error_never_sends(self):
        manager = await self.active()
        original = PublicTokenStorage.save_stored_token
        def uncertain(storage, token):
            original(storage, token)
            raise SecureStorageUncertainError("synthetic")
        with patch.object(PublicTokenStorage, "save_stored_token", uncertain):
            self.check(await manager.revoke_and_disconnect(confirm=True), AuthState.BLOCKED,
                       code=AuthErrorCode.STORAGE_UNCERTAIN, persistence=PersistenceState.UNCERTAIN, pending=True)
        self.assertIs(self.storage.load_stored_token().disconnect_state, DisconnectState.REVOKE_PENDING)
        await manager.retry_persistence()
        self.oauth.revoke_token.assert_not_awaited()
        # Losing the original owner's never-sent knowledge prohibits replay.
        await manager.stop()
        restarted = await self.owned()
        self.assertIs((await restarted.revoke_and_disconnect(confirm=True)).error_code,
                      AuthErrorCode.REVOCATION_UNCERTAIN)
        self.oauth.revoke_token.assert_not_awaited()
        self.no_other_oauth()

    async def test_revoke_success_persists_both_markers_in_order_and_only_access_token(self):
        manager = await self.active()
        events = []
        save_original = PublicTokenStorage.save_stored_token
        delete_original = PublicTokenStorage.delete_stored_token
        def save(storage, token):
            events.append(token.disconnect_state)
            save_original(storage, token)
        async def revoke(value):
            self.assertEqual(value, self.token.access_token)
            self.assertIs(self.storage.load_stored_token().disconnect_state, DisconnectState.REVOKE_PENDING)
            self.assertIs(self.storage.load_auth_status().operation_state, OperationState.REVOKING)
            self.assertFalse(manager.get_status().authenticated)
            events.append("revoke")
        def delete(storage):
            self.assertIs(self.storage.load_stored_token().disconnect_state, DisconnectState.LOCAL_PENDING)
            events.append("delete")
            return delete_original(storage)
        self.oauth.revoke_token.side_effect = revoke
        with patch.object(PublicTokenStorage, "save_stored_token", save), \
             patch.object(PublicTokenStorage, "delete_stored_token", delete):
            self.assert_local_complete(await manager.revoke_and_disconnect(confirm=True))
        self.assertEqual(events, [DisconnectState.REVOKE_PENDING, "revoke", DisconnectState.LOCAL_PENDING, "delete"])
        self.oauth.revoke_token.assert_awaited_once_with(self.token.access_token)
        self.no_other_oauth()

    async def test_remote_failures_and_invalid_adapter_result_are_uncertain_no_replay(self):
        for problem in (OAuthCommunicationError("synthetic-private"), OAuthResponseError("synthetic-private"),
                        RuntimeError("synthetic-private"), True):
            with self.subTest(problem=type(problem).__name__):
                manager = await self.active()
                self.oauth.revoke_token.reset_mock(side_effect=True, return_value=True)
                if isinstance(problem, Exception):
                    self.oauth.revoke_token.side_effect = problem
                else:
                    self.oauth.revoke_token.return_value = problem
                status = await manager.revoke_and_disconnect(confirm=True)
                self.check(status, AuthState.BLOCKED, code=AuthErrorCode.REVOCATION_UNCERTAIN)
                self.assertNotIn(b"synthetic-private", encode_auth_status(status))
                self.assertIs(self.storage.load_stored_token().disconnect_state, DisconnectState.REVOKE_UNCERTAIN)
                await manager.revoke_and_disconnect(confirm=True)
                await manager.recover(); await manager.validate(); await manager.refresh(); await manager.maintain()
                self.oauth.revoke_token.assert_awaited_once()
                self.no_other_oauth()
                await manager.stop()
                restarted = await self.owned()
                await restarted.revoke_and_disconnect(confirm=True)
                await restarted.recover()
                self.oauth.revoke_token.assert_awaited_once()
                self.assert_local_complete(await restarted.disconnect_local(confirm=True))
                self.oauth.revoke_token.assert_awaited_once()
                await restarted.stop()
                await asyncio.sleep(0)

    async def test_cancel_during_revoke_preserves_uncertain_and_sanitizes_exception(self):
        manager = await self.active()
        entered = asyncio.Event()
        async def revoke(value):
            entered.set()
            await asyncio.Future()
        self.oauth.revoke_token.side_effect = revoke
        task = asyncio.create_task(manager.revoke_and_disconnect(confirm=True))
        await asyncio.wait_for(entered.wait(), 5)
        task.cancel("synthetic-private-cancel")
        with self.assertRaises(asyncio.CancelledError) as exc:
            await task
        self.assertNotIn("synthetic-private-cancel", str(exc.exception))
        self.check(manager.get_status(), AuthState.BLOCKED, code=AuthErrorCode.REVOCATION_UNCERTAIN)
        self.assertIs(self.storage.load_stored_token().disconnect_state, DisconnectState.REVOKE_UNCERTAIN)
        await manager.recover(); await manager.revoke_and_disconnect(confirm=True)
        self.oauth.revoke_token.assert_awaited_once()
        self.no_other_oauth()

    async def test_revoke_uncertain_marker_save_failure_keeps_pending_and_durable_stop_marker(self):
        manager = await self.active()
        original = PublicTokenStorage.save_stored_token
        def save(storage, token):
            if token.disconnect_state is DisconnectState.REVOKE_UNCERTAIN:
                raise SecureStorageWriteError("synthetic")
            original(storage, token)
        self.oauth.revoke_token.side_effect = OAuthCommunicationError("synthetic")
        with patch.object(PublicTokenStorage, "save_stored_token", save):
            status = await manager.revoke_and_disconnect(confirm=True)
            self.assertTrue(status.persistence_pending)
            self.assertIs(manager._pending_token.disconnect_state, DisconnectState.REVOKE_UNCERTAIN)
            self.assertIs(self.storage.load_stored_token().disconnect_state, DisconnectState.REVOKE_PENDING)
            self.assertIs((await manager.stop()).error_code, AuthErrorCode.SHUTDOWN_INCOMPLETE)
        await manager.retry_persistence()
        self.assertIs(self.storage.load_stored_token().disconnect_state, DisconnectState.REVOKE_UNCERTAIN)
        await manager.stop()
        self.oauth.revoke_token.assert_awaited_once()
        self.no_other_oauth()

    async def test_remote_success_then_local_marker_save_failure_only_saves_on_retry(self):
        manager = await self.active()
        original = PublicTokenStorage.save_stored_token
        def save(storage, token):
            if token.disconnect_state is DisconnectState.LOCAL_PENDING:
                raise SecureStorageWriteError("synthetic")
            original(storage, token)
        with patch.object(PublicTokenStorage, "save_stored_token", save), \
             patch.object(PublicTokenStorage, "delete_stored_token") as deletion:
            status = await manager.revoke_and_disconnect(confirm=True)
            self.assertTrue(status.persistence_pending)
            self.assertIs(manager._pending_token.disconnect_state, DisconnectState.LOCAL_PENDING)
            self.assertIs(self.storage.load_stored_token().disconnect_state, DisconnectState.REVOKE_PENDING)
            deletion.assert_not_called()
        with patch.object(PublicTokenStorage, "delete_stored_token") as deletion:
            await manager.retry_persistence()
            deletion.assert_not_called()
        self.assertIs(self.storage.load_stored_token().disconnect_state, DisconnectState.LOCAL_PENDING)
        self.assert_local_complete(await manager.recover())
        self.oauth.revoke_token.assert_awaited_once()
        self.no_other_oauth()

    async def test_remote_success_then_local_marker_replace_uncertainty_requires_retry(self):
        manager = await self.active()
        original = PublicTokenStorage.save_stored_token
        def save(storage, token):
            original(storage, token)
            if token.disconnect_state is DisconnectState.LOCAL_PENDING:
                raise SecureStorageUncertainError("synthetic")
        with patch.object(PublicTokenStorage, "save_stored_token", save), \
             patch.object(PublicTokenStorage, "delete_stored_token") as deletion:
            self.check(await manager.revoke_and_disconnect(confirm=True), AuthState.BLOCKED,
                       code=AuthErrorCode.STORAGE_UNCERTAIN, persistence=PersistenceState.UNCERTAIN, pending=True)
            deletion.assert_not_called()
        self.assertIs(self.storage.load_stored_token().disconnect_state, DisconnectState.LOCAL_PENDING)
        await manager.retry_persistence()
        self.assert_local_complete(await manager.recover())
        self.oauth.revoke_token.assert_awaited_once()
        self.no_other_oauth()

    async def test_remote_success_then_delete_failure_retries_and_restarts_unauthenticated(self):
        manager = await self.active()
        with patch.object(PublicTokenStorage, "delete_stored_token", side_effect=SecureStorageWriteError("synthetic")):
            self.check(await manager.revoke_and_disconnect(confirm=True), AuthState.BLOCKED,
                       code=AuthErrorCode.DISCONNECT_FAILED, persistence=PersistenceState.FAILED, pending=True)
            self.assertIs(self.storage.load_stored_token().disconnect_state, DisconnectState.LOCAL_PENDING)
            self.assertIs((await manager.stop()).error_code, AuthErrorCode.SHUTDOWN_INCOMPLETE)
        self.assert_local_complete(await manager.retry_persistence())
        await manager.stop()
        restarted = await self.owned()
        self.assert_local_complete(await restarted.recover())
        self.oauth.revoke_token.assert_awaited_once()
        self.no_other_oauth()

    async def test_delete_after_effect_uncertainty_never_restores_old_token(self):
        manager = await self.active()
        original = PublicTokenStorage.delete_stored_token
        def delete(storage):
            original(storage)
            raise SecureStorageUncertainError("synthetic")
        with patch.object(PublicTokenStorage, "delete_stored_token", delete):
            self.check(await manager.revoke_and_disconnect(confirm=True), AuthState.BLOCKED,
                       code=AuthErrorCode.STORAGE_UNCERTAIN, persistence=PersistenceState.UNCERTAIN, pending=True)
        self.assertIsNone(self.storage.load_stored_token())
        with patch.object(PublicTokenStorage, "save_stored_token", side_effect=AssertionError("unexpected write")) as save:
            self.assert_local_complete(await manager.retry_persistence())
            save.assert_not_called()
        self.oauth.revoke_token.assert_awaited_once()
        self.no_other_oauth()

    async def test_corrupt_storage_and_unowned_managers_refuse_disconnect(self):
        p = self.public / "user_token.json"
        raw = b"synthetic malformed"
        p.write_bytes(raw); p.chmod(0o600)
        manager = await self.owned()
        for call in (manager.disconnect_local, manager.revoke_and_disconnect):
            self.assertIs((await call(confirm=True)).error_code, AuthErrorCode.STORAGE_INVALID)
        self.assertEqual(p.read_bytes(), raw)
        other = self.manager()
        await other.start()
        for call in (other.disconnect_local, other.revoke_and_disconnect):
            with self.assertRaises(tm.TokenManagerError):
                await call(confirm=True)
        self.oauth.revoke_token.assert_not_awaited()
        self.no_other_oauth()

    async def test_mismatched_client_remote_refused_but_confirmed_local_allowed(self):
        manager = await self.owned(replace(self.token, client_id="synthetic-other-client"))
        self.assertIs((await manager.revoke_and_disconnect(confirm=True)).error_code, AuthErrorCode.CLIENT_MISMATCH)
        self.assertIs(self.storage.load_stored_token().disconnect_state, DisconnectState.NONE)
        self.assert_local_complete(await manager.disconnect_local(confirm=True))
        self.oauth.revoke_token.assert_not_awaited()
        self.no_other_oauth()

    async def test_pending_new_authorization_pair_cannot_be_discarded_by_disconnect(self):
        manager = await self.owned()
        with patch.object(PublicTokenStorage, "save_stored_token", side_effect=SecureStorageWriteError("synthetic")):
            status = await manager.authorize(lambda value: None)
        self.assertTrue(status.persistence_pending)
        candidate = manager._pending_token
        for call in (manager.disconnect_local, manager.revoke_and_disconnect):
            status = await call(confirm=True)
            self.assertTrue(status.persistence_pending)
            self.assertIs(manager._pending_token, candidate)
        self.assertIsNone(self.storage.load_stored_token())
        await manager.retry_persistence()
        self.assertEqual(self.storage.load_stored_token(), candidate)
        self.oauth.revoke_token.assert_not_awaited()
        self.oauth.refresh_token.assert_not_awaited()
        self.oauth.validate_token.assert_not_awaited()
        self.apply.assert_not_awaited()

    async def test_disconnect_then_authorize_allows_new_account_generation_one(self):
        manager = await self.active()
        self.assert_local_complete(await manager.disconnect_local(confirm=True))
        self.oauth.validate_token.return_value = self.result(user_id="synthetic-new-user")
        result = await manager.authorize(lambda prompt: None)
        self.assertTrue(result.authenticated)
        self.assertEqual(result.user_id, "synthetic-new-user")
        self.assertEqual(result.generation, 1)
        self.assertEqual(self.storage.load_stored_token().expected_user_id, "synthetic-new-user")
        self.oauth.revoke_token.assert_not_awaited()
        self.oauth.refresh_token.assert_not_awaited()

    async def test_remote_ownership_loss_never_saves_outcome_or_deletes(self):
        manager = await self.active()
        async def revoke(value):
            (self.public / "token.lock").rename(self.public / "old.lock")
            (self.public / "token.lock").touch(mode=0o600)
        self.oauth.revoke_token.side_effect = revoke
        with patch.object(PublicTokenStorage, "delete_stored_token") as deletion:
            status = await manager.revoke_and_disconnect(confirm=True)
            self.assertIs(status.ownership_state, OwnershipState.ERROR)
            self.assertFalse(status.authenticated)
            deletion.assert_not_called()
        self.assertIs(self.storage.load_stored_token().disconnect_state, DisconnectState.REVOKE_PENDING)
        with self.assertRaises(tm.TokenManagerError):
            await manager.start()
        self.oauth.revoke_token.assert_awaited_once()
        self.no_other_oauth()

    async def test_remote_status_write_failure_does_not_rollback_token_deletion(self):
        manager = await self.active()
        with patch.object(PublicTokenStorage, "save_auth_status", side_effect=SecureStorageWriteError("synthetic")):
            status = await manager.revoke_and_disconnect(confirm=True)
            self.assert_local_complete(status, code=AuthErrorCode.STATUS_WRITE_FAILED)
        self.assertTrue(manager.status_write_failed)
        self.oauth.revoke_token.assert_awaited_once()
        self.no_other_oauth()

    async def test_queued_disconnect_during_authorization_does_not_delete_new_series(self):
        manager = await self.active()
        entered, release = asyncio.Event(), asyncio.Event()
        async def wait(authorization):
            entered.set(); await release.wait()
            return self.pair()
        self.oauth.wait_for_authorization.side_effect = wait
        first = asyncio.create_task(manager.authorize(lambda prompt: None))
        await asyncio.wait_for(entered.wait(), 5)
        queued = [asyncio.create_task(call(confirm=True)) for call in
                  (manager.disconnect_local, manager.revoke_and_disconnect)]
        await asyncio.sleep(0); release.set()
        results = await asyncio.wait_for(asyncio.gather(first, *queued), 5)
        self.assertTrue(all(s.authenticated and s.generation == 1 for s in results))
        self.assertEqual(self.storage.load_stored_token().access_token, self.pair().access_token)
        self.oauth.revoke_token.assert_not_awaited()
        self.oauth.refresh_token.assert_not_awaited()

    async def test_queued_auth_and_refresh_during_revoke_do_not_reapply_or_repeat(self):
        manager = await self.active()
        entered, release = asyncio.Event(), asyncio.Event()
        async def revoke(value):
            entered.set(); await release.wait()
        self.oauth.revoke_token.side_effect = revoke
        first = asyncio.create_task(manager.revoke_and_disconnect(confirm=True))
        await asyncio.wait_for(entered.wait(), 5)
        queued = [asyncio.create_task(call()) for call in (
            manager.refresh, manager.validate, manager.recover, manager.retry_persistence,
            lambda: manager.authorize(lambda prompt: None),
            lambda: manager.revoke_and_disconnect(confirm=True))]
        await asyncio.sleep(0); release.set()
        results = await asyncio.wait_for(asyncio.gather(first, *queued), 5)
        for status in results:
            self.assert_local_complete(status)
        self.oauth.revoke_token.assert_awaited_once()
        self.no_other_oauth()

    async def test_unsafe_target_after_start_is_not_removed_or_repaired(self):
        manager = await self.active()
        path = self.public / "user_token.json"
        before = path.read_bytes()
        path.chmod(0o644)
        try:
            status = await manager.disconnect_local(confirm=True)
            self.assertIs(status.error_code, AuthErrorCode.STORAGE_UNSAFE)
            self.assertTrue(status.persistence_pending)
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o644)
            await manager.revoke_and_disconnect(confirm=True)
        finally:
            path.chmod(0o600)
        await manager.retry_persistence()
        self.assert_local_complete(await manager.recover())
        self.oauth.revoke_token.assert_not_awaited()
        self.no_other_oauth()

    async def test_clock_failure_after_revoke_retains_local_marker_without_deleting(self):
        manager = await self.active()
        now = self.now
        async def revoke(value):
            self.now = float("nan")
        self.oauth.revoke_token.side_effect = revoke
        try:
            status = await manager.revoke_and_disconnect(confirm=True)
            self.assertIs(status.error_code, AuthErrorCode.INTERNAL_ERROR)
            self.assertFalse(status.authenticated)
            self.assertIs(self.storage.load_stored_token().disconnect_state, DisconnectState.LOCAL_PENDING)
            self.assertTrue(manager._delete_pending)
        finally:
            self.now = now
        self.assert_local_complete(await manager.retry_persistence())
        self.oauth.revoke_token.assert_awaited_once()
        self.no_other_oauth()

    async def test_cancel_local_marker_save_after_effect_never_deletes_until_retry(self):
        manager = await self.active()
        original = PublicTokenStorage.save_stored_token
        def cancel(storage, token):
            original(storage, token)
            raise asyncio.CancelledError("synthetic-private-cancel")
        with patch.object(PublicTokenStorage, "save_stored_token", cancel), \
             patch.object(PublicTokenStorage, "delete_stored_token") as deletion:
            with self.assertRaises(asyncio.CancelledError) as exc:
                await manager.disconnect_local(confirm=True)
            self.assertNotIn("synthetic-private-cancel", str(exc.exception))
            deletion.assert_not_called()
        self.check(manager.get_status(), AuthState.BLOCKED, code=AuthErrorCode.STORAGE_UNCERTAIN,
                   persistence=PersistenceState.UNCERTAIN, pending=True)
        self.assertIs(self.storage.load_stored_token().disconnect_state, DisconnectState.LOCAL_PENDING)
        await manager.retry_persistence()
        self.assert_local_complete(await manager.recover())
        self.oauth.revoke_token.assert_not_awaited()
        self.no_other_oauth()

    async def test_remote_cancel_and_failed_uncertainty_save_survives_restart_marker(self):
        manager = await self.active()
        original = PublicTokenStorage.save_stored_token
        def save(storage, token):
            if token.disconnect_state is DisconnectState.REVOKE_UNCERTAIN:
                raise SecureStorageWriteError("synthetic")
            original(storage, token)
        self.oauth.revoke_token.side_effect = asyncio.CancelledError("synthetic-private-cancel")
        with patch.object(PublicTokenStorage, "save_stored_token", save):
            with self.assertRaises(asyncio.CancelledError):
                await manager.revoke_and_disconnect(confirm=True)
        self.assertIs(self.storage.load_stored_token().disconnect_state, DisconnectState.REVOKE_PENDING)
        self.assertIs(manager._pending_token.disconnect_state, DisconnectState.REVOKE_UNCERTAIN)
        self.assertFalse(manager.get_status().authenticated)
        await manager.retry_persistence()
        self.assertIs(self.storage.load_stored_token().disconnect_state, DisconnectState.REVOKE_UNCERTAIN)
        await manager.stop()
        restarted = await self.owned()
        await restarted.recover()
        await restarted.revoke_and_disconnect(confirm=True)
        self.oauth.revoke_token.assert_awaited_once()
        self.no_other_oauth()

    async def test_actual_process_exit_after_remote_success_local_marker_allows_only_delete(self):
        # No actual Twitch connection; abrupt exit of an isolated test process.
        self.seed()
        child = r'''
import asyncio, os, sys
from unittest.mock import AsyncMock, Mock, patch
sys.path.insert(0, sys.argv[1])
from core.secure_storage import SecureStorageWriteError
from twitch.oauth import TwitchOAuthClient, TokenValidation, TWITCH_SCOPES
from twitch.token_manager import TokenManager
from twitch.public_token_storage import PublicTokenStorage
async def main():
    fd = os.open(sys.argv[2], os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    oauth = Mock(spec=TwitchOAuthClient)
    oauth.client_id = "synthetic-client"
    oauth.validate_token = AsyncMock(return_value=TokenValidation(client_id=oauth.client_id,
        user_id="synthetic-user",login="synthetic-login",scopes=TWITCH_SCOPES,expires_in=400))
    oauth.revoke_token = AsyncMock(return_value=None)
    manager = TokenManager(fd, oauth=oauth, apply_access_token=AsyncMock(),
                           wall_time=lambda:1700000000, monotonic=lambda:100.0)
    assert (await manager.start()).authenticated
    with patch.object(PublicTokenStorage,"delete_stored_token",side_effect=SecureStorageWriteError("synthetic")):
        result = await manager.revoke_and_disconnect(confirm=True)
        assert result.persistence_pending and not result.authenticated
        oauth.revoke_token.assert_awaited_once()
    os._exit(0)
asyncio.run(main())
'''
        proc = await asyncio.create_subprocess_exec(sys.executable, "-I", "-B", "-c", child,
            str(Path(__file__).resolve().parents[1]), str(self.root),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), 10)
        finally:
            if proc.returncode is None:
                proc.kill(); await proc.wait()
        self.assertEqual(proc.returncode, 0, (stdout, stderr))
        self.assertIs(self.storage.load_stored_token().disconnect_state, DisconnectState.LOCAL_PENDING)
        manager = await self.owned()
        self.assertFalse(manager.get_status().authenticated)
        self.assert_local_complete(await manager.recover())
        self.oauth.revoke_token.assert_not_awaited()
        self.no_other_oauth()

    async def test_real_oauth_revoke_http_success_redirect_and_service_error(self):
        from unittest.mock import MagicMock
        for http in (200, 302, 503):
            with self.subTest(http=http):
                self.seed()
                session = MagicMock()
                responses = []
                def response(status, body):
                    result = MagicMock(status=status)
                    result.json = AsyncMock(return_value=body)
                    ctx = MagicMock()
                    ctx.__aenter__ = AsyncMock(return_value=result)
                    ctx.__aexit__ = AsyncMock(return_value=False)
                    return ctx
                responses.append(response(200, dict(client_id=self.oauth.client_id,
                    user_id=self.token.user_id,login=self.token.login,scopes=list(TWITCH_SCOPES), expires_in=400)))
                responses.append(response(http, {}))
                def request(method, uri, **kwargs):
                    self.assertFalse(kwargs["allow_redirects"])
                    self.assertNotIn("client_secret", kwargs.get("data") or {})
                    if uri.endswith("/revoke"):
                        self.assertEqual(method, "POST")
                        self.assertEqual(kwargs["data"], {"client_id": self.oauth.client_id, "token":self.token.access_token})
                        self.assertIs(self.storage.load_stored_token().disconnect_state, DisconnectState.REVOKE_PENDING)
                    return responses.pop(0)
                session.request.side_effect = request
                client = TwitchOAuthClient(self.oauth.client_id, session)
                manager = tm.TokenManager(self.fd, oauth=client, apply_access_token=self.apply,
                    wall_time=lambda:self.now, monotonic=lambda:self.mono)
                self.managers.append(manager)
                self.assertTrue((await manager.start()).authenticated)
                status = await manager.revoke_and_disconnect(confirm=True)
                if http == 200:
                    self.assert_local_complete(status)
                else:
                    self.assertIs(status.error_code, AuthErrorCode.REVOCATION_UNCERTAIN)
                    self.assertIs(self.storage.load_stored_token().disconnect_state, DisconnectState.REVOKE_UNCERTAIN)
                    await manager.recover()
                    await manager.revoke_and_disconnect(confirm=True)
                self.assertEqual([c.args[1].rsplit("/", 1)[1] for c in session.request.call_args_list], ["validate","revoke"])
                self.assertEqual(responses, [])
                await manager.stop()
                await asyncio.sleep(0)
