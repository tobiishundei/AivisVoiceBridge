"""
Twitch Public OAuth認証の実行時状態および
認証エラーコードに関する単体テスト。

実際のTwitch認証情報やネットワーク通信は使用しない。
"""

import json
import unittest
from dataclasses import (
    MISSING,
    FrozenInstanceError,
    fields,
    is_dataclass,
    replace,
)
from enum import StrEnum
from typing import get_type_hints

from twitch.auth_state import (
    AUTH_STATUS_SCHEMA_VERSION,
    AuthErrorCode,
    AuthState,
    AuthStatus,
    OperationState,
    OwnershipState,
    PersistenceState,
)

from twitch.public_token_storage import RejectionReason


# 実装側から自動生成せず、
# 承認済みの設計を期待値として定義する。

EXPECTED_AUTH_STATES = {
    "UNINITIALIZED": "uninitialized",
    "UNAUTHENTICATED": "unauthenticated",
    "UNVERIFIED": "unverified",
    "AUTHENTICATED": "authenticated",
    "DEGRADED": "degraded",
    "REAUTHENTICATION_REQUIRED": "reauthentication_required",
    "BLOCKED": "blocked",
}


EXPECTED_OPERATION_STATES = {
    "IDLE": "idle",
    "INITIALIZING": "initializing",
    "AUTHORIZING": "authorizing",
    "VALIDATING": "validating",
    "REFRESHING": "refreshing",
    "PERSISTING": "persisting",
    "APPLYING": "applying",
    "REVOKING": "revoking",
    "DISCONNECTING": "disconnecting",
    "SHUTTING_DOWN": "shutting_down",
    "STOPPED": "stopped",
}


EXPECTED_PERSISTENCE_STATES = {
    "NOT_APPLICABLE": "not_applicable",
    "SYNCED": "synced",
    "PENDING": "pending",
    "UNCERTAIN": "uncertain",
    "FAILED": "failed",
}


EXPECTED_OWNERSHIP_STATES = {
    "NOT_ACQUIRED": "not_acquired",
    "OWNED": "owned",
    "BUSY": "busy",
    "ERROR": "error",
    "RELEASED": "released",
}


EXPECTED_AUTH_ERROR_CODES = {
    # 認証関連：8件
    "AUTHORIZATION_DENIED": "authorization_denied",
    "AUTHORIZATION_EXPIRED": "authorization_expired",
    "AUTHORIZATION_CANCELLED": "authorization_cancelled",
    "ACCESS_TOKEN_INVALID": "access_token_invalid",
    "REFRESH_TOKEN_INVALID": "refresh_token_invalid",
    "SCOPE_MISSING": "scope_missing",
    "CLIENT_MISMATCH": "client_mismatch",
    "USER_MISMATCH": "user_mismatch",

    # 通信・適用関連：4件
    "NETWORK_ERROR": "network_error",
    "OAUTH_RESPONSE_ERROR": "oauth_response_error",
    "REFRESH_UNCERTAIN": "refresh_uncertain",
    "TOKEN_APPLY_FAILED": "token_apply_failed",

    # 保存・排他制御関連：9件
    "STORAGE_READ_FAILED": "storage_read_failed",
    "STORAGE_WRITE_FAILED": "storage_write_failed",
    "STORAGE_UNCERTAIN": "storage_uncertain",
    "STORAGE_INVALID": "storage_invalid",
    "STORAGE_UNSAFE": "storage_unsafe",
    "SCHEMA_UNSUPPORTED": "schema_unsupported",
    "LOCK_BUSY": "lock_busy",
    "LOCK_ERROR": "lock_error",
    "STATUS_WRITE_FAILED": "status_write_failed",

    # 認証解除・内部処理関連：5件
    "REVOCATION_FAILED": "revocation_failed",
    "REVOCATION_UNCERTAIN": "revocation_uncertain",
    "DISCONNECT_FAILED": "disconnect_failed",
    "SHUTDOWN_INCOMPLETE": "shutdown_incomplete",
    "INTERNAL_ERROR": "internal_error",
}


