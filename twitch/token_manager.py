"""Public OAuth token manager: ownership, startup, validation and refresh.

Authorization, revocation, recovery and residual-file handling are explicit
operations. Chat consumers use chat_identity() on the owner loop. The root
descriptor and clients are borrowed. Single event loop; callbacks must not
re-enter the manager. A status snapshot is not chat gating.
"""

from __future__ import annotations

import asyncio
import errno
import fcntl
import inspect
import math
import os
import re
import stat
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace

from core.secure_storage import (
    SecureStorageReadError,
    SecureStorageUncertainError,
    SecureStorageUnsafeError,
    SecureStorageWriteError,
    _validate_private_directory_fd,
    _validate_private_file_fd,
    _validate_private_target_at,
    delete_private_file_at,
)
from twitch.auth_state import (
    AUTH_STATUS_SCHEMA_VERSION,
    AuthErrorCode,
    AuthState,
    AuthStatus,
    OperationState,
    OwnershipState,
    PersistenceState,
)
from twitch.public_token_storage import (
    TOKEN_AUTH_METHOD,
    TOKEN_SCHEMA_VERSION,
    TOKEN_TYPE,
    DisconnectState,
    PublicTokenStorage,
    RefreshState,
    RejectionReason,
    StoredToken,
    ValidationState,
    open_public_token_directory_at,
)
from twitch.auth_schema import (
    AuthSchemaInvalidError,
    AuthSchemaUnsupportedError,
    encode_stored_token,
    _require_string,
)
from twitch.oauth import (
    DeviceAuthorization,
    OAuthAuthorizationDenied,
    OAuthDeviceCodeExpired,
    _validate_verification_uri,
    OAuthClientMismatch,
    OAuthCommunicationError,
    OAuthInvalidToken,
    OAuthMissingScope,
    OAuthResponseError,
    OAuthTokens,
    TokenValidation,
    TwitchOAuthClient,
    TWITCH_SCOPES, MUSIC_WRITE_SCOPE,
)


_LOCK_FILENAME = "token.lock"
_MAX_TIMESTAMP = (1 << 63) - 1
_VALIDATION_LIMIT = 3600
_REFRESH_MARGIN = 300
_VALIDATION_RETRY_MIN = 30
_VALIDATION_RETRY_MAX = 300
_SAVE_RETRY_MIN = 5
_SAVE_RETRY_MAX = 60
_MAINTENANCE_POLL = 1.0
_RESIDUAL_PREFIX = ".avb-private-"
_RESIDUAL_NAME = re.compile(r"\.avb-private-[0-9a-f]{32}\.tmp", re.ASCII)


@dataclass(frozen=True, slots=True)
class ResidualCleanupResult:
    """Counts only; no names, file contents, or raw system errors.

    inspected counts prefix-matching entries. eligible counts entries passing
    name and metadata checks. review_required counts rejected entries.
    removed counts confirmed deletions, not an uncertain unlink. A failed or
    interrupted scan is identified by error_code; counts are not exhaustive.
    """

    inspected: int = 0
    eligible: int = 0
    review_required: int = 0
    removed: int = 0
    error_code: AuthErrorCode | None = None


@dataclass(frozen=True, slots=True)
class AuthorizationPrompt:
    """Transient user-facing data only; never a status record or log payload.

    The URI is the validated, canonical Twitch activation page without a
    query or fragment. Enter the user code separately. The deadline belongs
    to the OAuth client; expires_in is an approximate remaining whole-second
    snapshot. The device code and tokens are deliberately absent.
    """

    verification_uri: str = field(repr=False)
    user_code: str = field(repr=False)
    expires_in: int


class TokenManagerError(RuntimeError):
    """Safe lifecycle/API error (not a raw system or OAuth error)."""


class _LockBusy(TokenManagerError):
    pass


class _LockError(TokenManagerError):
    pass


def _close_once(fd: int) -> bool:
    """Linux: never retry close on a possibly recycled descriptor number."""
    try:
        os.close(fd)
    except OSError:
        return False
    return True


def _check_lock_stat(info: os.stat_result) -> None:
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.geteuid()
        or stat.S_IMODE(info.st_mode) != 0o600
        or info.st_nlink != 1
    ):
        raise SecureStorageUnsafeError("Unsafe token lock file.")


def _lock_entry_stat(directory_fd: int) -> os.stat_result:
    try:
        info = os.stat(_LOCK_FILENAME, dir_fd=directory_fd,
                       follow_symlinks=False)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR, errno.ENOENT):
            raise SecureStorageUnsafeError("Token lock entry changed.") from None
        raise _LockError("Cannot inspect token lock.") from None
    _check_lock_stat(info)
    return info


def _verify_lock_identity(directory_fd: int, lock_fd: int) -> None:
    _validate_private_directory_fd(directory_fd)
    try:
        opened = _validate_private_file_fd(lock_fd)
    except SecureStorageReadError:
        raise _LockError("Cannot inspect token lock descriptor.") from None
    entry = _lock_entry_stat(directory_fd)
    if (opened.st_dev, opened.st_ino) != (entry.st_dev, entry.st_ino):
        raise SecureStorageUnsafeError("Token lock identity changed.")


def _acquire_token_lock_at(directory_fd: int) -> int:
    """Return an owned, non-inheritable descriptor with exclusive flock.

    Never truncate, chmod, replace or unlink the lock. A new lock is created
    exclusively; an existing entry is inspected without following links.
    The directory and lock are synced while holding the lock, including on
    reuse, so earlier uncertain creation can be confirmed. Only cooperating
    processes are covered; hostile same-UID processes and forked children
    retaining an inherited open file description are outside this contract.
    """
    _validate_private_directory_fd(directory_fd)
    flags = os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
    fd = None
    try:
        try:
            fd = os.open(_LOCK_FILENAME, flags | os.O_CREAT | os.O_EXCL,
                         0o600, dir_fd=directory_fd)
        except FileExistsError:
            _lock_entry_stat(directory_fd)
            fd = os.open(_LOCK_FILENAME, flags, dir_fd=directory_fd)
        _verify_lock_identity(directory_fd, fd)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in (errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK):
                raise _LockBusy("Token storage is already owned.") from None
            raise _LockError("Cannot acquire token lock.") from None
        _verify_lock_identity(directory_fd, fd)
        try:
            os.fsync(fd)
            os.fsync(directory_fd)
        except OSError:
            raise SecureStorageUncertainError(
                "Cannot confirm token lock persistence."
            ) from None
        _verify_lock_identity(directory_fd, fd)
    except OSError as exc:
        if fd is not None:
            _close_once(fd)
        if exc.errno in (errno.ELOOP, errno.ENOTDIR, errno.ENOENT):
            raise SecureStorageUnsafeError("Unsafe token lock entry.") from None
        raise _LockError("Cannot open token lock.") from None
    except BaseException:
        if fd is not None:
            _close_once(fd)
        raise
    return fd


def _ownership_error(exc: Exception) -> tuple[OwnershipState, AuthErrorCode]:
    if isinstance(exc, _LockBusy):
        return OwnershipState.BUSY, AuthErrorCode.LOCK_BUSY
    if isinstance(exc, SecureStorageUnsafeError):
        code = AuthErrorCode.STORAGE_UNSAFE
    elif isinstance(exc, SecureStorageUncertainError):
        code = AuthErrorCode.STORAGE_UNCERTAIN
    elif isinstance(exc, SecureStorageWriteError):
        code = AuthErrorCode.STORAGE_WRITE_FAILED
    elif isinstance(exc, SecureStorageReadError):
        code = AuthErrorCode.STORAGE_READ_FAILED
    elif isinstance(exc, _LockError):
        code = AuthErrorCode.LOCK_ERROR
    else:
        code = AuthErrorCode.INTERNAL_ERROR
    return OwnershipState.ERROR, code


