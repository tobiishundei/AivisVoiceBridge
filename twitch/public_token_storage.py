"""
Twitch Public OAuth認証情報の安全な永続化。

Device Code Flowで取得した認証情報について、
保存用データモデル、検証状態、更新状態、
認証解除状態および安全な保存処理を提供する。

認証処理、トークン更新処理、実行時の認証管理は
TokenManagerおよびOAuthクライアントの責務とする。
"""

from dataclasses import dataclass, field
from enum import StrEnum

import errno
import os
import stat

from core.secure_storage import (
    PRIVATE_DIRECTORY_MODE,
    SecureStorageReadError,
    SecureStorageUncertainError,
    SecureStorageUnsafeError,
    SecureStorageWriteError,
    _validate_private_directory_fd,
    _validate_storage_parent_fd,
    delete_private_file_at,
    open_private_directory_at,
    read_private_bytes_at,
    write_private_bytes_at,
)
from twitch.auth_state import AuthStatus


TOKEN_SCHEMA_VERSION = 1
TOKEN_AUTH_METHOD = "device_code"
TOKEN_TYPE = "bearer"


class ValidationState(StrEnum):
    """
    保存されたトークンの検証状態。

    VERIFIEDは過去に検証に成功したことを示す。
    現在のトークンの有効性を保証するものではない。
    """

    PENDING = "pending"
    VERIFIED = "verified"
    REJECTED = "rejected"


class RefreshState(StrEnum):
    """
    Refresh Tokenによる更新処理の永続化状態。

    IN_PROGRESSは更新リクエスト送信前に保存する。

    IN_PROGRESSまたはUNCERTAINの状態で再起動した場合、
    保存されたRefresh Tokenを自動的に再使用しない。
    """

    IDLE = "idle"
    IN_PROGRESS = "in_progress"
    UNCERTAIN = "uncertain"


class DisconnectState(StrEnum):
    """
    認証解除処理の永続化状態。

    NONE以外の状態では、保存されたトークンを
    新たなチャット認証に使用しない。

    REVOKE_UNCERTAINはTwitch側の無効化結果が
    確認できていないことを示す。
    """

    NONE = "none"
    LOCAL_PENDING = "local_pending"
    REVOKE_PENDING = "revoke_pending"
    REVOKE_UNCERTAIN = "revoke_uncertain"


class RejectionReason(StrEnum):
    """
    トークンの認証拒否理由。

    永続化可能な固定の理由のみを定義する。

    一時的な通信障害や生の例外メッセージ、
    HTTPレスポンスなどは保存しない。

    拒否理由が存在しない場合はNoneを使用する。
    """

    ACCESS_TOKEN_INVALID = "access_token_invalid"
    REFRESH_TOKEN_INVALID = "refresh_token_invalid"
    SCOPE_MISSING = "scope_missing"
    CLIENT_MISMATCH = "client_mismatch"
    USER_MISMATCH = "user_mismatch"


@dataclass(frozen=True, slots=True, kw_only=True)
class StoredToken:
    """
    Twitch Public OAuth認証情報の保存用データモデル。

    Access TokenとRefresh Tokenはreprから除外する。

    generationは初回認証時に1とし、
    OAuthによるトークン更新成功時のみ増加させる。

    expected_user_idは認証を継続すべきユーザーIDを示す。
    user_idは現在のトークンの検証で取得したIDを示す。

    時刻情報はUNIX時刻の整数秒として保持する。
    実行時のmonotonic時刻は保存しない。

    validation_stateは保存時点の検証状態であり、
    現在のトークンの有効性を保証するものではない。

    このクラス自体は認証処理、状態遷移、
    JSON変換、ファイル操作を実行しない。

    型およびフィールド間の厳密な整合性検証は
    保存スキーマの検証処理で行う。
    """

    schema_version: int
    auth_method: str
    client_id: str
    generation: int

    expected_user_id: str | None
    user_id: str | None
    login: str | None

    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)

    token_type: str
    scopes: tuple[str, ...]

    issued_at: int
    expires_at: int
    validated_at: int | None
    updated_at: int

    validation_state: ValidationState
    refresh_state: RefreshState
    disconnect_state: DisconnectState
    rejection_reason: RejectionReason | None


# Only these fixed names are used by the public storage API.
_PUBLIC_DIRECTORY = "public"
_TOKENS_DIRECTORY = "tokens"
_STORED_TOKEN_FILENAME = "user_token.json"
_AUTH_STATUS_FILENAME = "auth_status.json"


def _require_directory_descriptor(directory_fd: int) -> None:
    if type(directory_fd) is not int or directory_fd < 0:
        raise SecureStorageUnsafeError("Invalid storage directory descriptor.")


def _close_after_failure(directory_fd: int) -> None:
    # On Linux, do not retry close: the number may already be reusable.
    # Preserve the primary error rather than masking it with a cleanup error.
    try:
        os.close(directory_fd)
    except OSError:
        pass