class AuthStateEnumTestCase(unittest.TestCase):
    """
    実行時状態用Enumの共通検証処理。
    """

    def assert_enum_definition(
        self,
        enum_class,
        expected_members,
    ):
        """
        メンバー名、文字列値、メンバー数を確認する。

        __members__を使用することで、
        意図しないエイリアスの追加も検出する。
        """

        actual_members = {
            name: member.value
            for name, member in enum_class.__members__.items()
        }

        self.assertEqual(
            actual_members,
            expected_members,
        )

        self.assertEqual(
            len(enum_class),
            len(expected_members),
        )

        self.assertEqual(
            len(enum_class.__members__),
            len(expected_members),
        )

    def assert_string_enum(
        self,
        enum_class,
        expected_members,
    ):
        """
        StrEnumの継承と文字列としての動作を確認する。
        """

        self.assertTrue(
            issubclass(enum_class, StrEnum)
        )

        for name, value in expected_members.items():
            with self.subTest(member=name):
                member = enum_class[name]

                self.assertIsInstance(member, str)
                self.assertIs(type(member.value), str)
                self.assertEqual(member.value, value)
                self.assertEqual(str(member), value)
                self.assertEqual(member, value)

    def assert_string_conversion(
        self,
        enum_class,
        expected_members,
    ):
        """
        文字列から正しいEnumへ復元できることを確認する。
        """

        for name, value in expected_members.items():
            with self.subTest(member=name):
                expected_member = enum_class[name]

                self.assertIs(
                    enum_class(value),
                    expected_member,
                )

                self.assertIs(
                    enum_class(expected_member),
                    expected_member,
                )

    def assert_json_round_trip(
        self,
        enum_class,
        expected_members,
    ):
        """
        JSON上で文字列として表現され、
        正しいEnumへ復元できることを確認する。
        """

        for name, value in expected_members.items():
            with self.subTest(member=name):
                member = enum_class[name]

                encoded = json.dumps(
                    {"state": member},
                    ensure_ascii=True,
                )

                decoded = json.loads(encoded)

                self.assertEqual(
                    decoded,
                    {"state": value},
                )

                self.assertIs(
                    type(decoded["state"]),
                    str,
                )

                self.assertIs(
                    enum_class(decoded["state"]),
                    member,
                )

    def assert_invalid_values_rejected(
        self,
        enum_class,
        expected_members,
    ):
        """
        未定義値、異なる型、大文字、
        空白付きの値などが拒否されることを確認する。
        """

        invalid_values = [
            "",
            "unknown",
            "invalid",
            "null",
            "None",
            " ",
            "\t",
            "\n",
            None,
            True,
            False,
            0,
            1,
            -1,
            1.5,
            b"invalid",
            [],
            {},
        ]

        for value in expected_members.values():
            invalid_values.extend(
                (
                    value.upper(),
                    f" {value}",
                    f"{value} ",
                    f"{value}\n",
                    f"{value}\x00",
                    value.encode("utf-8"),
                )
            )

        for value in invalid_values:
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    enum_class(value)


class TestAuthState(AuthStateEnumTestCase):
    """
    認証状態の単体テスト。
    """

    def test_enum_definition(self):
        self.assert_enum_definition(
            AuthState,
            EXPECTED_AUTH_STATES,
        )

    def test_string_enum(self):
        self.assert_string_enum(
            AuthState,
            EXPECTED_AUTH_STATES,
        )

    def test_string_conversion(self):
        self.assert_string_conversion(
            AuthState,
            EXPECTED_AUTH_STATES,
        )

    def test_json_round_trip(self):
        self.assert_json_round_trip(
            AuthState,
            EXPECTED_AUTH_STATES,
        )

    def test_invalid_values_rejected(self):
        self.assert_invalid_values_rejected(
            AuthState,
            EXPECTED_AUTH_STATES,
        )


class TestOperationState(AuthStateEnumTestCase):
    """
    実行中の処理状態の単体テスト。
    """

    def test_enum_definition(self):
        self.assert_enum_definition(
            OperationState,
            EXPECTED_OPERATION_STATES,
        )

    def test_string_enum(self):
        self.assert_string_enum(
            OperationState,
            EXPECTED_OPERATION_STATES,
        )

    def test_string_conversion(self):
        self.assert_string_conversion(
            OperationState,
            EXPECTED_OPERATION_STATES,
        )

    def test_json_round_trip(self):
        self.assert_json_round_trip(
            OperationState,
            EXPECTED_OPERATION_STATES,
        )

    def test_invalid_values_rejected(self):
        self.assert_invalid_values_rejected(
            OperationState,
            EXPECTED_OPERATION_STATES,
        )