class TokenManager:
    """Single-loop, single-lifetime manager with retryable ownership acquisition.

    start() acquires ownership and checks saved credentials. start(),
    validate() and stop() return immutable AuthStatus snapshots. A failed start may be retried explicitly; stop()
    is terminal and idempotent. get_status() is an in-process snapshot, not
    an authorization check for a chat consumer. No fork while owning the
    lock, no externally closed/reused borrowed root FD, and no concurrent
    thread/event-loop use. Call stop() before disposing of this manager.
    """

    def __init__(
        self,
        project_root_fd: int,
        *,
        oauth: TwitchOAuthClient,
        apply_access_token: Callable[[str], Awaitable[None]],
        wall_time: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
        storage_factory: Callable[[int], PublicTokenStorage] = PublicTokenStorage,
    ) -> None:
        if type(project_root_fd) is not int or project_root_fd < 0:
            raise TokenManagerError("Invalid project root descriptor.")
        if not all(callable(x) for x in (
            apply_access_token, wall_time, monotonic, storage_factory,
        )):
            raise TokenManagerError("Invalid token manager dependency.")
        self._root_fd = project_root_fd
        self._oauth = oauth
        self._apply_access_token = apply_access_token
        self._wall_time = wall_time
        self._monotonic = monotonic
        self._storage_factory = storage_factory
        self._operation_lock = asyncio.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._directory_fd: int | None = None
        self._lock_fd: int | None = None
        self._storage: PublicTokenStorage | None = None
        self._stopped = False
        self._status_write_failed = False
        # Distinct roles; never replace a pending write with another attempt.
        self._saved_token: StoredToken | None = None
        self._pending_token: StoredToken | None = None
        self._applied_token: StoredToken | None = None
        self._validation_started: float | None = None
        self._usable_until: float | None = None
        self._wall_usable_until: int | None = None
        self._token_expiry_mono: float | None = None
        self._last_monotonic: float | None = None
        self._load_failed = False
        # Only this live owner may send a marker known never to have been sent.
        self._unsent_marker: StoredToken | None = None
        self._unsent_revoke_marker: StoredToken | None = None
        # Protect any received fresh pair, from Refresh or Device Code,
        # with the existing pending/fenced lifetime rules.
        self._rotation_pending = False
        self._rotation_fenced = False
        # Generation numbers are only meaningful within an authorization
        # series. Invalidate queued operations across an explicit authorization.
        self._authorization_epoch = 0
        self._authorization_pending = False
        self._ownership_fenced = False
        self._delete_pending = False
        self._shutdown_requested = False
        self._needs_validation = True
        self._next_attempt = 0.0
        self._retry_kind: str | None = None
        self._retry_delay = 0
        self._refresh_not_before = 0.0
        self._maintenance_running = False
        self._expiry_notice_pending = False
        self._maintenance_wake = asyncio.Event()
        self._status = AuthStatus(
            schema_version=AUTH_STATUS_SCHEMA_VERSION,
            state=AuthState.UNINITIALIZED,
            operation_state=OperationState.IDLE,
            persistence_state=PersistenceState.NOT_APPLICABLE,
            ownership_state=OwnershipState.NOT_ACQUIRED,
            authenticated=False,
            user_id=None, login=None, display_name=None, generation=None,
            validated_at=None, expires_at=None, updated_at=self._timestamp(),
            persistence_pending=False, reauthentication_required=False,
            error_code=None,
        )

    def _timestamp(self) -> int:
        try:
            value = self._wall_time()
            if (type(value) not in (float, int) or value < 0
                    or (type(value) is float and not math.isfinite(value))
                    or value > _MAX_TIMESTAMP):
                raise ValueError
            return int(value)
        except Exception:
            raise TokenManagerError("Invalid token manager clock.") from None

    def _bind_loop(self) -> None:
        loop = asyncio.get_running_loop()
        if self._loop is None:
            self._loop = loop
        elif self._loop is not loop:
            raise TokenManagerError("Token manager event loop mismatch.")

    @property
    def status_write_failed(self) -> bool:
        """Notification failure is separate from the primary auth error."""
        return self._status_write_failed

    def get_status(self) -> AuthStatus:
        # Expiry is checked even without a scheduled validation. Never let a
        # failed clock or elapsed deadline resurrect an applied generation.
        if self._status.authenticated and not self._active_valid():
            self._clear_applied()
            try:
                stamp = self._timestamp()
            except TokenManagerError:
                stamp = self._status.updated_at
            self._status = replace(self._status, state=AuthState.DEGRADED,
                authenticated=False, updated_at=stamp)
            self._expiry_notice_pending = True
        if self._status_write_failed and self._status.error_code is None:
            return replace(self._status, error_code=AuthErrorCode.STATUS_WRITE_FAILED)
        return self._status

    def chat_identity(self) -> tuple[str, int] | None:
        """Check the live owner and the actual applied token, never a status file.

        Must run on this manager's event loop. No token leaves this method.
        A pending rotation, incomplete write or expired validation closes the gate.
        """
        self._bind_loop()
        if (self._stopped or self._shutdown_requested or self._lock_fd is None
                or self._ownership_fenced or self._rotation_fenced):
            return None
        try:
            self._ensure_owned()
        except Exception as exc:
            self._lose_ownership(exc)
            return None
        token = self._applied_token
        if (token is None or token is not self._saved_token
                or self._pending_token is not None or self._delete_pending
                or self._rotation_pending or self._authorization_pending
                or token.validation_state is not ValidationState.VERIFIED
                or token.refresh_state is not RefreshState.IDLE
                or token.disconnect_state is not DisconnectState.NONE
                or not token.user_id or token.user_id != token.expected_user_id
                or token.client_id != self._oauth.client_id
                or not all(scope in token.scopes for scope in TWITCH_SCOPES)
                or not self._active_valid()):
            return None
        return token.user_id, token.generation

    def has_chat_scope(self, scope):
        return self.chat_identity() is not None and (scope is None or scope in self._applied_token.scopes)

    def can_write_chat(self) -> bool:
        """Only a currently applied, validated and durably saved token may send."""
        return self.chat_identity() is not None and MUSIC_WRITE_SCOPE in self._applied_token.scopes

    def _publish_status(self) -> None:
        # Only the lock owner may write notification state. Never load a
        # previous notification as an authority for authentication.
        if self._storage is None or self._lock_fd is None or self._directory_fd is None:
            raise TokenManagerError("Token storage is not owned.")
        _verify_lock_identity(self._directory_fd, self._lock_fd)
        try:
            self._storage.save_auth_status(self._status)
        except Exception:
            self._status_write_failed = True
        else:
            self._status_write_failed = False
        # A failed notice remains an independent error; avoid a per-second
        # retry storm. The next regular state publication will retry it.
        self._expiry_notice_pending = False

    def _release_resources(self) -> bool:
        # Drop references before closing; the borrowed root stays open.
        # Closing the sole lock FD releases flock (no unlink or replacement).
        self._storage = None
        lock_fd, self._lock_fd = self._lock_fd, None
        directory_fd, self._directory_fd = self._directory_fd, None
        ok = True
        if lock_fd is not None:
            ok = _close_once(lock_fd) and ok
        if directory_fd is not None:
            ok = _close_once(directory_fd) and ok
        return ok

    def _mono(self) -> float:
        try:
            value = self._monotonic()
            if (type(value) not in (int, float) or not math.isfinite(value)
                    or value < 0 or (self._last_monotonic is not None
                    and value < self._last_monotonic)):
                raise ValueError
            self._last_monotonic = float(value)
            return float(value)
        except Exception:
            raise TokenManagerError("Invalid monotonic clock.") from None

    def _clear_applied(self) -> None:
        self._applied_token = None
        self._validation_started = self._usable_until = None
        self._wall_usable_until = None
        self._token_expiry_mono = None

    def _active_valid(self) -> bool:
        if (self._applied_token is None or self._lock_fd is None
                or self._validation_started is None or self._usable_until is None
                or self._wall_usable_until is None):
            return False
        try:
            return (self._timestamp() < self._wall_usable_until
                    and self._mono() < self._usable_until)
        except TokenManagerError:
            return False

    def _ensure_owned(self) -> None:
        if self._storage is None or self._lock_fd is None or self._directory_fd is None:
            raise TokenManagerError("Token storage is not owned.")
        _verify_lock_identity(self._directory_fd, self._lock_fd)

    def _notify(self, state: AuthState, *, code: AuthErrorCode | None = None,
                operation: OperationState = OperationState.IDLE,
                persistence: PersistenceState | None = None,
                reauth: bool = False, allow_old: bool = False) -> AuthStatus:
        self._ensure_owned()
        active = allow_old and not reauth and self._active_valid()
        if not active:
            self._clear_applied()
        token = self._applied_token if active else (self._pending_token or self._saved_token)
        if persistence is None:
            persistence = self._status.persistence_state
        try:
            stamp = self._timestamp()
        except TokenManagerError:
            self._clear_applied()
            active = False
            state = AuthState.BLOCKED
            operation = OperationState.IDLE
            code = AuthErrorCode.INTERNAL_ERROR
            stamp = self._status.updated_at
        if active and state is not AuthState.AUTHENTICATED:
            state = AuthState.DEGRADED
        elif not active and state is AuthState.AUTHENTICATED:
            state = AuthState.DEGRADED
        self._status = replace(self._status, state=state, operation_state=operation,
            persistence_state=persistence,
            persistence_pending=self._pending_token is not None or self._delete_pending,
            authenticated=active, reauthentication_required=reauth, error_code=code,
            user_id=token.user_id if token else None, login=token.login if token else None,
            display_name=None, generation=token.generation if token else None,
            validated_at=token.validated_at if token else None,
            expires_at=(self._wall_usable_until if active else token.expires_at if token else None),
            updated_at=stamp)
        self._publish_status()
        return self.get_status()

    def _lose_ownership(self, exc: Exception) -> AuthStatus:
        self._release_resources()
        # A received, not-yet-durable rotation is never silently discarded.
        # After loss of ownership this instance is fenced; R5 recovery is needed.
        retained = self._rotation_pending
        self._rotation_fenced = retained
        self._ownership_fenced = True
        self._delete_pending = False
        self._unsent_marker = None
        self._unsent_revoke_marker = None
        self._saved_token = None
        if not retained:
            self._pending_token = None
        self._clear_applied()
        self._maintenance_wake.set()
        ownership, code = _ownership_error(exc)
        self._status = replace(self._status, state=AuthState.BLOCKED,
            operation_state=OperationState.IDLE, ownership_state=ownership,
            authenticated=False, persistence_state=(PersistenceState.UNCERTAIN if retained
                                                     else PersistenceState.NOT_APPLICABLE),
            persistence_pending=retained, reauthentication_required=False, error_code=code,
            user_id=None, login=None, display_name=None, generation=None,
            validated_at=None, expires_at=None)
        return self.get_status()

    def _storage_code(self, exc: Exception) -> AuthErrorCode:
        if isinstance(exc, AuthSchemaUnsupportedError):
            return AuthErrorCode.SCHEMA_UNSUPPORTED
        if isinstance(exc, AuthSchemaInvalidError):
            return AuthErrorCode.STORAGE_INVALID
        return _ownership_error(exc)[1]

    def _load(self) -> bool:
        self._ensure_owned()
        try:
            token = self._storage.load_stored_token()
            if token is not None:
                encode_stored_token(token)  # validate injected storage too
        except Exception as exc:
            self._load_failed = True
            self._notify(AuthState.BLOCKED, code=self._storage_code(exc),
                         persistence=PersistenceState.NOT_APPLICABLE)
            return False
        self._load_failed = False
        self._saved_token = token
        if token is None:
            self._notify(AuthState.UNAUTHENTICATED, persistence=PersistenceState.NOT_APPLICABLE)
            return False
        self._status = replace(self._status, persistence_state=PersistenceState.SYNCED)
        return True

    def _gate(self, token: StoredToken) -> bool:
        # Persisted stop/uncertainty markers outrank any past validation.
        if token.disconnect_state is not DisconnectState.NONE:
            self._disconnect_recovery_status(token)
        elif token.refresh_state is not RefreshState.IDLE:
            self._notify(AuthState.REAUTHENTICATION_REQUIRED,
                         code=AuthErrorCode.REFRESH_UNCERTAIN, reauth=True)
        elif token.client_id != self._oauth.client_id:
            self._notify(AuthState.REAUTHENTICATION_REQUIRED,
                         code=AuthErrorCode.CLIENT_MISMATCH, reauth=True)
        elif token.validation_state is ValidationState.REJECTED:
            self._rejection_status(token.rejection_reason)
        else:
            return True
        return False

    def _rejection_status(self, reason: RejectionReason,
                          *, persistence: PersistenceState | None = None,
                          code: AuthErrorCode | None = None) -> AuthStatus:
        # An invalid access token alone may be recoverable by R4-D refresh.
        refresh_candidate = reason is RejectionReason.ACCESS_TOKEN_INVALID
        return self._notify(AuthState.DEGRADED if refresh_candidate else AuthState.REAUTHENTICATION_REQUIRED,
            code=code or AuthErrorCode(reason.value), reauth=not refresh_candidate,
            persistence=persistence)

    def _persist(self, token: StoredToken) -> AuthErrorCode | None:
        self._ensure_owned()
        if self._delete_pending:
            raise TokenManagerError("Deletion confirmation is pending.")
        self._pending_token = token
        self._status = replace(self._status, persistence_state=PersistenceState.PENDING,
                               persistence_pending=True)
        try:
            self._storage.save_stored_token(token)
        except asyncio.CancelledError:
            self._status = replace(self._status, persistence_state=PersistenceState.UNCERTAIN)
            raise
        except Exception as exc:
            code = self._storage_code(exc)
            persistence = (PersistenceState.UNCERTAIN if code is AuthErrorCode.STORAGE_UNCERTAIN
                           else PersistenceState.FAILED if code in (
                               AuthErrorCode.STORAGE_UNSAFE, AuthErrorCode.STORAGE_INVALID,
                               AuthErrorCode.SCHEMA_UNSUPPORTED, AuthErrorCode.INTERNAL_ERROR)
                           else PersistenceState.PENDING)
            self._status = replace(self._status, persistence_state=persistence, persistence_pending=True)
            return code
        self._saved_token = token
        self._pending_token = None
        self._rotation_pending = False
        self._authorization_pending = False
        self._status = replace(self._status, persistence_state=PersistenceState.SYNCED,
                               persistence_pending=False)
        return None

    def _reject(self, token: StoredToken, reason: RejectionReason) -> AuthStatus:
        self._clear_applied()
        rejected = replace(token, validation_state=ValidationState.REJECTED,
                           rejection_reason=reason, updated_at=self._timestamp())
        self._notify(AuthState.DEGRADED, operation=OperationState.PERSISTING,
                     code=AuthErrorCode(reason.value))
        if self._status.state is AuthState.BLOCKED:
            return self.get_status()
        code = self._persist(rejected)
        if code is AuthErrorCode.STORAGE_UNSAFE:
            return self._notify(AuthState.BLOCKED, code=code,
                                reauth=reason is not RejectionReason.ACCESS_TOKEN_INVALID)
        return self._rejection_status(reason, code=code)

    async def _validate_saved(self) -> AuthStatus:
        self._ensure_owned()
        if (self._pending_token is not None or self._unsent_marker is not None
                or self._delete_pending or self._shutdown_requested):
            # Explicit validation must never displace a pending write or marker.
            return self.get_status()
        if self._load_failed and not self._load():
            return self.get_status()
        token = self._saved_token
        if token is None or not self._gate(token):
            return self.get_status()
        self._notify(AuthState.UNVERIFIED, operation=OperationState.VALIDATING, allow_old=True)
        self._ensure_owned()
        if self._status.state is AuthState.BLOCKED:
            return self.get_status()
        started_wall = self._timestamp()
        if started_wall < token.issued_at:
            return self._notify(AuthState.BLOCKED, code=AuthErrorCode.INTERNAL_ERROR)
        started = self._mono()
        try:
            result = await self._oauth.validate_token(token.access_token)
        except OAuthInvalidToken:
            return self._reject(token, RejectionReason.ACCESS_TOKEN_INVALID)
        except OAuthMissingScope:
            return self._reject(token, RejectionReason.SCOPE_MISSING)
        except OAuthClientMismatch:
            return self._reject(token, RejectionReason.CLIENT_MISMATCH)
        except OAuthCommunicationError:
            return self._notify(AuthState.DEGRADED, code=AuthErrorCode.NETWORK_ERROR, allow_old=True)
        except OAuthResponseError:
            return self._notify(AuthState.DEGRADED, code=AuthErrorCode.OAUTH_RESPONSE_ERROR, allow_old=True)
        self._ensure_owned()
        # Reject malformed adapter results before using their values in status.
        if (type(result) is not TokenValidation or type(result.client_id) is not str
                or type(result.user_id) is not str or type(result.login) is not str
                or type(result.scopes) is not tuple
                or any(type(scope) is not str for scope in result.scopes)
                or type(result.expires_in) is not int or result.expires_in < 0
                or result.expires_in > _MAX_TIMESTAMP - started_wall):
            return self._notify(AuthState.DEGRADED, code=AuthErrorCode.OAUTH_RESPONSE_ERROR, allow_old=True)
        try:
            for value in (result.client_id, result.user_id, result.login, *result.scopes):
                _require_string(value)
        except AuthSchemaInvalidError:
            return self._notify(AuthState.DEGRADED, code=AuthErrorCode.OAUTH_RESPONSE_ERROR, allow_old=True)
        if result.client_id != token.client_id or result.client_id != self._oauth.client_id:
            return self._reject(token, RejectionReason.CLIENT_MISMATCH)
        if token.expected_user_id is not None and result.user_id != token.expected_user_id:
            return self._reject(token, RejectionReason.USER_MISMATCH)
        if not all(scope in result.scopes for scope in TWITCH_SCOPES):
            return self._reject(token, RejectionReason.SCOPE_MISSING)
        expires = started_wall + result.expires_in
        deadline = started + min(result.expires_in, _VALIDATION_LIMIT)
        now = self._timestamp()
        if now < token.issued_at or now < started_wall:
            return self._notify(AuthState.BLOCKED, code=AuthErrorCode.INTERNAL_ERROR)
        if result.expires_in == 0 or expires <= now or self._mono() >= deadline:
            return self._reject(token, RejectionReason.ACCESS_TOKEN_INVALID)
        if expires <= token.issued_at:
            return self._notify(AuthState.BLOCKED, code=AuthErrorCode.INTERNAL_ERROR)
        verified = replace(token, expected_user_id=result.user_id, user_id=result.user_id,
            login=result.login, scopes=result.scopes, expires_at=expires, validated_at=now,
            updated_at=now, validation_state=ValidationState.VERIFIED, rejection_reason=None)
        try:
            encode_stored_token(verified)
        except (AuthSchemaInvalidError, AuthSchemaUnsupportedError):
            return self._notify(AuthState.DEGRADED, code=AuthErrorCode.OAUTH_RESPONSE_ERROR, allow_old=True)
        # The same access token may now have a shorter confirmed lifetime.
        # Never extend the old applied snapshot while its replacement is pending.
        if (self._applied_token is not None
                and self._applied_token.access_token == token.access_token):
            self._usable_until = min(self._usable_until, deadline)
            self._wall_usable_until = min(self._wall_usable_until, expires)
            self._token_expiry_mono = min(self._token_expiry_mono, started + result.expires_in)
        self._notify(AuthState.UNVERIFIED, operation=OperationState.PERSISTING, allow_old=True)
        if self._status.state is AuthState.BLOCKED:
            return self.get_status()
        code = self._persist(verified)
        if code is not None:
            unsafe = code in (AuthErrorCode.STORAGE_UNSAFE, AuthErrorCode.STORAGE_INVALID,
                              AuthErrorCode.SCHEMA_UNSUPPORTED, AuthErrorCode.INTERNAL_ERROR)
            return self._notify(AuthState.BLOCKED if unsafe else AuthState.DEGRADED,
                                code=code, allow_old=not unsafe)
        # Apply only the saved, current, verified access token; never pass refresh.
        self._notify(AuthState.UNVERIFIED, operation=OperationState.APPLYING)
        self._ensure_owned()
        if self._status.state is AuthState.BLOCKED:
            return self.get_status()
        if self._timestamp() >= expires or self._mono() >= deadline:
            return self._notify(AuthState.DEGRADED, code=AuthErrorCode.ACCESS_TOKEN_INVALID)
        try:
            await self._apply_access_token(verified.access_token)
        except Exception:
            return self._notify(AuthState.DEGRADED, code=AuthErrorCode.TOKEN_APPLY_FAILED)
        self._ensure_owned()
        if self._timestamp() >= expires or self._mono() >= deadline:
            return self._notify(AuthState.DEGRADED, code=AuthErrorCode.ACCESS_TOKEN_INVALID)
        self._applied_token = verified
        self._validation_started, self._usable_until = started, deadline
        self._wall_usable_until = expires
        self._token_expiry_mono = started + result.expires_in
        self._needs_validation = False
        return self._notify(AuthState.AUTHENTICATED, allow_old=True)

    async def _run_validation(self, *, startup: bool = False) -> AuthStatus:
        try:
            if startup and not self._load():
                return self.get_status()
            result = await self._validate_saved()
            self._needs_validation = (not result.authenticated or result.error_code is not None
                                      and result.error_code is not AuthErrorCode.STATUS_WRITE_FAILED)
            return result
        except asyncio.CancelledError:
            # Do not claim successful application after a cancelled await.
            try:
                self._notify(AuthState.DEGRADED, code=AuthErrorCode.AUTHORIZATION_CANCELLED)
            except Exception as exc:
                self._lose_ownership(exc)
            if startup and self._lock_fd is not None:
                had_pending = self._pending_token is not None
                released = self._release_resources()
                self._saved_token = self._pending_token = None
                self._clear_applied()
                self._status = replace(self._status,
                    state=AuthState.DEGRADED if released else AuthState.BLOCKED,
                    operation_state=OperationState.IDLE, authenticated=False,
                    ownership_state=(OwnershipState.RELEASED if released else OwnershipState.ERROR),
                    persistence_state=PersistenceState.NOT_APPLICABLE, persistence_pending=False,
                    error_code=(AuthErrorCode.SHUTDOWN_INCOMPLETE if had_pending or not released
                                else AuthErrorCode.AUTHORIZATION_CANCELLED))
            raise
        except Exception as exc:
            # Ownership verification failures cannot be published to shared storage.
            try:
                self._ensure_owned()
            except Exception as lost:
                return self._lose_ownership(lost)
            try:
                return self._notify(AuthState.BLOCKED, code=self._storage_code(exc))
            except Exception as lost:
                return self._lose_ownership(lost)

    async def start(self) -> AuthStatus:
        return await self._start(validate_saved=True)

    async def start_for_local_disconnect(self) -> AuthStatus:
        """Load and own the saved pair for explicit local deletion, without OAuth."""
        return await self._start(validate_saved=False)

    async def _start(self, *, validate_saved: bool) -> AuthStatus:
        self._bind_loop()
        async with self._operation_lock:
            if self._stopped or self._ownership_fenced or self._rotation_fenced:
                raise TokenManagerError("Token manager cannot be restarted.")
            if self._lock_fd is not None:
                try:
                    self._ensure_owned()
                except Exception as exc:
                    return self._lose_ownership(exc)
                return self.get_status()
            stamp = self._timestamp()
            self._status_write_failed = False
            self._status = replace(self._status, state=AuthState.UNINITIALIZED,
                operation_state=OperationState.INITIALIZING,
                ownership_state=OwnershipState.NOT_ACQUIRED,
                updated_at=stamp, error_code=None)
            try:
                directory_fd = open_public_token_directory_at(self._root_fd, create=True)
                if directory_fd is None:
                    raise SecureStorageReadError("Token storage directory is missing.")
                self._directory_fd = directory_fd
                self._lock_fd = _acquire_token_lock_at(directory_fd)
                self._storage = self._storage_factory(directory_fd)
                self._status = replace(self._status, ownership_state=OwnershipState.OWNED)
            except BaseException as exc:
                released = self._release_resources()
                if isinstance(exc, Exception):
                    ownership, code = _ownership_error(exc)
                    if not released and ownership is OwnershipState.BUSY:
                        ownership, code = OwnershipState.ERROR, AuthErrorCode.LOCK_ERROR
                else:
                    ownership, code = OwnershipState.ERROR, AuthErrorCode.INTERNAL_ERROR
                self._status = replace(self._status, state=AuthState.BLOCKED,
                    operation_state=OperationState.IDLE, ownership_state=ownership,
                    error_code=code)
                if not isinstance(exc, Exception):
                    raise
                return self.get_status()
            if not validate_saved:
                if self._load():
                    self._notify(AuthState.UNVERIFIED)
                return self.get_status()
            result = await self._run_validation(startup=True)
            self._schedule_after(result)
            return self.get_status()

    async def validate(self) -> AuthStatus:
        """Explicitly validate the owned saved token, without refreshing it."""
        self._bind_loop()
        epoch = self._authorization_epoch
        async with self._operation_lock:
            if self._stopped or self._lock_fd is None:
                raise TokenManagerError("Token storage is not owned.")
            if (epoch != self._authorization_epoch
                    or self._pending_token is not None or self._unsent_marker is not None
                    or self._delete_pending or self._shutdown_requested):
                return self.get_status()
            result = await self._run_validation()
            self._schedule_after(result)
            return self.get_status()

    def _write_result(self, code: AuthErrorCode, *, allow_old: bool = True) -> AuthStatus:
        unsafe = self._status.persistence_state is PersistenceState.FAILED
        return self._notify(AuthState.BLOCKED if unsafe else AuthState.DEGRADED,
                            code=code, allow_old=allow_old and not unsafe)

    async def _retry_saved_candidate(self) -> AuthStatus:
        self._ensure_owned()
        token = self._pending_token
        if token is None:
            return self.get_status()
        # Persist precisely the retained model. No OAuth or application here.
        disconnecting = token.disconnect_state is not DisconnectState.NONE
        reauth = (not disconnecting and
                  (token.refresh_state is RefreshState.UNCERTAIN
                   or (token.validation_state is ValidationState.REJECTED
                       and token.rejection_reason is not RejectionReason.ACCESS_TOKEN_INVALID)))
        old_allowed = (not self._shutdown_requested and not reauth
                       and token.validation_state is not ValidationState.REJECTED
                       and token.disconnect_state is DisconnectState.NONE)
        self._notify(AuthState.REAUTHENTICATION_REQUIRED if reauth else AuthState.UNVERIFIED,
                     operation=OperationState.PERSISTING, allow_old=old_allowed, reauth=reauth)
        if self._status.state is AuthState.BLOCKED:
            return self.get_status()
        code = self._persist(token)
        if code is not None:
            if disconnecting or self._status.persistence_state is PersistenceState.FAILED:
                return self._notify(AuthState.BLOCKED, code=code, reauth=reauth)
            if token.refresh_state is RefreshState.UNCERTAIN:
                return self._notify(AuthState.REAUTHENTICATION_REQUIRED, code=code, reauth=True)
            if token.validation_state is ValidationState.REJECTED:
                return self._rejection_status(token.rejection_reason, code=code)
            return self._write_result(code, allow_old=old_allowed)
        if token.disconnect_state is not DisconnectState.NONE:
            # A saved disconnect marker is not permission to send or delete.
            # Explicit recovery or disconnect must select the next operation.
            self._unsent_marker = None
            return self._disconnect_recovery_status(token)
        if token.refresh_state is RefreshState.UNCERTAIN:
            return self._notify(AuthState.REAUTHENTICATION_REQUIRED,
                                code=AuthErrorCode.REFRESH_UNCERTAIN, reauth=True)
        if token.validation_state is ValidationState.REJECTED and self._unsent_marker is None:
            return self._rejection_status(token.rejection_reason)
        # A retry never applies from an old validation result. A later,
        # separately scheduled/explicit validation checks current lifetime.
        self._needs_validation = self._unsent_marker is None
        return self._notify(AuthState.UNVERIFIED, allow_old=old_allowed)

    def _can_refresh(self, token: StoredToken) -> bool:
        return (token.disconnect_state is DisconnectState.NONE
                and token.client_id == self._oauth.client_id
                and token.expected_user_id is not None
                and (token.validation_state is ValidationState.VERIFIED
                     or (token.validation_state is ValidationState.REJECTED
                         and token.rejection_reason is RejectionReason.ACCESS_TOKEN_INVALID)))

    def _mark_refresh_failure(self, marker: StoredToken, *, invalid: bool) -> AuthStatus:
        self._clear_applied()
        self._unsent_marker = None
        if invalid:
            candidate = replace(marker, refresh_state=RefreshState.IDLE,
                                validation_state=ValidationState.REJECTED,
                                rejection_reason=RejectionReason.REFRESH_TOKEN_INVALID)
            primary = AuthErrorCode.REFRESH_TOKEN_INVALID
        else:
            candidate = replace(marker, refresh_state=RefreshState.UNCERTAIN)
            primary = AuthErrorCode.REFRESH_UNCERTAIN
        # If this write fails, the already durable IN_PROGRESS marker is
        # sufficient to prohibit replay after a crash.
        # Publish the replay prohibition in memory even if the marker write
        # is cancelled. The previously durable marker remains conservative.
        self._notify(AuthState.REAUTHENTICATION_REQUIRED, code=primary, reauth=True)
        code = self._persist(candidate)
        return self._notify(AuthState.BLOCKED if self._status.persistence_state is PersistenceState.FAILED
                            else AuthState.REAUTHENTICATION_REQUIRED,
                            code=code or primary, reauth=True)

    async def _refresh_saved(self) -> AuthStatus:
        self._ensure_owned()
        if (self._pending_token is not None or self._delete_pending
                or self._load_failed or self._shutdown_requested):
            return self.get_status()
        token = self._saved_token
        if token is None or self._status.state is AuthState.BLOCKED:
            return self.get_status()
        if not self._can_refresh(token):
            if token.refresh_state is not RefreshState.IDLE:
                return self._notify(AuthState.REAUTHENTICATION_REQUIRED,
                                    code=AuthErrorCode.REFRESH_UNCERTAIN, reauth=True)
            return self.get_status()
        if token.generation >= _MAX_TIMESTAMP:
            return self._notify(AuthState.BLOCKED, code=AuthErrorCode.INTERNAL_ERROR)
        if token.refresh_state is RefreshState.IDLE:
            stamp = self._timestamp()
            self._mono()
            if stamp < token.issued_at:
                return self._notify(AuthState.BLOCKED, code=AuthErrorCode.INTERNAL_ERROR)
            marker = replace(token, refresh_state=RefreshState.IN_PROGRESS, updated_at=stamp)
            self._notify(AuthState.UNVERIFIED, operation=OperationState.PERSISTING, allow_old=True)
            if self._status.state is AuthState.BLOCKED:
                return self.get_status()
            self._unsent_marker = marker
            code = self._persist(marker)
            if code is not None:
                return self._write_result(code)
        elif token.refresh_state is RefreshState.IN_PROGRESS and token is self._unsent_marker:
            marker = token
        else:
            return self._notify(AuthState.REAUTHENTICATION_REQUIRED,
                                code=AuthErrorCode.REFRESH_UNCERTAIN, reauth=True)
        self._notify(AuthState.UNVERIFIED, operation=OperationState.REFRESHING, allow_old=True)
        if self._status.state is AuthState.BLOCKED:
            return self.get_status()
        self._ensure_owned()
        issued = self._timestamp()
        started = self._mono()
        if issued < marker.issued_at:
            return self._notify(AuthState.BLOCKED, code=AuthErrorCode.INTERNAL_ERROR)
        # This is the only send site. Consume the unsent capability before
        # crossing the await, even if cancellation happens before HTTP I/O.
        self._unsent_marker = None
        self._refresh_not_before = started + _VALIDATION_RETRY_MIN
        try:
            result = await self._oauth.refresh_token(marker.refresh_token)
        except asyncio.CancelledError:
            try:
                self._mark_refresh_failure(marker, invalid=False)
            except Exception as exc:
                self._lose_ownership(exc)
            raise
        except OAuthInvalidToken:
            return self._mark_refresh_failure(marker, invalid=True)
        except Exception:
            return self._mark_refresh_failure(marker, invalid=False)
        # Never fabricate timestamps, expiry, or a missing refresh token.
        # Capture a schema-valid rotated pair before any further I/O or clock
        # read, so that a write failure cannot lose it or resend the old pair.
        try:
            if (type(result) is not OAuthTokens or type(result.expires_in) is not int
                    or not 0 < result.expires_in <= _MAX_TIMESTAMP - issued):
                raise AuthSchemaInvalidError("Invalid refresh result.")
            _require_string(result.access_token)
            _require_string(result.refresh_token)
            candidate = replace(marker, generation=marker.generation + 1,
                access_token=result.access_token, refresh_token=result.refresh_token,
                issued_at=issued, expires_at=issued + result.expires_in, updated_at=issued,
                validation_state=ValidationState.PENDING, refresh_state=RefreshState.IDLE,
                user_id=None, login=None, scopes=(), validated_at=None, rejection_reason=None)
            encode_stored_token(candidate)
        except (AuthSchemaInvalidError, AuthSchemaUnsupportedError, AttributeError, TypeError):
            return self._mark_refresh_failure(marker, invalid=False)
        self._rotation_pending = True
        self._pending_token = candidate
        self._needs_validation = True
        self._status = replace(self._status, persistence_state=PersistenceState.PENDING,
                               persistence_pending=True)
        code = self._persist(candidate)
        if code is not None:
            return self._write_result(code)
        # A fresh pair is durable as PENDING before validation is attempted.
        return await self._validate_saved()

    async def _run_update(self, action: Callable[[], Awaitable[AuthStatus]]) -> AuthStatus:
        try:
            return await action()
        except asyncio.CancelledError:
            try:
                if self._delete_pending:
                    self._notify(AuthState.BLOCKED, code=AuthErrorCode.STORAGE_UNCERTAIN,
                                 persistence=PersistenceState.UNCERTAIN)
                elif (self._pending_token is not None and
                      self._pending_token.disconnect_state is not DisconnectState.NONE):
                    self._notify(AuthState.BLOCKED, code=AuthErrorCode.STORAGE_UNCERTAIN,
                                 persistence=PersistenceState.UNCERTAIN)
                elif (self._saved_token is not None and
                      self._saved_token.disconnect_state is not DisconnectState.NONE):
                    self._disconnect_recovery_status(self._saved_token)
                elif not self._status.reauthentication_required:
                    self._notify(AuthState.DEGRADED, code=AuthErrorCode.AUTHORIZATION_CANCELLED)
            except Exception as exc:
                self._lose_ownership(exc)
            raise
        except Exception as exc:
            try:
                self._ensure_owned()
            except Exception as lost:
                return self._lose_ownership(lost)
            try:
                return self._notify(AuthState.BLOCKED, code=self._storage_code(exc))
            except Exception as lost:
                return self._lose_ownership(lost)

    def _require_running(self) -> None:
        if self._stopped or self._lock_fd is None:
            raise TokenManagerError("Token storage is not owned.")

    async def refresh(self) -> AuthStatus:
        """Explicit single refresh attempt. Coalesce overlapping generations."""
        self._bind_loop()
        requested = self._saved_token.generation if self._saved_token is not None else None
        epoch = self._authorization_epoch
        async with self._operation_lock:
            self._require_running()
            current = self._saved_token.generation if self._saved_token is not None else None
            if (epoch != self._authorization_epoch or requested != current
                    or self._pending_token is not None
                    or self._delete_pending or self._shutdown_requested):
                return self.get_status()
            result = await self._run_update(self._refresh_saved)
            self._schedule_after(result)
            return self.get_status()

    def _authorization_failure(self, code: AuthErrorCode) -> AuthStatus:
        # An explicit attempt never implicitly reapplies the previous pair.
        # Keep its durable record intact if no new schema-valid pair arrived.
        reauth = self._saved_token is not None
        return self._notify(AuthState.REAUTHENTICATION_REQUIRED if reauth
                            else AuthState.DEGRADED, code=code, reauth=reauth)

    def _cancel_authorization(self) -> None:
        try:
            self._authorization_failure(AuthErrorCode.AUTHORIZATION_CANCELLED)
        except Exception as exc:
            self._lose_ownership(exc)

    async def _authorize_owned(
        self, on_prompt: Callable[[AuthorizationPrompt], None],
    ) -> AuthStatus:
        self._ensure_owned()
        if (self._pending_token is not None or self._delete_pending
                or self._unsent_marker is not None or self._load_failed
                or self._shutdown_requested or self._ownership_fenced
                or self._status.state is AuthState.BLOCKED):
            return self.get_status()
        previous = self._saved_token
        if previous is not None:
            if previous.disconnect_state is not DisconnectState.NONE:
                return self._disconnect_recovery_status(previous)
            if previous.client_id != self._oauth.client_id:
                return self._notify(AuthState.REAUTHENTICATION_REQUIRED,
                                    code=AuthErrorCode.CLIENT_MISMATCH, reauth=True)
        # Validate the client identifier and time source before any request.
        client_id = self._oauth.client_id
        _require_string(client_id)
        self._timestamp()
        self._mono()
        self._clear_applied()
        self._notify(AuthState.UNVERIFIED, operation=OperationState.AUTHORIZING,
                     reauth=previous is not None)
        if self._status.state is AuthState.BLOCKED:
            return self.get_status()
        try:
            self._ensure_owned()
            authorization = await self._oauth.request_device_code()
            self._ensure_owned()
            if (type(authorization) is not DeviceAuthorization
                    or type(authorization.expires_at) not in (int, float)
                    or not math.isfinite(authorization.expires_at)
                    or type(authorization.interval) is not int
                    or authorization.interval <= 0):
                raise OAuthResponseError("Invalid device authorization.")
            _require_string(authorization.device_code)
            _require_string(authorization.user_code)
            _validate_verification_uri(authorization.verification_uri)
            # Do not allow a faulty adapter to substitute the private code for
            # the user code. Do not forward arbitrary query parameters either.
            if authorization.device_code in authorization.user_code:
                raise OAuthResponseError("Invalid user code.")
            remaining = authorization.expires_at - self._mono()
            if remaining < 1:
                raise OAuthDeviceCodeExpired("Device authorization expired.")
            prompt = AuthorizationPrompt("https://www.twitch.tv/activate",
                                         authorization.user_code, int(remaining))
        except asyncio.CancelledError:
            self._cancel_authorization()
            raise asyncio.CancelledError from None
        except OAuthAuthorizationDenied:
            return self._authorization_failure(AuthErrorCode.AUTHORIZATION_DENIED)
        except OAuthDeviceCodeExpired:
            return self._authorization_failure(AuthErrorCode.AUTHORIZATION_EXPIRED)
        except OAuthCommunicationError:
            return self._authorization_failure(AuthErrorCode.NETWORK_ERROR)
        except (OAuthResponseError, AuthSchemaInvalidError, OverflowError):
            return self._authorization_failure(AuthErrorCode.OAUTH_RESPONSE_ERROR)
        # The trusted callback is synchronous and must not call back into this
        # manager. No DeviceAuthorization object or private device code escapes.
        try:
            returned = on_prompt(prompt)
            if inspect.isawaitable(returned):
                if inspect.iscoroutine(returned):
                    returned.close()
                raise TokenManagerError("Authorization prompt callback must be synchronous.")
        except asyncio.CancelledError:
            self._cancel_authorization()
            raise asyncio.CancelledError from None
        except Exception:
            return self._authorization_failure(AuthErrorCode.INTERNAL_ERROR)
        self._ensure_owned()
        if authorization.expires_at - self._mono() <= 0:
            return self._authorization_failure(AuthErrorCode.AUTHORIZATION_EXPIRED)
        # Capture a conservative pre-poll issuance timestamp so receipt can be
        # retained before any post-response clock read or ownership check.
        issued = self._timestamp()
        try:
            result = await self._oauth.wait_for_authorization(authorization)
        except asyncio.CancelledError:
            self._cancel_authorization()
            raise asyncio.CancelledError from None
        except OAuthAuthorizationDenied:
            return self._authorization_failure(AuthErrorCode.AUTHORIZATION_DENIED)
        except OAuthDeviceCodeExpired:
            return self._authorization_failure(AuthErrorCode.AUTHORIZATION_EXPIRED)
        except OAuthCommunicationError:
            return self._authorization_failure(AuthErrorCode.NETWORK_ERROR)
        except OAuthResponseError:
            return self._authorization_failure(AuthErrorCode.OAUTH_RESPONSE_ERROR)
        # Protect a new schema-valid pair exactly as in R4 rotation, before
        # another await, clock read, notification, or ownership recheck.
        try:
            if (type(result) is not OAuthTokens or type(result.expires_in) is not int
                    or not 0 < result.expires_in <= _MAX_TIMESTAMP - issued):
                raise AuthSchemaInvalidError("Invalid authorization result.")
            candidate = StoredToken(
                schema_version=TOKEN_SCHEMA_VERSION, auth_method=TOKEN_AUTH_METHOD, client_id=client_id,
                generation=1, expected_user_id=(previous.expected_user_id if previous else None),
                user_id=None, login=None, access_token=result.access_token,
                refresh_token=result.refresh_token, token_type=TOKEN_TYPE, scopes=(),
                issued_at=issued, expires_at=issued + result.expires_in,
                validated_at=None, updated_at=issued, validation_state=ValidationState.PENDING,
                refresh_state=RefreshState.IDLE, disconnect_state=DisconnectState.NONE,
                rejection_reason=None,
            )
            encode_stored_token(candidate)
        except (AuthSchemaInvalidError, AuthSchemaUnsupportedError, AttributeError, TypeError):
            return self._authorization_failure(AuthErrorCode.OAUTH_RESPONSE_ERROR)
        self._rotation_pending = True
        self._pending_token = candidate
        self._needs_validation = True
        self._authorization_pending = True
        self._status = replace(self._status, operation_state=OperationState.PERSISTING,
                               persistence_state=PersistenceState.PENDING,
                               persistence_pending=True, reauthentication_required=False)
        code = self._persist(candidate)
        if code is not None:
            return self._write_result(code, allow_old=False)
        return await self._validate_saved()

    async def authorize(self, on_prompt: Callable[[AuthorizationPrompt], None]) -> AuthStatus:
        """Explicit Device Code authorization, with a pinned account if known.

        The caller owns the task and obtains user intent. The synchronous
        callback receives only transient user-facing instructions, must return
        promptly, and must not log or persist them. Cancel and await this task
        before requesting shutdown. No automatic reauthorization or replay.
        Concurrent requests are coalesced across authorization attempts.
        """
        self._bind_loop()
        if not callable(on_prompt) or inspect.iscoroutinefunction(on_prompt):
            raise TokenManagerError("Invalid authorization prompt callback.")
        epoch = self._authorization_epoch
        async with self._operation_lock:
            self._require_running()
            if epoch != self._authorization_epoch:
                return self.get_status()
            self._authorization_epoch += 1
            try:
                result = await self._run_update(lambda: self._authorize_owned(on_prompt))
                self._schedule_after(result)
                return self.get_status()
            finally:
                self._authorization_epoch += 1

    async def disconnect_local(self, *, confirm: bool = False) -> AuthStatus:
        """Explicit local-only disconnect, including abandonment of remote outcome.

        Caller must obtain consent for permanent local credential deletion,
        including when remote revocation is unresolved. No OAuth request is
        issued; success makes no assertion about Twitch-side revocation.
        """
        return await self._disconnect(confirm=confirm, remote=False)

    async def revoke_and_disconnect(self, *, confirm: bool = False) -> AuthStatus:
        """Revoke the saved Access Token once, then disconnect locally.

        Caller must obtain consent. This is not full app unlinking, nor a
        guarantee that every Refresh Token or previous Access Token is revoked.
        Only this live owner may resume a marker known never to have been
        sent. Persisted remote markers loaded after restart are never replayed.
        """
        return await self._disconnect(confirm=confirm, remote=True)

    async def _disconnect(self, *, confirm: bool, remote: bool) -> AuthStatus:
        self._bind_loop()
        if confirm is not True:
            raise TokenManagerError("Explicit disconnect confirmation is required.")
        epoch = self._authorization_epoch
        async with self._operation_lock:
            self._require_running()
            if epoch != self._authorization_epoch:
                return self.get_status()
            # Do not let queued operations for another authorization series
            # act on a subsequently authorized account (including generation 1).
            self._authorization_epoch += 1
            try:
                result = await self._run_update(lambda: self._disconnect_owned(remote=remote))
                self._schedule_after(result)
                return self.get_status()
            except asyncio.CancelledError:
                raise asyncio.CancelledError from None
            finally:
                self._authorization_epoch += 1

    async def _disconnect_owned(self, *, remote: bool) -> AuthStatus:
        self._ensure_owned()
        # Never discard a received pair or replace an unresolved save with a
        # disconnect marker. Corrupt/unsupported/unreadable files are preserved.
        if self._pending_token is not None or self._load_failed:
            return self.get_status()
        if self._delete_pending:
            return self.get_status() if remote else await self._confirm_local_deletion()
        token = self._saved_token
        if self._shutdown_requested or token is None:
            return self.get_status()
        if remote:
            if (token.disconnect_state is not DisconnectState.NONE
                    and token is not self._unsent_revoke_marker):
                return self._disconnect_recovery_status(token)
            if token.client_id != self._oauth.client_id:
                return self._notify(AuthState.REAUTHENTICATION_REQUIRED,
                                    code=AuthErrorCode.CLIENT_MISMATCH, reauth=True)
        # A durable local marker is already sufficient for explicit deletion.
        if not remote and token.disconnect_state is DisconnectState.LOCAL_PENDING:
            return await self._confirm_local_deletion()
        self._clear_applied()
        self._unsent_marker = None
        if remote and token is self._unsent_revoke_marker:
            # Explicit continuation after a successful save-only retry. The
            # object identity is live-only and cannot be reconstructed on load.
            marker = token
        else:
            self._unsent_revoke_marker = None
            marker = replace(token, disconnect_state=(DisconnectState.REVOKE_PENDING
                                                      if remote else DisconnectState.LOCAL_PENDING),
                             updated_at=self._timestamp())
            self._notify(AuthState.BLOCKED, operation=OperationState.PERSISTING)
            if self._status.operation_state is not OperationState.PERSISTING:
                return self.get_status()
            if remote:
                self._unsent_revoke_marker = marker
            code = self._persist(marker)
            if code is not None:
                return self._notify(AuthState.BLOCKED, code=code)
        if not remote:
            return await self._confirm_local_deletion()
        # No request until the durable marker and ownership have been checked.
        self._notify(AuthState.BLOCKED, operation=OperationState.REVOKING)
        if self._status.operation_state is not OperationState.REVOKING:
            return self.get_status()
        self._ensure_owned()
        # Consume the live never-sent capability before crossing the await.
        self._unsent_revoke_marker = None
        try:
            result = await self._oauth.revoke_token(marker.access_token)
            if result is not None:
                raise OAuthResponseError("Invalid revocation result.")
        except asyncio.CancelledError:
            # A request may have reached Twitch. Keep the marker even if
            # recording uncertainty fails; cancellation must still propagate.
            try:
                self._record_revocation_outcome(marker, uncertain=True)
            except Exception as exc:
                try:
                    self._ensure_owned()
                except Exception as lost:
                    self._lose_ownership(lost)
                else:
                    self._notify(AuthState.BLOCKED, code=self._storage_code(exc))
            raise
        except Exception:
            # The existing OAuth adapter cannot prove that a non-200 or a
            # transport error had no remote effect. Never assume failure.
            return self._record_revocation_outcome(marker, uncertain=True)
        status = self._record_revocation_outcome(marker, uncertain=False)
        if self._pending_token is not None or self._saved_token is None:
            return status
        return await self._confirm_local_deletion()

    def _record_revocation_outcome(self, marker: StoredToken, *, uncertain: bool) -> AuthStatus:
        # Retain the result even if the clock fails after the request. The
        # already valid marker timestamp is a conservative fallback.
        try:
            stamp = self._timestamp()
        except TokenManagerError:
            stamp = marker.updated_at
        candidate = replace(marker,
            disconnect_state=(DisconnectState.REVOKE_UNCERTAIN if uncertain
                              else DisconnectState.LOCAL_PENDING), updated_at=stamp)
        code = self._persist(candidate)
        return self._notify(AuthState.BLOCKED, code=(code or
            (AuthErrorCode.REVOCATION_UNCERTAIN if uncertain else AuthErrorCode.DISCONNECT_FAILED)))

    async def retry_persistence(self) -> AuthStatus:
        """Explicit save or deletion-confirmation retry. No OAuth or apply."""
        self._bind_loop()
        epoch = self._authorization_epoch
        async with self._operation_lock:
            self._require_running()
            if epoch != self._authorization_epoch:
                return self.get_status()
            if self._delete_pending:
                result = await self._run_update(self._confirm_local_deletion)
            elif self._pending_token is not None:
                result = await self._run_update(self._retry_saved_candidate)
            else:
                return self.get_status()
            self._schedule_after(result)
            return self.get_status()

    def _disconnect_recovery_status(self, token: StoredToken) -> AuthStatus:
        code = (AuthErrorCode.DISCONNECT_FAILED
                if token.disconnect_state is DisconnectState.LOCAL_PENDING
                else AuthErrorCode.REVOCATION_FAILED
                if token is self._unsent_revoke_marker
                else AuthErrorCode.REVOCATION_UNCERTAIN)
        return self._notify(AuthState.BLOCKED, code=code)

    async def _confirm_local_deletion(self) -> AuthStatus:
        """Confirm deletion of a durable LOCAL_PENDING token; never save it again."""
        self._ensure_owned()
        if (self._pending_token is not None or self._saved_token is None
                or self._saved_token.disconnect_state is not DisconnectState.LOCAL_PENDING):
            raise TokenManagerError("Local deletion has no durable marker.")
        self._delete_pending = True
        self._unsent_marker = None
        self._unsent_revoke_marker = None
        self._notify(AuthState.BLOCKED, operation=OperationState.DISCONNECTING,
                     persistence=PersistenceState.PENDING)
        if self._status.operation_state is not OperationState.DISCONNECTING:
            return self.get_status()
        self._ensure_owned()
        try:
            self._storage.delete_stored_token()
        except asyncio.CancelledError:
            self._status = replace(self._status, persistence_state=PersistenceState.UNCERTAIN)
            raise
        except Exception as exc:
            code = self._storage_code(exc)
            persistence = (PersistenceState.UNCERTAIN if code is AuthErrorCode.STORAGE_UNCERTAIN
                           else PersistenceState.FAILED)
            if code is AuthErrorCode.STORAGE_WRITE_FAILED:
                code = AuthErrorCode.DISCONNECT_FAILED
            return self._notify(AuthState.BLOCKED, code=code, persistence=persistence)
        self._saved_token = None
        self._delete_pending = False
        self._load_failed = False
        self._needs_validation = True
        return self._notify(AuthState.UNAUTHENTICATED,
                            persistence=PersistenceState.NOT_APPLICABLE)

    async def _recover_owned(self) -> AuthStatus:
        self._ensure_owned()
        # A save and a delete are mutually exclusive pending operations.
        # Never cross from persistence recovery into OAuth in the same call.
        if self._pending_token is not None:
            return await self._retry_saved_candidate()
        if self._delete_pending:
            return await self._confirm_local_deletion()
        if self._shutdown_requested:
            # Complete an already durable local disconnect, not new auth work.
            if (self._saved_token is not None and
                    self._saved_token.disconnect_state is DisconnectState.LOCAL_PENDING):
                return await self._confirm_local_deletion()
            return self.get_status()
        if self._load_failed and not self._load():
            return self.get_status()
        token = self._saved_token
        if token is None:
            return self.get_status()
        if token.disconnect_state is DisconnectState.LOCAL_PENDING:
            return await self._confirm_local_deletion()
        if token.disconnect_state is not DisconnectState.NONE:
            # A previous revoke may have reached Twitch. No replay or delete.
            return self._disconnect_recovery_status(token)
        # An in-memory, known-unsent marker remains eligible for the separate
        # R4 refresh operation. Recovery neither sends nor consumes it.
        if token is self._unsent_marker:
            return self.get_status()
        # _gate prohibits all other persisted refresh markers, even after restart.
        if not self._gate(token):
            return self.get_status()
        return await self._run_validation()

    async def recover(self) -> AuthStatus:
        """Explicit recovery; never send a refresh or revoke request."""
        self._bind_loop()
        epoch = self._authorization_epoch
        async with self._operation_lock:
            self._require_running()
            if epoch != self._authorization_epoch:
                return self.get_status()
            result = await self._run_update(self._recover_owned)
            self._schedule_after(result)
            return self.get_status()

    async def abandon_fenced_pending(self, *, confirm: bool = False) -> AuthStatus:
        """Explicitly lose a fenced, volatile pair; caller must obtain consent.

        No disk/network access or reacquisition. This instance is terminal.
        A different owner must independently inspect durable state.
        """
        self._bind_loop()
        async with self._operation_lock:
            if (confirm is not True or not self._ownership_fenced
                    or not self._rotation_fenced or not self._rotation_pending
                    or self._pending_token is None or self._lock_fd is not None
                    or self._directory_fd is not None or self._storage is not None):
                raise TokenManagerError("Explicit fenced-pair abandonment is not permitted.")
            code = (AuthErrorCode.SHUTDOWN_INCOMPLETE if self._authorization_pending
                    else AuthErrorCode.REFRESH_UNCERTAIN)
            self._pending_token = None
            self._rotation_pending = False
            self._authorization_pending = False
            self._stopped = True
            self._shutdown_requested = True
            self._clear_applied()
            self._maintenance_wake.set()
            self._status = replace(self._status,
                state=AuthState.REAUTHENTICATION_REQUIRED, operation_state=OperationState.STOPPED,
                authenticated=False, persistence_state=PersistenceState.NOT_APPLICABLE,
                persistence_pending=False, reauthentication_required=True,
                error_code=code,
                user_id=None, login=None, display_name=None, generation=None,
                validated_at=None, expires_at=None)
            return self.get_status()

    async def cleanup_residual_files(self, *, confirm: bool = False) -> ResidualCleanupResult:
        """Inspect metadata only; explicit True permits deletion of safe entries.

        Never restore a temp file or read its contents. A suspicious candidate
        aborts the batch before any deletion. No cleanup while persistence is
        pending, after shutdown request, or when the stored token is unreadable.
        Repeated explicit cleanup syncs even an empty directory listing.
        """
        self._bind_loop()
        async with self._operation_lock:
            self._require_running()
            if type(confirm) is not bool:
                raise TokenManagerError("Invalid residual cleanup confirmation.")
            result = ResidualCleanupResult()
            try:
                self._ensure_owned()
            except Exception as exc:
                status = self._lose_ownership(exc)
                return replace(result, error_code=status.error_code)
            if (self._pending_token is not None or self._delete_pending
                    or self._shutdown_requested or self._load_failed):
                raise TokenManagerError("Residual cleanup is blocked by unresolved state.")
            def failure(code: AuthErrorCode) -> ResidualCleanupResult:
                # A directory/entry error may coincide with lost ownership.
                # Fence on the latter, rather than returning a usable owner.
                try:
                    self._ensure_owned()
                except Exception as exc:
                    code = self._lose_ownership(exc).error_code
                return replace(result, error_code=code)

            candidates = []
            try:
                names = os.listdir(self._directory_fd)
                for name in names:
                    if not name.startswith(_RESIDUAL_PREFIX):
                        continue
                    result = replace(result, inspected=result.inspected + 1)
                    if not _RESIDUAL_NAME.fullmatch(name):
                        result = replace(result, review_required=result.review_required + 1)
                        continue
                    try:
                        if not _validate_private_target_at(self._directory_fd, name):
                            raise SecureStorageUnsafeError("Residual entry changed.")
                    except SecureStorageUnsafeError:
                        result = replace(result, review_required=result.review_required + 1)
                    else:
                        candidates.append(name)
                        result = replace(result, eligible=result.eligible + 1)
            except OSError:
                return failure(AuthErrorCode.STORAGE_READ_FAILED)
            except Exception as exc:
                return failure(self._storage_code(exc))
            if result.review_required:
                return failure(AuthErrorCode.STORAGE_UNSAFE)
            try:
                self._ensure_owned()
            except Exception as exc:
                status = self._lose_ownership(exc)
                return replace(result, error_code=status.error_code)
            if not confirm:
                return result
            for name in sorted(candidates):
                try:
                    self._ensure_owned()
                except Exception as exc:
                    status = self._lose_ownership(exc)
                    return replace(result, error_code=status.error_code)
                try:
                    removed = delete_private_file_at(self._directory_fd, name)
                except Exception as exc:
                    return failure(self._storage_code(exc))
                if removed:
                    result = replace(result, removed=result.removed + 1)
            try:
                self._ensure_owned()
            except Exception as exc:
                status = self._lose_ownership(exc)
                return replace(result, error_code=status.error_code)
            try:
                os.fsync(self._directory_fd)
            except OSError:
                return failure(AuthErrorCode.STORAGE_UNCERTAIN)
            return result

    def _schedule_after(self, status: AuthStatus) -> None:
        if self._lock_fd is None:
            return
        try:
            now = self._mono()
        except TokenManagerError:
            self._clear_applied()
            self._status = replace(self._status, state=AuthState.BLOCKED,
                                   authenticated=False, error_code=AuthErrorCode.INTERNAL_ERROR)
            self._expiry_notice_pending = True
            return
        if self._pending_token is not None or self._delete_pending:
            domain, low, high = "save", _SAVE_RETRY_MIN, _SAVE_RETRY_MAX
        elif (status.error_code in (AuthErrorCode.NETWORK_ERROR, AuthErrorCode.OAUTH_RESPONSE_ERROR,
                                   AuthErrorCode.TOKEN_APPLY_FAILED, AuthErrorCode.ACCESS_TOKEN_INVALID)
              and not status.reauthentication_required):
            domain, low, high = "validation", _VALIDATION_RETRY_MIN, _VALIDATION_RETRY_MAX
        else:
            self._retry_kind, self._retry_delay = None, 0
            self._next_attempt = now
            return
        delay = min(high, self._retry_delay * 2) if self._retry_kind == domain else low
        self._retry_kind, self._retry_delay = domain, delay
        self._next_attempt = now + delay

    async def maintain(self) -> AuthStatus:
        """One due maintenance step; fake clocks can drive this deterministically."""
        self._bind_loop()
        async with self._operation_lock:
            self._require_running()
            return await self._run_update(self._maintain_owned)

    async def _maintain_owned(self) -> AuthStatus:
        self._ensure_owned()
        status = self.get_status()
        if self._expiry_notice_pending:
            self._publish_status()
            status = self.get_status()
        now = self._mono()
        if self._delete_pending or now < self._next_attempt or status.state is AuthState.BLOCKED:
            return status
        if self._pending_token is not None:
            if self._status.persistence_state is PersistenceState.FAILED:
                return status  # explicit review/retry, not automatic repair
            result = await self._retry_saved_candidate()
            self._schedule_after(result)
            return self.get_status()
        token = self._saved_token
        if self._shutdown_requested or token is None or status.reauthentication_required or token.disconnect_state is not DisconnectState.NONE:
            return status
        if token is self._unsent_marker:
            result = await self._refresh_saved()
        elif token.refresh_state is not RefreshState.IDLE:
            return status
        elif token.validation_state is ValidationState.REJECTED:
            if token.rejection_reason is not RejectionReason.ACCESS_TOKEN_INVALID or now < self._refresh_not_before:
                return status
            result = await self._refresh_saved()
        elif token.validation_state is ValidationState.PENDING or self._needs_validation:
            result = await self._run_validation()
        elif (self._can_refresh(token) and now >= self._refresh_not_before
                and (self._timestamp() >= token.expires_at - _REFRESH_MARGIN
                     or (self._token_expiry_mono is not None
                         and now >= self._token_expiry_mono - _REFRESH_MARGIN))):
            result = await self._refresh_saved()
        elif not status.authenticated or (self._validation_started is not None
                                          and now >= self._validation_started + _VALIDATION_LIMIT):
            result = await self._run_validation()
        else:
            return status
        self._schedule_after(result)
        return self.get_status()

    async def run_maintenance(self) -> None:
        """Caller-owned periodic task; start only after start() owns storage.

        A single task is allowed. stop() wakes it after releasing ownership;
        cancellation propagates through in-flight work. No implicit task at
        construction/start, so Application controls lifetime and awaits exit.
        """
        self._bind_loop()
        self._require_running()
        if self._maintenance_running:
            raise TokenManagerError("Maintenance is already running.")
        self._maintenance_running = True
        try:
            while not self._stopped and self._lock_fd is not None:
                self._maintenance_wake.clear()
                try:
                    await self.maintain()
                except TokenManagerError:
                    if not self._stopped and self._lock_fd is not None:
                        raise
                if self._stopped or self._lock_fd is None:
                    break
                try:
                    await asyncio.wait_for(self._maintenance_wake.wait(), _MAINTENANCE_POLL)
                except TimeoutError:
                    pass
        finally:
            self._maintenance_running = False

    async def _defer_stop(self) -> AuthStatus:
        state = (AuthState.BLOCKED if self._delete_pending or self._status.state is AuthState.BLOCKED
                 else AuthState.DEGRADED)
        return self._notify(state, code=AuthErrorCode.SHUTDOWN_INCOMPLETE)

    async def stop(self) -> AuthStatus:
        self._bind_loop()
        async with self._operation_lock:
            if self._stopped:
                return self.get_status()
            if (self._rotation_pending or self._delete_pending
                    or (self._pending_token is not None and
                        self._pending_token.disconnect_state is not DisconnectState.NONE)):
                self._shutdown_requested = True
                # Do not discard a received pair just because shutdown was
                # requested. The caller must resolve persistence or R5 recovery.
                if self._lock_fd is not None:
                    return await self._run_update(self._defer_stop)
                self._status = replace(self._status, error_code=AuthErrorCode.SHUTDOWN_INCOMPLETE)
                return self.get_status()
            had_lock = self._lock_fd is not None
            code = self._status.error_code
            try:
                stamp = self._timestamp()
            except TokenManagerError:
                stamp = self._status.updated_at
                code = code or AuthErrorCode.INTERNAL_ERROR
            self._stopped = True
            self._maintenance_wake.set()
            self._status = replace(self._status, authenticated=False,
                state=(AuthState.UNAUTHENTICATED if self._status.state is AuthState.AUTHENTICATED
                       else self._status.state),
                operation_state=OperationState.STOPPED, updated_at=stamp,
                error_code=(AuthErrorCode.SHUTDOWN_INCOMPLETE if self._pending_token is not None else code))
            try:
                if had_lock:
                    # Persist a historical STOPPED/OWNED snapshot while still
                    # exclusive. Never publish after releasing flock.
                    self._publish_status()
            except Exception as exc:
                _, code = _ownership_error(exc)
                self._status = replace(self._status, state=AuthState.BLOCKED,
                    error_code=code)
            finally:
                released = self._release_resources()
                self._saved_token = self._pending_token = None
                self._unsent_marker = None
                self._unsent_revoke_marker = None
                self._clear_applied()
                if not released:
                    self._status = replace(self._status, state=AuthState.BLOCKED,
                        ownership_state=OwnershipState.ERROR,
                        error_code=AuthErrorCode.SHUTDOWN_INCOMPLETE)
                elif had_lock:
                    self._status = replace(self._status, ownership_state=OwnershipState.RELEASED)
            return self.get_status()