def _open_tokens_directory_at(
    project_root_fd: int,
    *,
    create: bool,
) -> int | None:
    """Open the shared parent without changing legacy directory permissions."""
    _require_directory_descriptor(project_root_fd)
    _validate_storage_parent_fd(project_root_fd)
    created = False

    if create:
        try:
            os.mkdir(
                _TOKENS_DIRECTORY,
                mode=PRIVATE_DIRECTORY_MODE,
                dir_fd=project_root_fd,
            )
            created = True
        except FileExistsError:
            pass
        except OSError:
            raise SecureStorageWriteError(
                "Cannot create token directory."
            ) from None

    try:
        tokens_fd = os.open(
            _TOKENS_DIRECTORY,
            os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
            dir_fd=project_root_fd,
        )
    except FileNotFoundError:
        if not create:
            return None
        raise SecureStorageReadError("Token directory is missing.") from None
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise SecureStorageUnsafeError(
                "Unsafe token directory."
            ) from None
        raise SecureStorageReadError("Cannot open token directory.") from None

    try:
        _validate_storage_parent_fd(tokens_fd)
        if created:
            _validate_private_directory_fd(tokens_fd)
        if create:
            # Also sync an existing parent: a previous mkdir may have had
            # an uncertain durability result. Never change its mode.
            try:
                os.fsync(tokens_fd)
                os.fsync(project_root_fd)
            except OSError:
                raise SecureStorageUncertainError(
                    "Cannot confirm token directory persistence."
                ) from None
    except BaseException:
        _close_after_failure(tokens_fd)
        raise

    return tokens_fd


def open_public_token_directory_at(
    project_root_fd: int,
    *,
    create: bool = False,
) -> int | None:
    """Open tokens/public relative to a trusted, borrowed project-root FD.

    With create=False, return None only when a directory entry is absent.
    With create=True, create missing directories and sync their parents.
    The existing tokens directory may have a safe non-private mode; public
    must be exactly 0700. Never repair or follow existing unsafe entries.
    The caller owns the returned descriptor and must close it. The root FD
    remains owned by the caller. Ancestor trust and exclusive use are the
    caller's responsibility; this is not protection against hostile same-UID
    processes or a descriptor closed/reused by the caller.
    """
    if type(create) is not bool:
        raise SecureStorageUnsafeError("Invalid directory creation flag.")

    tokens_fd = _open_tokens_directory_at(project_root_fd, create=create)
    if tokens_fd is None:
        return None

    public_fd = None
    try:
        if not create:
            # The low-level opener deliberately raises on missing entries.
            # A no-follow stat distinguishes absence from a dangling link;
            # disappearance between stat and open is an error, not absence.
            try:
                os.stat(
                    _PUBLIC_DIRECTORY,
                    dir_fd=tokens_fd,
                    follow_symlinks=False,
                )
            except FileNotFoundError:
                pass
            except OSError:
                raise SecureStorageReadError(
                    "Cannot inspect public token directory."
                ) from None
            else:
                public_fd = open_private_directory_at(
                    tokens_fd, _PUBLIC_DIRECTORY, create=False
                )
        else:
            public_fd = open_private_directory_at(
                tokens_fd, _PUBLIC_DIRECTORY, create=True
            )
    except BaseException:
        _close_after_failure(tokens_fd)
        raise

    try:
        os.close(tokens_fd)
    except OSError:
        if public_fd is not None:
            _close_after_failure(public_fd)
        if create:
            raise SecureStorageUncertainError(
                "Cannot finish token directory setup."
            ) from None
        raise SecureStorageReadError(
            "Cannot close token directory."
        ) from None

    return public_fd


class PublicTokenStorage:
    """Persist public OAuth records using a borrowed, verified directory FD.

    The caller keeps the FD open for the whole lifetime of this object and
    provides exclusive write/delete access. This object never closes the FD,
    creates lock files, decides token usability, retries, or repairs data.
    Schema and secure-storage errors are deliberately propagated unchanged.
    """

    def __init__(self, directory_fd: int) -> None:
        _require_directory_descriptor(directory_fd)
        _validate_private_directory_fd(directory_fd)
        self._directory_fd = directory_fd

    def load_stored_token(self) -> StoredToken | None:
        from twitch.auth_schema import decode_stored_token

        data = read_private_bytes_at(
            self._directory_fd, _STORED_TOKEN_FILENAME
        )
        return None if data is None else decode_stored_token(data)

    def save_stored_token(self, token: StoredToken) -> None:
        from twitch.auth_schema import encode_stored_token

        data = encode_stored_token(token)
        write_private_bytes_at(
            self._directory_fd, _STORED_TOKEN_FILENAME, data
        )

    def delete_stored_token(self) -> bool:
        return delete_private_file_at(
            self._directory_fd, _STORED_TOKEN_FILENAME
        )

    def load_auth_status(self) -> AuthStatus | None:
        from twitch.auth_schema import decode_auth_status

        data = read_private_bytes_at(
            self._directory_fd, _AUTH_STATUS_FILENAME
        )
        return None if data is None else decode_auth_status(data)

    def save_auth_status(self, status: AuthStatus) -> None:
        from twitch.auth_schema import encode_auth_status

        data = encode_auth_status(status)
        write_private_bytes_at(
            self._directory_fd, _AUTH_STATUS_FILENAME, data
        )

    def delete_auth_status(self) -> bool:
        return delete_private_file_at(
            self._directory_fd, _AUTH_STATUS_FILENAME
        )