class TestPersistenceState(AuthStateEnumTestCase):
    """
    永続化状態の単体テスト。
    """

    def test_enum_definition(self):
        self.assert_enum_definition(
            PersistenceState,
            EXPECTED_PERSISTENCE_STATES,
        )

    def test_string_enum(self):
        self.assert_string_enum(
            PersistenceState,
            EXPECTED_PERSISTENCE_STATES,
        )

    def test_string_conversion(self):
        self.assert_string_conversion(
            PersistenceState,
            EXPECTED_PERSISTENCE_STATES,
        )

    def test_json_round_trip(self):
        self.assert_json_round_trip(
            PersistenceState,
            EXPECTED_PERSISTENCE_STATES,
        )

    def test_invalid_values_rejected(self):
        self.assert_invalid_values_rejected(
            PersistenceState,
            EXPECTED_PERSISTENCE_STATES,
        )


class TestOwnershipState(AuthStateEnumTestCase):
    """
    排他所有状態の単体テスト。
    """

    def test_enum_definition(self):
        self.assert_enum_definition(
            OwnershipState,
            EXPECTED_OWNERSHIP_STATES,
        )

    def test_string_enum(self):
        self.assert_string_enum(
            OwnershipState,
            EXPECTED_OWNERSHIP_STATES,
        )

    def test_string_conversion(self):
        self.assert_string_conversion(
            OwnershipState,
            EXPECTED_OWNERSHIP_STATES,
        )

    def test_json_round_trip(self):
        self.assert_json_round_trip(
            OwnershipState,
            EXPECTED_OWNERSHIP_STATES,
        )

    def test_invalid_values_rejected(self):
        self.assert_invalid_values_rejected(
            OwnershipState,
            EXPECTED_OWNERSHIP_STATES,
        )


class TestAuthErrorCode(AuthStateEnumTestCase):
    """
    安全な認証エラーコードの単体テスト。
    """

    def test_enum_definition(self):
        self.assert_enum_definition(
            AuthErrorCode,
            EXPECTED_AUTH_ERROR_CODES,
        )

    def test_string_enum(self):
        self.assert_string_enum(
            AuthErrorCode,
            EXPECTED_AUTH_ERROR_CODES,
        )

    def test_string_conversion(self):
        self.assert_string_conversion(
            AuthErrorCode,
            EXPECTED_AUTH_ERROR_CODES,
        )

    def test_json_round_trip(self):
        self.assert_json_round_trip(
            AuthErrorCode,
            EXPECTED_AUTH_ERROR_CODES,
        )

    def test_invalid_values_rejected(self):
        self.assert_invalid_values_rejected(
            AuthErrorCode,
            EXPECTED_AUTH_ERROR_CODES,
        )


