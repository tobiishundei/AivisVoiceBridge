"""
Twitch Public OAuth認証の実行時状態定義。

TokenManagerによる認証管理、処理状態、
永続化状態、排他制御状態および
安全なエラーコードを定義する。

これらの定義は認証状態の表現に使用する。

実際の状態遷移、認証可否の判断、
排他制御および認証情報の管理は
TokenManagerなどの責務とする。
"""

from dataclasses import dataclass
from enum import StrEnum


AUTH_STATUS_SCHEMA_VERSION = 1


class AuthState(StrEnum):
    """
    実行時の認証状態。

    DEGRADEDは一時的な障害や制限状態を示す。
    チャット利用を無条件に許可するものではない。

    BLOCKEDは安全性などの問題により
    認証情報の利用を停止している状態を示す。
    """

    UNINITIALIZED = "uninitialized"
    UNAUTHENTICATED = "unauthenticated"
    UNVERIFIED = "unverified"
    AUTHENTICATED = "authenticated"
    DEGRADED = "degraded"
    REAUTHENTICATION_REQUIRED = "reauthentication_required"
    BLOCKED = "blocked"


class OperationState(StrEnum):
    """
    現在実行している認証関連処理の状態。

    認証状態とは独立して管理する。

    REFRESHINGやVALIDATINGであることだけを理由に、
    認証済みかどうかを判断しない。
    """

    IDLE = "idle"
    INITIALIZING = "initializing"
    AUTHORIZING = "authorizing"
    VALIDATING = "validating"
    REFRESHING = "refreshing"
    PERSISTING = "persisting"
    APPLYING = "applying"
    REVOKING = "revoking"
    DISCONNECTING = "disconnecting"
    SHUTTING_DOWN = "shutting_down"
    STOPPED = "stopped"


class PersistenceState(StrEnum):
    """
    認証情報の永続化状態。

    SYNCEDは管理中の認証情報が
    永続化済みであることを示す。

    UNCERTAINは保存処理の結果が
    確定できていない状態を示す。

    FAILEDは保存処理の失敗を示す。
    """

    NOT_APPLICABLE = "not_applicable"
    SYNCED = "synced"
    PENDING = "pending"
    UNCERTAIN = "uncertain"
    FAILED = "failed"


class OwnershipState(StrEnum):
    """
    認証情報の排他制御および所有状態。

    OWNEDは排他制御を取得済みであることを示す。

    BUSYは別のプロセスが排他制御を
    取得している状態を示す。

    このEnum自体は排他制御を実行しない。
    """

    NOT_ACQUIRED = "not_acquired"
    OWNED = "owned"
    BUSY = "busy"
    ERROR = "error"
    RELEASED = "released"


class AuthErrorCode(StrEnum):
    """
    認証状態の通知に使用する安全なエラーコード。

    Web UIや状態ファイルへの出力には、
    定義済みの固定エラーコードを使用する。

    トークン、生の例外メッセージ、
    HTTPレスポンスなどは含めない。

    エラーが存在しない場合はNoneを使用する。
    """

    # 認証関連
    AUTHORIZATION_DENIED = "authorization_denied"
    AUTHORIZATION_EXPIRED = "authorization_expired"
    AUTHORIZATION_CANCELLED = "authorization_cancelled"
    ACCESS_TOKEN_INVALID = "access_token_invalid"
    REFRESH_TOKEN_INVALID = "refresh_token_invalid"
    SCOPE_MISSING = "scope_missing"
    CLIENT_MISMATCH = "client_mismatch"
    USER_MISMATCH = "user_mismatch"

    # 通信・適用関連
    NETWORK_ERROR = "network_error"
    OAUTH_RESPONSE_ERROR = "oauth_response_error"
    REFRESH_UNCERTAIN = "refresh_uncertain"
    TOKEN_APPLY_FAILED = "token_apply_failed"

    # 保存・排他制御関連
    STORAGE_READ_FAILED = "storage_read_failed"
    STORAGE_WRITE_FAILED = "storage_write_failed"
    STORAGE_UNCERTAIN = "storage_uncertain"
    STORAGE_INVALID = "storage_invalid"
    STORAGE_UNSAFE = "storage_unsafe"
    SCHEMA_UNSUPPORTED = "schema_unsupported"
    LOCK_BUSY = "lock_busy"
    LOCK_ERROR = "lock_error"
    STATUS_WRITE_FAILED = "status_write_failed"

    # 認証解除・内部処理関連
    REVOCATION_FAILED = "revocation_failed"
    REVOCATION_UNCERTAIN = "revocation_uncertain"
    DISCONNECT_FAILED = "disconnect_failed"
    SHUTDOWN_INCOMPLETE = "shutdown_incomplete"
    INTERNAL_ERROR = "internal_error"


@dataclass(frozen=True, slots=True, kw_only=True)
class AuthStatus:
    """
    Twitch Public OAuth認証状態の通知用データモデル。

    TokenManagerが管理する実行時状態について、
    Web UIなどに通知可能な情報のみを保持する。

    Access Token、Refresh Token、Device Code、
    User Code、生の例外メッセージなどは保持しない。

    authenticatedはTokenManagerによる認証可否の
    判断結果を示す。

    generationは通知対象の認証情報の世代を示す。
    通知対象の認証情報が存在しない場合はNoneとする。

    persistence_pendingおよび
    reauthentication_requiredは、
    TokenManagerが判断した結果を保持する。

    時刻情報はUNIX時刻の整数秒として保持する。

    error_codeには定義済みの固定エラーコード、
    またはNoneを使用する。

    このクラスは状態のスナップショットであり、
    現在のプロセスの生存状態やトークンの有効性、
    実際のチャット接続状態を保証しない。

    このクラス自体は認証処理、状態遷移、
    JSON変換、ファイル操作を実行しない。

    型およびフィールド間の厳密な整合性検証は
    状態スキーマの検証処理で行う。
    """

    schema_version: int

    state: AuthState
    operation_state: OperationState
    persistence_state: PersistenceState
    ownership_state: OwnershipState

    authenticated: bool

    user_id: str | None
    login: str | None
    display_name: str | None

    generation: int | None

    validated_at: int | None
    expires_at: int | None
    updated_at: int

    persistence_pending: bool
    reauthentication_required: bool

    error_code: AuthErrorCode | None