class TestAuthStateRelationships(unittest.TestCase):
    """
    状態の独立性および保存用状態との対応関係を確認する。

    実際の状態遷移やチャット利用可否の判定は
    TokenManagerの責務とする。
    """

    def test_total_enum_members(self):
        enum_classes = (
            AuthState,
            OperationState,
            PersistenceState,
            OwnershipState,
            AuthErrorCode,
        )

        self.assertEqual(
            tuple(len(item) for item in enum_classes),
            (7, 11, 5, 5, 26),
        )

        self.assertEqual(
            sum(len(item) for item in enum_classes),
            54,
        )

    def test_runtime_state_types_are_distinct(self):
        enum_classes = (
            AuthState,
            OperationState,
            PersistenceState,
            OwnershipState,
            AuthErrorCode,
        )

        self.assertEqual(
            len(set(enum_classes)),
            5,
        )

        for enum_class in enum_classes:
            for member in enum_class:
                with self.subTest(
                    enum=enum_class.__name__,
                    member=member.name,
                ):
                    self.assertIs(
                        type(member),
                        enum_class,
                    )

                    for other_class in enum_classes:
                        if other_class is enum_class:
                            continue

                        self.assertNotIsInstance(
                            member,
                            other_class,
                        )

    def test_independent_runtime_states(self):
        states = {
            "state": AuthState.DEGRADED,
            "operation_state": OperationState.REFRESHING,
            "persistence_state": PersistenceState.SYNCED,
            "ownership_state": OwnershipState.OWNED,
        }

        encoded = json.dumps(
            states,
            ensure_ascii=True,
        )

        decoded = json.loads(encoded)

        self.assertEqual(
            decoded,
            {
                "state": "degraded",
                "operation_state": "refreshing",
                "persistence_state": "synced",
                "ownership_state": "owned",
            },
        )

        self.assertIs(
            AuthState(decoded["state"]),
            AuthState.DEGRADED,
        )

        self.assertIs(
            OperationState(decoded["operation_state"]),
            OperationState.REFRESHING,
        )

        self.assertIs(
            PersistenceState(decoded["persistence_state"]),
            PersistenceState.SYNCED,
        )

        self.assertIs(
            OwnershipState(decoded["ownership_state"]),
            OwnershipState.OWNED,
        )

    def test_rejection_reason_error_code_mapping(self):
        expected_mapping = {
            RejectionReason.ACCESS_TOKEN_INVALID:
                AuthErrorCode.ACCESS_TOKEN_INVALID,

            RejectionReason.REFRESH_TOKEN_INVALID:
                AuthErrorCode.REFRESH_TOKEN_INVALID,

            RejectionReason.SCOPE_MISSING:
                AuthErrorCode.SCOPE_MISSING,

            RejectionReason.CLIENT_MISMATCH:
                AuthErrorCode.CLIENT_MISMATCH,

            RejectionReason.USER_MISMATCH:
                AuthErrorCode.USER_MISMATCH,
        }

        self.assertEqual(
            set(expected_mapping),
            set(RejectionReason),
        )

        self.assertEqual(
            len(expected_mapping),
            5,
        )

        for reason, error_code in expected_mapping.items():
            with self.subTest(reason=reason.name):
                self.assertEqual(
                    reason.value,
                    error_code.value,
                )

                self.assertIs(
                    AuthErrorCode(reason.value),
                    error_code,
                )

                self.assertIsNot(
                    reason,
                    error_code,
                )

                self.assertIs(
                    type(reason),
                    RejectionReason,
                )

                self.assertIs(
                    type(error_code),
                    AuthErrorCode,
                )

    def test_no_error_is_represented_by_none(self):
        encoded = json.dumps(
            {"error_code": None},
            ensure_ascii=True,
        )

        decoded = json.loads(encoded)

        self.assertEqual(
            decoded,
            {"error_code": None},
        )

        self.assertIsNone(
            decoded["error_code"]
        )

        self.assertNotIn(
            "NONE",
            AuthErrorCode.__members__,
        )

        with self.assertRaises(ValueError):
            AuthErrorCode(None)


class AuthStatusTestCase(unittest.TestCase):
    """
    AuthStatusの共通テストデータ。

    実際の認証情報やネットワーク通信は使用しない。
    """

    def setUp(self):
        self.initial = AuthStatus(
            schema_version=1,
            state=AuthState.UNINITIALIZED,
            operation_state=OperationState.IDLE,
            persistence_state=PersistenceState.NOT_APPLICABLE,
            ownership_state=OwnershipState.NOT_ACQUIRED,
            authenticated=False,
            user_id=None,
            login=None,
            display_name=None,
            generation=None,
            validated_at=None,
            expires_at=None,
            updated_at=1796000000,
            persistence_pending=False,
            reauthentication_required=False,
            error_code=None,
        )

        self.unauthenticated = replace(
            self.initial,
            state=AuthState.UNAUTHENTICATED,
            ownership_state=OwnershipState.OWNED,
            updated_at=1796000001,
        )

        self.unverified = replace(
            self.unauthenticated,
            state=AuthState.UNVERIFIED,
            operation_state=OperationState.VALIDATING,
            persistence_state=PersistenceState.SYNCED,
            generation=1,
            expires_at=1796014400,
            updated_at=1796000002,
        )

        self.authenticated = replace(
            self.unverified,
            state=AuthState.AUTHENTICATED,
            operation_state=OperationState.IDLE,
            authenticated=True,
            user_id="123456789",
            login="example_user",
            display_name="Example User",
            validated_at=1796000003,
            updated_at=1796000003,
        )

        self.forbidden_fields = (
            "access_token",
            "refresh_token",
            "client_secret",
            "device_code",
            "user_code",
            "verification_uri",
            "authorization_url",
            "headers",
            "response",
            "exception",
            "traceback",
        )


class TestAuthStatusConstants(unittest.TestCase):
    """
    認証状態通知用の定数を確認する。
    """

    def test_schema_version(self):
        self.assertIs(
            type(AUTH_STATUS_SCHEMA_VERSION),
            int,
        )

        self.assertEqual(
            AUTH_STATUS_SCHEMA_VERSION,
            1,
        )


class TestAuthStatusStructure(AuthStatusTestCase):
    """
    AuthStatusの構造、型、変更不能性を確認する。
    """

    def test_is_dataclass(self):
        self.assertTrue(is_dataclass(AuthStatus))
        self.assertTrue(is_dataclass(self.initial))

    def test_field_names(self):
        expected_fields = (
            "schema_version",
            "state",
            "operation_state",
            "persistence_state",
            "ownership_state",
            "authenticated",
            "user_id",
            "login",
            "display_name",
            "generation",
            "validated_at",
            "expires_at",
            "updated_at",
            "persistence_pending",
            "reauthentication_required",
            "error_code",
        )

        actual_fields = tuple(
            item.name
            for item in fields(AuthStatus)
        )

        self.assertEqual(
            actual_fields,
            expected_fields,
        )

        self.assertEqual(len(actual_fields), 16)

    def test_field_types(self):
        expected_types = {
            "schema_version": int,
            "state": AuthState,
            "operation_state": OperationState,
            "persistence_state": PersistenceState,
            "ownership_state": OwnershipState,
            "authenticated": bool,
            "user_id": str | None,
            "login": str | None,
            "display_name": str | None,
            "generation": int | None,
            "validated_at": int | None,
            "expires_at": int | None,
            "updated_at": int,
            "persistence_pending": bool,
            "reauthentication_required": bool,
            "error_code": AuthErrorCode | None,
        }

        self.assertEqual(
            get_type_hints(AuthStatus),
            expected_types,
        )

    def test_all_fields_are_keyword_only(self):
        for item in fields(AuthStatus):
            with self.subTest(field=item.name):
                self.assertTrue(item.kw_only)

    def test_all_fields_are_required(self):
        for item in fields(AuthStatus):
            with self.subTest(field=item.name):
                self.assertIs(
                    item.default,
                    MISSING,
                )

                self.assertIs(
                    item.default_factory,
                    MISSING,
                )

    def test_slots_enabled(self):
        self.assertFalse(
            hasattr(self.initial, "__dict__")
        )

        self.assertEqual(
            set(AuthStatus.__slots__),
            {
                item.name
                for item in fields(AuthStatus)
            },
        )

    def test_existing_field_modification_rejected(self):
        for item in fields(AuthStatus):
            with self.subTest(field=item.name):
                original_value = getattr(
                    self.initial,
                    item.name,
                )

                with self.assertRaises(FrozenInstanceError):
                    setattr(
                        self.initial,
                        item.name,
                        original_value,
                    )

    def test_additional_attribute_rejected(self):
        with self.assertRaises(
            (AttributeError, TypeError)
        ):
            self.initial.unexpected_attribute = "invalid"

        self.assertFalse(
            hasattr(
                self.initial,
                "unexpected_attribute",
            )
        )

    def test_missing_required_arguments_rejected(self):
        complete_arguments = {
            item.name: getattr(
                self.initial,
                item.name,
            )
            for item in fields(AuthStatus)
        }

        for name in complete_arguments:
            with self.subTest(field=name):
                incomplete_arguments = {
                    key: value
                    for key, value in complete_arguments.items()
                    if key != name
                }

                with self.assertRaises(TypeError):
                    AuthStatus(**incomplete_arguments)

    def test_positional_arguments_rejected(self):
        arguments = tuple(
            getattr(
                self.initial,
                item.name,
            )
            for item in fields(AuthStatus)
        )

        with self.assertRaises(TypeError):
            AuthStatus(*arguments)


class TestAuthStatusSensitiveInformation(
    AuthStatusTestCase
):
    """
    AuthStatusに秘密情報用フィールドが
    存在しないことを確認する。

    任意の文字列に対する秘密情報検出や
    入力値の厳密な検証は対象外とする。
    """

    def test_sensitive_fields_are_absent(self):
        field_names = {
            item.name
            for item in fields(AuthStatus)
        }

        for name in self.forbidden_fields:
            with self.subTest(field=name):
                self.assertNotIn(
                    name,
                    field_names,
                )

                self.assertFalse(
                    hasattr(self.initial, name)
                )

                self.assertFalse(
                    hasattr(self.authenticated, name)
                )

    def test_sensitive_constructor_arguments_rejected(self):
        arguments = {
            item.name: getattr(
                self.initial,
                item.name,
            )
            for item in fields(AuthStatus)
        }

        for name in self.forbidden_fields:
            with self.subTest(field=name):
                invalid_arguments = {
                    **arguments,
                    name: "DUMMY_SECRET",
                }

                with self.assertRaises(TypeError):
                    AuthStatus(**invalid_arguments)

    def test_sensitive_attribute_assignment_rejected(self):
        for name in self.forbidden_fields:
            with self.subTest(field=name):
                with self.assertRaises(
                    (AttributeError, TypeError)
                ):
                    setattr(
                        self.initial,
                        name,
                        "DUMMY_SECRET",
                    )

                self.assertFalse(
                    hasattr(self.initial, name)
                )

    def test_sensitive_field_names_absent_from_repr(self):
        for status in (
            self.initial,
            self.authenticated,
        ):
            representations = (
                repr(status),
                str(status),
                repr([status]),
                repr({"status": status}),
                f"{status!r}",
                f"{status!s}",
            )

            for name in self.forbidden_fields:
                with self.subTest(field=name):
                    for representation in representations:
                        self.assertNotIn(
                            f"{name}=",
                            representation,
                        )


class TestAuthStatusStates(AuthStatusTestCase):
    """
    認証状態通知用データモデルによる
    各状態の表現を確認する。

    実際の状態遷移、認証可否の判断、
    永続化および排他制御は対象外とする。
    """

    def test_initial_status(self):
        status = self.initial

        self.assertEqual(status.schema_version, 1)

        self.assertIs(
            status.state,
            AuthState.UNINITIALIZED,
        )

        self.assertIs(
            status.operation_state,
            OperationState.IDLE,
        )

        self.assertIs(
            status.persistence_state,
            PersistenceState.NOT_APPLICABLE,
        )

        self.assertIs(
            status.ownership_state,
            OwnershipState.NOT_ACQUIRED,
        )

        self.assertIs(status.authenticated, False)

        self.assertIsNone(status.user_id)
        self.assertIsNone(status.login)
        self.assertIsNone(status.display_name)
        self.assertIsNone(status.generation)
        self.assertIsNone(status.validated_at)
        self.assertIsNone(status.expires_at)

        self.assertEqual(
            status.updated_at,
            1796000000,
        )

        self.assertIs(
            status.persistence_pending,
            False,
        )

        self.assertIs(
            status.reauthentication_required,
            False,
        )

        self.assertIsNone(status.error_code)

    def test_unauthenticated_status(self):
        status = self.unauthenticated

        self.assertIs(
            status.state,
            AuthState.UNAUTHENTICATED,
        )

        self.assertIs(
            status.ownership_state,
            OwnershipState.OWNED,
        )

        self.assertIs(status.authenticated, False)
        self.assertIsNone(status.generation)
        self.assertIsNone(status.user_id)
        self.assertIsNone(status.error_code)

    def test_authorizing_status(self):
        status = replace(
            self.unauthenticated,
            operation_state=OperationState.AUTHORIZING,
            updated_at=1796000010,
        )

        self.assertIs(
            status.state,
            AuthState.UNAUTHENTICATED,
        )

        self.assertIs(
            status.operation_state,
            OperationState.AUTHORIZING,
        )

        self.assertIs(status.authenticated, False)
        self.assertIsNone(status.generation)
        self.assertIsNone(status.error_code)

    def test_unverified_status(self):
        status = self.unverified

        self.assertIs(
            status.state,
            AuthState.UNVERIFIED,
        )

        self.assertIs(
            status.operation_state,
            OperationState.VALIDATING,
        )

        self.assertIs(
            status.persistence_state,
            PersistenceState.SYNCED,
        )

        self.assertIs(status.authenticated, False)
        self.assertEqual(status.generation, 1)

        self.assertIsNone(status.user_id)
        self.assertIsNone(status.login)
        self.assertIsNone(status.validated_at)

    def test_authenticated_status(self):
        status = self.authenticated

        self.assertIs(
            status.state,
            AuthState.AUTHENTICATED,
        )

        self.assertIs(
            status.operation_state,
            OperationState.IDLE,
        )

        self.assertIs(
            status.persistence_state,
            PersistenceState.SYNCED,
        )

        self.assertIs(
            status.ownership_state,
            OwnershipState.OWNED,
        )

        self.assertIs(status.authenticated, True)

        self.assertEqual(
            status.user_id,
            "123456789",
        )

        self.assertEqual(
            status.login,
            "example_user",
        )

        self.assertEqual(
            status.display_name,
            "Example User",
        )

        self.assertEqual(status.generation, 1)

        self.assertEqual(
            status.validated_at,
            1796000003,
        )

        self.assertEqual(
            status.expires_at,
            1796014400,
        )

        self.assertEqual(
            status.updated_at,
            1796000003,
        )

        self.assertIs(
            status.persistence_pending,
            False,
        )

        self.assertIs(
            status.reauthentication_required,
            False,
        )

        self.assertIsNone(status.error_code)

    def test_refreshing_status(self):
        status = replace(
            self.authenticated,
            operation_state=OperationState.REFRESHING,
            updated_at=1796000100,
        )

        self.assertIs(
            status.state,
            AuthState.AUTHENTICATED,
        )

        self.assertIs(
            status.operation_state,
            OperationState.REFRESHING,
        )

        self.assertIs(status.authenticated, True)
        self.assertEqual(status.generation, 1)

    def test_degraded_status(self):
        for authenticated in (True, False):
            with self.subTest(
                authenticated=authenticated
            ):
                status = replace(
                    self.authenticated,
                    state=AuthState.DEGRADED,
                    authenticated=authenticated,
                    error_code=AuthErrorCode.NETWORK_ERROR,
                    updated_at=1796000200,
                )

                self.assertIs(
                    status.state,
                    AuthState.DEGRADED,
                )

                self.assertIs(
                    status.authenticated,
                    authenticated,
                )

                self.assertIs(
                    status.error_code,
                    AuthErrorCode.NETWORK_ERROR,
                )

    def test_pending_persistence_status(self):
        status = replace(
            self.authenticated,
            state=AuthState.DEGRADED,
            operation_state=OperationState.PERSISTING,
            persistence_state=PersistenceState.PENDING,
            authenticated=False,
            generation=2,
            validated_at=None,
            persistence_pending=True,
            error_code=AuthErrorCode.STORAGE_WRITE_FAILED,
            updated_at=1796000300,
        )

        self.assertIs(
            status.persistence_state,
            PersistenceState.PENDING,
        )

        self.assertIs(
            status.operation_state,
            OperationState.PERSISTING,
        )

        self.assertIs(
            status.persistence_pending,
            True,
        )

        self.assertIs(status.authenticated, False)
        self.assertEqual(status.generation, 2)
        self.assertIsNone(status.validated_at)

    def test_uncertain_persistence_status(self):
        status = replace(
            self.authenticated,
            state=AuthState.DEGRADED,
            operation_state=OperationState.PERSISTING,
            persistence_state=PersistenceState.UNCERTAIN,
            authenticated=False,
            generation=2,
            validated_at=None,
            persistence_pending=True,
            error_code=AuthErrorCode.STORAGE_UNCERTAIN,
            updated_at=1796000301,
        )

        self.assertIs(
            status.persistence_state,
            PersistenceState.UNCERTAIN,
        )

        self.assertIs(
            status.persistence_pending,
            True,
        )

        self.assertIs(
            status.error_code,
            AuthErrorCode.STORAGE_UNCERTAIN,
        )

        self.assertIs(status.authenticated, False)

    def test_failed_persistence_status(self):
        status = replace(
            self.unauthenticated,
            state=AuthState.BLOCKED,
            persistence_state=PersistenceState.FAILED,
            error_code=AuthErrorCode.STORAGE_WRITE_FAILED,
            updated_at=1796000302,
        )

        self.assertIs(
            status.persistence_state,
            PersistenceState.FAILED,
        )

        self.assertIs(
            status.state,
            AuthState.BLOCKED,
        )

        self.assertIs(
            status.error_code,
            AuthErrorCode.STORAGE_WRITE_FAILED,
        )

        self.assertIs(status.authenticated, False)

    def test_ownership_failure_statuses(self):
        cases = (
            (
                OwnershipState.BUSY,
                AuthErrorCode.LOCK_BUSY,
            ),
            (
                OwnershipState.ERROR,
                AuthErrorCode.LOCK_ERROR,
            ),
        )

        for ownership, error_code in cases:
            with self.subTest(ownership=ownership):
                status = replace(
                    self.initial,
                    state=AuthState.BLOCKED,
                    ownership_state=ownership,
                    error_code=error_code,
                    updated_at=1796000400,
                )

                self.assertIs(
                    status.state,
                    AuthState.BLOCKED,
                )

                self.assertIs(
                    status.ownership_state,
                    ownership,
                )

                self.assertIs(
                    status.error_code,
                    error_code,
                )

                self.assertIs(
                    status.authenticated,
                    False,
                )

    def test_reauthentication_required_status(self):
        status = replace(
            self.authenticated,
            state=AuthState.REAUTHENTICATION_REQUIRED,
            authenticated=False,
            reauthentication_required=True,
            error_code=AuthErrorCode.REFRESH_TOKEN_INVALID,
            updated_at=1796000500,
        )

        self.assertIs(
            status.state,
            AuthState.REAUTHENTICATION_REQUIRED,
        )

        self.assertIs(
            status.reauthentication_required,
            True,
        )

        self.assertIs(
            status.error_code,
            AuthErrorCode.REFRESH_TOKEN_INVALID,
        )

        self.assertIs(status.authenticated, False)

    def test_error_code_representation(self):
        self.assertIsNone(
            self.initial.error_code
        )

        for error_code in AuthErrorCode:
            with self.subTest(error_code=error_code):
                status = replace(
                    self.initial,
                    error_code=error_code,
                )

                self.assertIs(
                    status.error_code,
                    error_code,
                )

                self.assertIs(
                    type(status.error_code),
                    AuthErrorCode,
                )

        self.assertIsNone(
            self.initial.error_code
        )

    def test_stopped_status(self):
        status = replace(
            self.authenticated,
            state=AuthState.UNVERIFIED,
            operation_state=OperationState.STOPPED,
            ownership_state=OwnershipState.RELEASED,
            authenticated=False,
            updated_at=1796000600,
        )

        self.assertIs(
            status.state,
            AuthState.UNVERIFIED,
        )

        self.assertIs(
            status.operation_state,
            OperationState.STOPPED,
        )

        self.assertIs(
            status.ownership_state,
            OwnershipState.RELEASED,
        )

        self.assertIs(status.authenticated, False)

        self.assertIs(
            status.persistence_state,
            PersistenceState.SYNCED,
        )

        self.assertEqual(status.generation, 1)

        self.assertEqual(
            status.user_id,
            self.authenticated.user_id,
        )

    def test_snapshot_independence(self):
        original_values = {
            item.name: getattr(
                self.authenticated,
                item.name,
            )
            for item in fields(AuthStatus)
        }

        updated = replace(
            self.authenticated,
            state=AuthState.DEGRADED,
            operation_state=OperationState.PERSISTING,
            persistence_state=PersistenceState.PENDING,
            authenticated=False,
            generation=2,
            validated_at=None,
            persistence_pending=True,
            error_code=AuthErrorCode.STORAGE_WRITE_FAILED,
            updated_at=1796000700,
        )

        self.assertIsNot(
            updated,
            self.authenticated,
        )

        self.assertEqual(updated.generation, 2)
        self.assertEqual(self.authenticated.generation, 1)

        self.assertIs(updated.authenticated, False)
        self.assertIs(self.authenticated.authenticated, True)

        for name, original_value in original_values.items():
            with self.subTest(field=name):
                self.assertEqual(
                    getattr(
                        self.authenticated,
                        name,
                    ),
                    original_value,
                )


if __name__ == "__main__":
    unittest.main()
