"""
Twitch Public OAuth認証情報の保存用モデルおよび
安全な永続化処理に関する単体テスト。

実際のTwitch認証情報やネットワーク通信は使用しない。
"""

import json
import unittest
import os
import stat
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path
from unittest.mock import patch

from core.secure_storage import (
    SecureStorageReadError,
    SecureStorageUncertainError,
    SecureStorageUnsafeError,
    SecureStorageWriteError,
)
from twitch.auth_state import (
    AuthErrorCode,
    AuthState,
    AuthStatus,
    OperationState,
    OwnershipState,
    PersistenceState,
)
from twitch.auth_schema import (
    AuthSchemaInvalidError,
    AuthSchemaUnsupportedError,
    encode_auth_status,
    encode_stored_token,
)
from dataclasses import (
    MISSING,
    FrozenInstanceError,
    fields,
    is_dataclass,
    replace,
)
from enum import StrEnum
from typing import get_type_hints

from twitch.public_token_storage import (
    TOKEN_AUTH_METHOD,
    TOKEN_SCHEMA_VERSION,
    TOKEN_TYPE,
    DisconnectState,
    RefreshState,
    RejectionReason,
    StoredToken,
    ValidationState,
    PublicTokenStorage,
    open_public_token_directory_at,
)


# 実装側の定義から自動生成せず、
# 承認済みの保存スキーマを期待値として定義する。

EXPECTED_VALIDATION_STATES = {
    "PENDING": "pending",
    "VERIFIED": "verified",
    "REJECTED": "rejected",
}


EXPECTED_REFRESH_STATES = {
    "IDLE": "idle",
    "IN_PROGRESS": "in_progress",
    "UNCERTAIN": "uncertain",
}


EXPECTED_DISCONNECT_STATES = {
    "NONE": "none",
    "LOCAL_PENDING": "local_pending",
    "REVOKE_PENDING": "revoke_pending",
    "REVOKE_UNCERTAIN": "revoke_uncertain",
}


EXPECTED_REJECTION_REASONS = {
    "ACCESS_TOKEN_INVALID": "access_token_invalid",
    "REFRESH_TOKEN_INVALID": "refresh_token_invalid",
    "SCOPE_MISSING": "scope_missing",
    "CLIENT_MISMATCH": "client_mismatch",
    "USER_MISMATCH": "user_mismatch",
}


class StorageEnumTestCase(unittest.TestCase):
    """
    保存用Enumの共通検証処理。

    各Enumに対して同じ検証基準を適用する。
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
        保存された文字列から正しいEnumを復元できることを
        確認する。
        """

        for name, value in expected_members.items():
            with self.subTest(member=name):
                expected_member = enum_class[name]

                restored_member = enum_class(value)

                self.assertIs(
                    restored_member,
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
        EnumがJSON上で文字列として保存され、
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

                restored_member = enum_class(
                    decoded["state"]
                )

                self.assertIs(
                    restored_member,
                    member,
                )

    def assert_invalid_values_rejected(
        self,
        enum_class,
        expected_members,
    ):
        """
        未定義値、型の異なる値、
        大文字・空白付きの値などを拒否することを確認する。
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


class TestValidationState(StorageEnumTestCase):
    """
    ValidationStateの単体テスト。
    """

    def test_enum_definition(self):
        self.assert_enum_definition(
            ValidationState,
            EXPECTED_VALIDATION_STATES,
        )

    def test_string_enum(self):
        self.assert_string_enum(
            ValidationState,
            EXPECTED_VALIDATION_STATES,
        )

    def test_string_conversion(self):
        self.assert_string_conversion(
            ValidationState,
            EXPECTED_VALIDATION_STATES,
        )

    def test_json_round_trip(self):
        self.assert_json_round_trip(
            ValidationState,
            EXPECTED_VALIDATION_STATES,
        )

    def test_invalid_values_rejected(self):
        self.assert_invalid_values_rejected(
            ValidationState,
            EXPECTED_VALIDATION_STATES,
        )


class TestRefreshState(StorageEnumTestCase):
    """
    RefreshStateの単体テスト。
    """

    def test_enum_definition(self):
        self.assert_enum_definition(
            RefreshState,
            EXPECTED_REFRESH_STATES,
        )

    def test_string_enum(self):
        self.assert_string_enum(
            RefreshState,
            EXPECTED_REFRESH_STATES,
        )

    def test_string_conversion(self):
        self.assert_string_conversion(
            RefreshState,
            EXPECTED_REFRESH_STATES,
        )

    def test_json_round_trip(self):
        self.assert_json_round_trip(
            RefreshState,
            EXPECTED_REFRESH_STATES,
        )

    def test_invalid_values_rejected(self):
        self.assert_invalid_values_rejected(
            RefreshState,
            EXPECTED_REFRESH_STATES,
        )


class TestDisconnectState(StorageEnumTestCase):
    """
    DisconnectStateの単体テスト。
    """

    def test_enum_definition(self):
        self.assert_enum_definition(
            DisconnectState,
            EXPECTED_DISCONNECT_STATES,
        )

    def test_string_enum(self):
        self.assert_string_enum(
            DisconnectState,
            EXPECTED_DISCONNECT_STATES,
        )

    def test_string_conversion(self):
        self.assert_string_conversion(
            DisconnectState,
            EXPECTED_DISCONNECT_STATES,
        )

    def test_json_round_trip(self):
        self.assert_json_round_trip(
            DisconnectState,
            EXPECTED_DISCONNECT_STATES,
        )

    def test_invalid_values_rejected(self):
        self.assert_invalid_values_rejected(
            DisconnectState,
            EXPECTED_DISCONNECT_STATES,
        )


class TestRejectionReason(StorageEnumTestCase):
    """
    RejectionReasonの単体テスト。
    """

    def test_enum_definition(self):
        self.assert_enum_definition(
            RejectionReason,
            EXPECTED_REJECTION_REASONS,
        )

    def test_string_enum(self):
        self.assert_string_enum(
            RejectionReason,
            EXPECTED_REJECTION_REASONS,
        )

    def test_string_conversion(self):
        self.assert_string_conversion(
            RejectionReason,
            EXPECTED_REJECTION_REASONS,
        )

    def test_json_round_trip(self):
        self.assert_json_round_trip(
            RejectionReason,
            EXPECTED_REJECTION_REASONS,
        )

    def test_invalid_values_rejected(self):
        self.assert_invalid_values_rejected(
            RejectionReason,
            EXPECTED_REJECTION_REASONS,
        )


class StoredTokenTestCase(unittest.TestCase):
    """
    StoredTokenの共通テストデータ。

    実際の認証情報は使用せず、
    すべて固定のダミーデータを使用する。
    """

    def setUp(self):
        self.access_token_a = "DUMMY_ACCESS_TOKEN_A"
        self.refresh_token_a = "DUMMY_REFRESH_TOKEN_A"

        self.access_token_b = "DUMMY_ACCESS_TOKEN_B"
        self.refresh_token_b = "DUMMY_REFRESH_TOKEN_B"

        self.pending = StoredToken(
            schema_version=1,
            auth_method="device_code",
            client_id="example_client_id",
            generation=1,
            expected_user_id=None,
            user_id=None,
            login=None,
            access_token=self.access_token_a,
            refresh_token=self.refresh_token_a,
            token_type="bearer",
            scopes=(),
            issued_at=1796000000,
            expires_at=1796014400,
            validated_at=None,
            updated_at=1796000000,
            validation_state=ValidationState.PENDING,
            refresh_state=RefreshState.IDLE,
            disconnect_state=DisconnectState.NONE,
            rejection_reason=None,
        )

        self.verified = replace(
            self.pending,
            expected_user_id="123456789",
            user_id="123456789",
            login="example_user",
            scopes=(
                "user:read:chat",
                "user:write:chat",
            ),
            validated_at=1796000001,
            updated_at=1796000001,
            validation_state=ValidationState.VERIFIED,
        )

        self.in_progress = replace(
            self.verified,
            refresh_state=RefreshState.IN_PROGRESS,
            updated_at=1796000100,
        )

        self.refreshed = replace(
            self.in_progress,
            generation=2,
            user_id=None,
            login=None,
            access_token=self.access_token_b,
            refresh_token=self.refresh_token_b,
            scopes=(),
            issued_at=1796000101,
            expires_at=1796014501,
            validated_at=None,
            updated_at=1796000101,
            validation_state=ValidationState.PENDING,
            refresh_state=RefreshState.IDLE,
            rejection_reason=None,
        )

    def assert_no_token_in_text(self, text):
        """
        ダミートークンが文字列に含まれないことを確認する。
        """

        for token in (
            self.access_token_a,
            self.refresh_token_a,
            self.access_token_b,
            self.refresh_token_b,
        ):
            self.assertNotIn(token, text)


class TestStoredTokenConstants(unittest.TestCase):
    """
    保存用定数の単体テスト。
    """

    def test_schema_version(self):
        self.assertIs(type(TOKEN_SCHEMA_VERSION), int)
        self.assertEqual(TOKEN_SCHEMA_VERSION, 1)

    def test_auth_method(self):
        self.assertIs(type(TOKEN_AUTH_METHOD), str)
        self.assertEqual(TOKEN_AUTH_METHOD, "device_code")

    def test_token_type(self):
        self.assertIs(type(TOKEN_TYPE), str)
        self.assertEqual(TOKEN_TYPE, "bearer")


class TestStoredTokenStructure(StoredTokenTestCase):
    """
    StoredTokenの構造、型、変更不能性を確認する。
    """

    def test_is_dataclass(self):
        self.assertTrue(is_dataclass(StoredToken))
        self.assertTrue(is_dataclass(self.pending))

    def test_field_names(self):
        expected_fields = (
            "schema_version",
            "auth_method",
            "client_id",
            "generation",
            "expected_user_id",
            "user_id",
            "login",
            "access_token",
            "refresh_token",
            "token_type",
            "scopes",
            "issued_at",
            "expires_at",
            "validated_at",
            "updated_at",
            "validation_state",
            "refresh_state",
            "disconnect_state",
            "rejection_reason",
        )

        actual_fields = tuple(
            item.name
            for item in fields(StoredToken)
        )

        self.assertEqual(actual_fields, expected_fields)
        self.assertEqual(len(actual_fields), 19)

    def test_field_types(self):
        expected_types = {
            "schema_version": int,
            "auth_method": str,
            "client_id": str,
            "generation": int,
            "expected_user_id": str | None,
            "user_id": str | None,
            "login": str | None,
            "access_token": str,
            "refresh_token": str,
            "token_type": str,
            "scopes": tuple[str, ...],
            "issued_at": int,
            "expires_at": int,
            "validated_at": int | None,
            "updated_at": int,
            "validation_state": ValidationState,
            "refresh_state": RefreshState,
            "disconnect_state": DisconnectState,
            "rejection_reason": RejectionReason | None,
        }

        self.assertEqual(
            get_type_hints(StoredToken),
            expected_types,
        )

    def test_all_fields_are_keyword_only(self):
        for item in fields(StoredToken):
            with self.subTest(field=item.name):
                self.assertTrue(item.kw_only)

    def test_all_fields_are_required(self):
        for item in fields(StoredToken):
            with self.subTest(field=item.name):
                self.assertIs(item.default, MISSING)
                self.assertIs(item.default_factory, MISSING)

    def test_slots_enabled(self):
        self.assertFalse(
            hasattr(self.pending, "__dict__")
        )

        self.assertEqual(
            set(StoredToken.__slots__),
            {
                item.name
                for item in fields(StoredToken)
            },
        )

    def test_existing_field_modification_rejected(self):
        for item in fields(StoredToken):
            with self.subTest(field=item.name):
                original_value = getattr(
                    self.pending,
                    item.name,
                )

                with self.assertRaises(FrozenInstanceError):
                    setattr(
                        self.pending,
                        item.name,
                        original_value,
                    )

    def test_additional_attribute_rejected(self):
        with self.assertRaises(
            (AttributeError, TypeError)
        ):
            self.pending.unexpected_attribute = "invalid"

        self.assertFalse(
            hasattr(
                self.pending,
                "unexpected_attribute",
            )
        )

    def test_missing_required_arguments_rejected(self):
        complete_arguments = {
            item.name: getattr(
                self.pending,
                item.name,
            )
            for item in fields(StoredToken)
        }

        for name in complete_arguments:
            with self.subTest(field=name):
                incomplete_arguments = {
                    key: value
                    for key, value in complete_arguments.items()
                    if key != name
                }

                with self.assertRaises(TypeError):
                    StoredToken(**incomplete_arguments)

    def test_positional_arguments_rejected(self):
        arguments = tuple(
            getattr(self.pending, item.name)
            for item in fields(StoredToken)
        )

        with self.assertRaises(TypeError):
            StoredToken(*arguments)


class TestStoredTokenSensitiveInformation(
    StoredTokenTestCase
):
    """
    StoredTokenの通常の文字列表現に
    トークンが含まれないことを確認する。
    """

    def test_access_token_repr_disabled(self):
        field_map = {
            item.name: item
            for item in fields(StoredToken)
        }

        self.assertFalse(
            field_map["access_token"].repr
        )

        self.assertEqual(
            self.pending.access_token,
            self.access_token_a,
        )

    def test_refresh_token_repr_disabled(self):
        field_map = {
            item.name: item
            for item in fields(StoredToken)
        }

        self.assertFalse(
            field_map["refresh_token"].repr
        )

        self.assertEqual(
            self.pending.refresh_token,
            self.refresh_token_a,
        )

    def test_repr_excludes_tokens(self):
        for name, token in (
            ("pending", self.pending),
            ("verified", self.verified),
            ("in_progress", self.in_progress),
            ("refreshed", self.refreshed),
        ):
            with self.subTest(state=name):
                representation = repr(token)

                self.assert_no_token_in_text(
                    representation
                )

                self.assertNotIn(
                    "access_token=",
                    representation,
                )

                self.assertNotIn(
                    "refresh_token=",
                    representation,
                )

    def test_str_excludes_tokens(self):
        for name, token in (
            ("pending", self.pending),
            ("verified", self.verified),
            ("in_progress", self.in_progress),
            ("refreshed", self.refreshed),
        ):
            with self.subTest(state=name):
                self.assert_no_token_in_text(
                    str(token)
                )

    def test_container_and_formatted_repr_exclude_tokens(self):
        for name, token in (
            ("pending", self.pending),
            ("refreshed", self.refreshed),
        ):
            with self.subTest(state=name):
                representations = (
                    repr([token]),
                    repr({"token": token}),
                    f"{token!r}",
                    f"{token!s}",
                    f"{token}",
                )

                for representation in representations:
                    self.assert_no_token_in_text(
                        representation
                    )


class TestStoredTokenStates(StoredTokenTestCase):
    """
    保存用データモデルによる各状態の表現を確認する。

    状態遷移の許可・禁止を検証するテストではない。
    実際の状態遷移制御はTokenManagerの責務とする。
    """

    def test_initial_pending_token(self):
        token = self.pending

        self.assertEqual(token.schema_version, 1)
        self.assertEqual(token.auth_method, "device_code")
        self.assertEqual(token.client_id, "example_client_id")
        self.assertEqual(token.generation, 1)

        self.assertIsNone(token.expected_user_id)
        self.assertIsNone(token.user_id)
        self.assertIsNone(token.login)

        self.assertEqual(
            token.access_token,
            self.access_token_a,
        )

        self.assertEqual(
            token.refresh_token,
            self.refresh_token_a,
        )

        self.assertEqual(token.token_type, "bearer")
        self.assertEqual(token.scopes, ())

        self.assertEqual(token.issued_at, 1796000000)
        self.assertEqual(token.expires_at, 1796014400)
        self.assertIsNone(token.validated_at)
        self.assertEqual(token.updated_at, 1796000000)

        self.assertIs(
            token.validation_state,
            ValidationState.PENDING,
        )

        self.assertIs(
            token.refresh_state,
            RefreshState.IDLE,
        )

        self.assertIs(
            token.disconnect_state,
            DisconnectState.NONE,
        )

        self.assertIsNone(token.rejection_reason)

    def test_verified_token(self):
        token = self.verified

        self.assertIsNot(token, self.pending)
        self.assertEqual(token.generation, 1)

        self.assertEqual(
            token.expected_user_id,
            "123456789",
        )

        self.assertEqual(
            token.user_id,
            token.expected_user_id,
        )

        self.assertEqual(token.login, "example_user")

        self.assertEqual(
            token.scopes,
            (
                "user:read:chat",
                "user:write:chat",
            ),
        )

        self.assertEqual(token.validated_at, 1796000001)

        self.assertIs(
            token.validation_state,
            ValidationState.VERIFIED,
        )

        self.assertIsNone(token.rejection_reason)

    def test_verification_preserves_original_token(self):
        self.assertIs(
            self.pending.validation_state,
            ValidationState.PENDING,
        )

        self.assertIsNone(self.pending.expected_user_id)
        self.assertIsNone(self.pending.user_id)
        self.assertIsNone(self.pending.login)
        self.assertIsNone(self.pending.validated_at)
        self.assertEqual(self.pending.scopes, ())

        self.assertEqual(
            self.pending.access_token,
            self.verified.access_token,
        )

        self.assertEqual(
            self.pending.refresh_token,
            self.verified.refresh_token,
        )

        self.assertEqual(
            self.pending.generation,
            self.verified.generation,
        )

    def test_refresh_in_progress(self):
        self.assertIs(
            self.in_progress.refresh_state,
            RefreshState.IN_PROGRESS,
        )

        self.assertEqual(
            self.in_progress.generation,
            self.verified.generation,
        )

        self.assertEqual(
            self.in_progress.access_token,
            self.verified.access_token,
        )

        self.assertEqual(
            self.in_progress.refresh_token,
            self.verified.refresh_token,
        )

        self.assertIs(
            self.verified.refresh_state,
            RefreshState.IDLE,
        )

    def test_refreshed_generation(self):
        self.assertEqual(
            self.refreshed.generation,
            self.in_progress.generation + 1,
        )

        self.assertEqual(self.refreshed.generation, 2)

        self.assertEqual(
            self.refreshed.access_token,
            self.access_token_b,
        )

        self.assertEqual(
            self.refreshed.refresh_token,
            self.refresh_token_b,
        )

        self.assertNotEqual(
            self.refreshed.access_token,
            self.in_progress.access_token,
        )

        self.assertNotEqual(
            self.refreshed.refresh_token,
            self.in_progress.refresh_token,
        )

    def test_refresh_preserves_expected_user_id(self):
        self.assertEqual(
            self.refreshed.expected_user_id,
            "123456789",
        )

        self.assertEqual(
            self.refreshed.expected_user_id,
            self.in_progress.expected_user_id,
        )

        self.assertIsNone(self.refreshed.user_id)
        self.assertIsNone(self.refreshed.login)

    def test_refresh_resets_validation_information(self):
        token = self.refreshed

        self.assertIs(
            token.validation_state,
            ValidationState.PENDING,
        )

        self.assertIs(
            token.refresh_state,
            RefreshState.IDLE,
        )

        self.assertIs(
            token.disconnect_state,
            DisconnectState.NONE,
        )

        self.assertIsNone(token.validated_at)
        self.assertIsNone(token.rejection_reason)
        self.assertEqual(token.scopes, ())

        self.assertEqual(token.issued_at, 1796000101)
        self.assertEqual(token.expires_at, 1796014501)
        self.assertEqual(token.updated_at, 1796000101)

    def test_refresh_preserves_previous_generation(self):
        self.assertEqual(self.in_progress.generation, 1)
        self.assertEqual(self.verified.generation, 1)

        self.assertEqual(
            self.in_progress.access_token,
            self.access_token_a,
        )

        self.assertEqual(
            self.in_progress.refresh_token,
            self.refresh_token_a,
        )

        self.assertIs(
            self.in_progress.refresh_state,
            RefreshState.IN_PROGRESS,
        )

        self.assertIs(
            self.in_progress.validation_state,
            ValidationState.VERIFIED,
        )

        self.assertEqual(
            self.in_progress.user_id,
            "123456789",
        )

    def test_uncertain_refresh_state(self):
        uncertain = replace(
            self.in_progress,
            refresh_state=RefreshState.UNCERTAIN,
            updated_at=1796000200,
        )

        self.assertIs(
            uncertain.refresh_state,
            RefreshState.UNCERTAIN,
        )

        self.assertEqual(
            uncertain.generation,
            self.in_progress.generation,
        )

        self.assertEqual(
            uncertain.refresh_token,
            self.in_progress.refresh_token,
        )

        self.assertIs(
            self.in_progress.refresh_state,
            RefreshState.IN_PROGRESS,
        )

    def test_rejection_reasons(self):
        for reason in RejectionReason:
            with self.subTest(reason=reason):
                rejected = replace(
                    self.refreshed,
                    validation_state=ValidationState.REJECTED,
                    rejection_reason=reason,
                    updated_at=1796000300,
                )

                self.assertIs(
                    rejected.validation_state,
                    ValidationState.REJECTED,
                )

                self.assertIs(
                    rejected.rejection_reason,
                    reason,
                )

                self.assertEqual(
                    rejected.generation,
                    self.refreshed.generation,
                )

                self.assertIsNone(
                    self.refreshed.rejection_reason
                )

    def test_local_disconnect_state(self):
        disconnecting = replace(
            self.verified,
            disconnect_state=DisconnectState.LOCAL_PENDING,
            updated_at=1796000400,
        )

        self.assertIs(
            disconnecting.disconnect_state,
            DisconnectState.LOCAL_PENDING,
        )

        self.assertIs(
            self.verified.disconnect_state,
            DisconnectState.NONE,
        )

        self.assertEqual(
            disconnecting.generation,
            self.verified.generation,
        )

    def test_revocation_states(self):
        for state in (
            DisconnectState.REVOKE_PENDING,
            DisconnectState.REVOKE_UNCERTAIN,
        ):
            with self.subTest(state=state):
                disconnecting = replace(
                    self.verified,
                    disconnect_state=state,
                    updated_at=1796000500,
                )

                self.assertIs(
                    disconnecting.disconnect_state,
                    state,
                )

                self.assertEqual(
                    disconnecting.generation,
                    self.verified.generation,
                )

                self.assertIs(
                    self.verified.disconnect_state,
                    DisconnectState.NONE,
                )


class TestPublicTokenDirectory(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="avb-public-dir-test-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.root_fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, self.root_fd)
        self.tokens = self.root / "tokens"
        self.public = self.tokens / "public"

    def open_directory(self, create=False):
        fd = open_public_token_directory_at(self.root_fd, create=create)
        if fd is not None:
            self.addCleanup(os.close, fd)
        return fd

    def test_missing_directory_is_read_only(self):
        self.assertIsNone(self.open_directory())
        self.assertFalse(self.tokens.exists())
        self.tokens.mkdir(mode=0o755)
        self.tokens.chmod(0o755)
        self.assertIsNone(self.open_directory())
        self.assertFalse(self.public.exists())
        self.assertEqual(stat.S_IMODE(self.tokens.stat().st_mode), 0o755)

    def test_create_private_directories_and_reopen(self):
        fd = self.open_directory(create=True)
        self.assertIsNotNone(fd)
        self.assertEqual(stat.S_IMODE(self.tokens.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.public.stat().st_mode), 0o700)
        self.assertEqual(os.fstat(fd).st_ino, self.public.stat().st_ino)
        self.assertFalse(os.get_inheritable(fd))
        reopened = self.open_directory()
        self.assertEqual(os.fstat(reopened).st_ino, os.fstat(fd).st_ino)
        self.assertEqual(os.fstat(self.root_fd).st_ino, self.root.stat().st_ino)

    def test_existing_parent_and_legacy_files_preserved(self):
        self.tokens.mkdir(mode=0o755)
        self.tokens.chmod(0o755)
        legacy = self.tokens / "user_token.json"
        legacy.write_bytes(b"synthetic legacy data")
        legacy.chmod(0o640)
        old = legacy.stat()
        self.open_directory(create=True)
        self.open_directory(create=True)
        self.assertEqual(stat.S_IMODE(self.tokens.stat().st_mode), 0o755)
        self.assertEqual(legacy.read_bytes(), b"synthetic legacy data")
        now = legacy.stat()
        self.assertEqual((old.st_ino, old.st_mode, old.st_mtime_ns),
                         (now.st_ino, now.st_mode, now.st_mtime_ns))
        self.assertEqual(list(self.public.iterdir()), [])

    def test_unsafe_directory_permissions_are_not_repaired(self):
        self.root.chmod(0o775)
        for create in (False, True):
            with self.subTest(level="root", create=create):
                with self.assertRaises(SecureStorageUnsafeError):
                    self.open_directory(create=create)
        self.assertFalse(self.tokens.exists())
        self.root.chmod(0o700)
        self.tokens.mkdir(mode=0o700)
        self.tokens.chmod(0o775)
        for create in (False, True):
            with self.subTest(level="tokens", create=create):
                with self.assertRaises(SecureStorageUnsafeError):
                    self.open_directory(create=create)
        self.assertFalse(self.public.exists())
        self.assertEqual(stat.S_IMODE(self.tokens.stat().st_mode), 0o775)
        self.tokens.chmod(0o755)
        self.public.mkdir(mode=0o700)
        self.public.chmod(0o755)
        for create in (False, True):
            with self.subTest(level="public", create=create):
                with self.assertRaises(SecureStorageUnsafeError):
                    self.open_directory(create=create)
        self.assertEqual(stat.S_IMODE(self.public.stat().st_mode), 0o755)

    def test_links_and_non_directories_are_not_absence(self):
        other = self.root / "other"
        other.mkdir(mode=0o700)
        for target in (other, self.root / "missing"):
            self.tokens.symlink_to(target, target_is_directory=True)
            for create in (False, True):
                with self.assertRaises(SecureStorageUnsafeError):
                    self.open_directory(create=create)
            self.tokens.unlink()
        self.tokens.write_bytes(b"not a directory")
        for create in (False, True):
            with self.assertRaises(SecureStorageUnsafeError):
                self.open_directory(create=create)
        self.tokens.unlink()
        self.tokens.mkdir(mode=0o700)
        for target in (other, self.root / "missing"):
            self.public.symlink_to(target, target_is_directory=True)
            for create in (False, True):
                with self.assertRaises(SecureStorageUnsafeError):
                    self.open_directory(create=create)
            self.public.unlink()
        self.public.write_bytes(b"not a directory")
        for create in (False, True):
            with self.assertRaises(SecureStorageUnsafeError):
                self.open_directory(create=create)
        self.assertEqual(list(other.iterdir()), [])

    def test_invalid_root_descriptor_and_create_flag(self):
        for fd in (-1, True, "bad", None):
            with self.subTest(fd=fd):
                with self.assertRaises(SecureStorageUnsafeError):
                    open_public_token_directory_at(fd, create=True)
        with self.assertRaises(SecureStorageUnsafeError):
            open_public_token_directory_at(self.root_fd, create=1)
        closed = os.dup(self.root_fd)
        os.close(closed)
        with self.assertRaises(SecureStorageReadError):
            open_public_token_directory_at(closed)
        self.assertFalse(self.tokens.exists())

    def test_directory_io_error_is_not_absence(self):
        self.tokens.mkdir(mode=0o755)
        self.tokens.chmod(0o755)
        with patch("twitch.public_token_storage.os.stat", side_effect=PermissionError("synthetic")):
            with self.assertRaises(SecureStorageReadError):
                self.open_directory()
        with patch("twitch.public_token_storage.os.open", side_effect=PermissionError("synthetic")):
            with self.assertRaises(SecureStorageReadError):
                self.open_directory()
        self.assertFalse(self.public.exists())

    def test_directory_creation_and_sync_errors(self):
        with patch("twitch.public_token_storage.os.mkdir", side_effect=OSError("synthetic")):
            with self.assertRaises(SecureStorageWriteError):
                self.open_directory(create=True)
        self.assertFalse(self.tokens.exists())
        with patch("twitch.public_token_storage.os.fsync", side_effect=OSError("synthetic")):
            with self.assertRaises(SecureStorageUncertainError):
                self.open_directory(create=True)
        self.assertTrue(self.tokens.is_dir())
        self.assertFalse(self.public.exists())
        self.open_directory(create=True)
        self.assertTrue(self.public.is_dir())

    def test_repeated_open_and_error_no_descriptor_leak(self):
        fd_dir = Path("/proc/self/fd")
        count = len(list(fd_dir.iterdir()))
        for _ in range(8):
            fd = open_public_token_directory_at(self.root_fd, create=True)
            os.close(fd)
            fd = open_public_token_directory_at(self.root_fd)
            os.close(fd)
            self.public.chmod(0o755)
            with self.assertRaises(SecureStorageUnsafeError):
                open_public_token_directory_at(self.root_fd)
            self.public.chmod(0o700)
        self.assertEqual(len(list(fd_dir.iterdir())), count)


class TestPublicTokenStorage(StoredTokenTestCase):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory(prefix="avb-public-storage-test-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        root_fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, root_fd)
        self.directory_fd = open_public_token_directory_at(root_fd, create=True)
        self.addCleanup(os.close, self.directory_fd)
        self.public = self.root / "tokens" / "public"
        self.token_path = self.public / "user_token.json"
        self.status_path = self.public / "auth_status.json"
        self.storage = PublicTokenStorage(self.directory_fd)
        self.status = AuthStatus(
            schema_version=1,
            state=AuthState.AUTHENTICATED,
            operation_state=OperationState.IDLE,
            persistence_state=PersistenceState.SYNCED,
            ownership_state=OwnershipState.OWNED,
            authenticated=True,
            user_id="123456789",
            login="example_user",
            display_name="Example User",
            generation=1,
            validated_at=1796000001,
            expires_at=1796014400,
            updated_at=1796000001,
            persistence_pending=False,
            reauthentication_required=False,
            error_code=None,
        )

    def records(self):
        return (
            (self.token_path, self.pending, self.storage.load_stored_token,
             self.storage.save_stored_token, self.storage.delete_stored_token, encode_stored_token),
            (self.status_path, self.status, self.storage.load_auth_status,
             self.storage.save_auth_status, self.storage.delete_auth_status, encode_auth_status),
        )

    def write_raw(self, path, data):
        path.write_bytes(data)
        path.chmod(0o600)

    def test_absent_and_delete_missing(self):
        for path, _, load, _, delete, _ in self.records():
            with self.subTest(file=path.name):
                self.assertIsNone(load())
                self.assertIs(delete(), False)
        self.assertEqual(list(self.public.iterdir()), [])

    def test_token_generations_and_status_round_trip(self):
        for token in (self.pending, self.verified, self.in_progress, self.refreshed,
                      replace(self.in_progress, refresh_state=RefreshState.UNCERTAIN),
                      replace(self.pending, validation_state=ValidationState.REJECTED,
                              rejection_reason=RejectionReason.ACCESS_TOKEN_INVALID)):
            self.assertIsNone(self.storage.save_stored_token(token))
            self.assertEqual(self.storage.load_stored_token(), token)
            self.assertEqual(self.token_path.read_bytes(), encode_stored_token(token))
            self.assertEqual(stat.S_IMODE(self.token_path.stat().st_mode), 0o600)
            self.assertEqual(self.token_path.stat().st_nlink, 1)
        for status in (self.status, replace(self.status, state=AuthState.DEGRADED,
                            persistence_state=PersistenceState.PENDING, persistence_pending=True,
                            error_code=AuthErrorCode.STORAGE_WRITE_FAILED)):
            self.assertIsNone(self.storage.save_auth_status(status))
            self.assertEqual(self.storage.load_auth_status(), status)
            self.assertEqual(self.status_path.read_bytes(), encode_auth_status(status))
            self.assertEqual(stat.S_IMODE(self.status_path.stat().st_mode), 0o600)
            self.assertEqual(self.status_path.stat().st_nlink, 1)
        self.assertEqual({p.name for p in self.public.iterdir()}, {"user_token.json", "auth_status.json"})

    def test_independent_files_and_legacy_records(self):
        parent = self.public.parent
        legacy = {name: b"synthetic legacy" for name in (
            "user_token.json", "auth_status.json", "user_token.json.reauth-backup")}
        for name, data in legacy.items():
            self.write_raw(parent / name, data)
        old = {name: (parent / name).stat() for name in legacy}
        self.storage.save_stored_token(self.pending)
        self.storage.save_auth_status(self.status)
        self.assertIs(self.storage.delete_stored_token(), True)
        self.assertEqual(self.storage.load_auth_status(), self.status)
        self.assertIsNone(self.storage.load_stored_token())
        self.storage.save_stored_token(self.verified)
        self.assertIs(self.storage.delete_auth_status(), True)
        self.assertEqual(self.storage.load_stored_token(), self.verified)
        self.assertIsNone(self.storage.load_auth_status())
        for name, data in legacy.items():
            path = parent / name
            self.assertEqual(path.read_bytes(), data)
            self.assertEqual(path.stat().st_mode, old[name].st_mode)
            self.assertEqual(path.stat().st_ino, old[name].st_ino)

    def test_invalid_model_never_starts_write(self):
        for path, value, _, save, _, _ in self.records():
            with self.subTest(file=path.name):
                bad = replace(value, schema_version=0)
                with patch("twitch.public_token_storage.write_private_bytes_at") as write:
                    with self.assertRaises(AuthSchemaInvalidError):
                        save(bad)
                    write.assert_not_called()
                self.assertFalse(path.exists())
                save(value)
                original = path.read_bytes()
                with self.assertRaises(AuthSchemaUnsupportedError):
                    save(replace(value, schema_version=2))
                self.assertEqual(path.read_bytes(), original)

    def test_malformed_and_unsupported_files_are_not_absence(self):
        for path, value, load, _, _, encode in self.records():
            for raw, exception in ((b"", AuthSchemaInvalidError),
                                   (b"{", AuthSchemaInvalidError),
                                   (b"{}", AuthSchemaInvalidError),
                                   (encode(value).replace(b'"schema_version": 1', b'"schema_version": 2'), AuthSchemaUnsupportedError)):
                with self.subTest(file=path.name, exception=exception.__name__):
                    self.write_raw(path, raw)
                    with self.assertRaises(exception):
                        load()
                    self.assertEqual(path.read_bytes(), raw)

    def test_explicit_save_can_replace_safe_corrupt_file(self):
        for path, value, load, save, _, _ in self.records():
            self.write_raw(path, b"not json")
            with self.assertRaises(AuthSchemaInvalidError):
                load()
            save(value)
            self.assertEqual(load(), value)

    def test_unsafe_targets_rejected_for_all_operations(self):
        for path, value, load, save, delete, _ in self.records():
            self.write_raw(path, b"synthetic unsafe data")
            path.chmod(0o644)
            for operation in (load, lambda: save(value), delete):
                with self.assertRaises(SecureStorageUnsafeError):
                    operation()
            self.assertEqual(path.read_bytes(), b"synthetic unsafe data")
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o644)
            path.unlink()
            outside = self.root / "other"
            self.write_raw(outside, b"outside")
            path.symlink_to(outside)
            with self.assertRaises((SecureStorageReadError, SecureStorageUnsafeError)):
                load()
            for operation in (lambda: save(value), delete):
                with self.assertRaises(SecureStorageUnsafeError):
                    operation()
            self.assertTrue(path.is_symlink())
            self.assertEqual(outside.read_bytes(), b"outside")
            path.unlink()
            os.link(outside, path)
            for operation in (load, lambda: save(value), delete):
                with self.assertRaises(SecureStorageUnsafeError):
                    operation()
            self.assertEqual(outside.stat().st_nlink, 2)
            path.unlink()
            outside.unlink()

    def test_low_level_errors_propagated_without_retry(self):
        for path, value, load, save, delete, _ in self.records():
            for method, operation, errors in (
                ("read_private_bytes_at", load, (SecureStorageReadError, SecureStorageUnsafeError)),
                ("write_private_bytes_at", lambda: save(value), (SecureStorageWriteError, SecureStorageUncertainError, SecureStorageUnsafeError)),
                ("delete_private_file_at", delete, (SecureStorageUncertainError, SecureStorageUnsafeError)),
            ):
                for cls in errors:
                    with self.subTest(file=path.name, method=method, error=cls.__name__):
                        error = cls("synthetic failure")
                        with patch("twitch.public_token_storage." + method, side_effect=error) as call:
                            with self.assertRaises(cls) as caught:
                                operation()
                            self.assertIs(caught.exception, error)
                            call.assert_called_once()
                            self.assertEqual(call.call_args.args[:2], (self.directory_fd, path.name))
        self.assertEqual(list(self.public.iterdir()), [])

    def test_borrowed_fd_and_revalidation(self):
        for bad in (-1, True, None):
            with self.assertRaises(SecureStorageUnsafeError):
                PublicTokenStorage(bad)
        self.public.chmod(0o755)
        try:
            with self.assertRaises(SecureStorageUnsafeError):
                PublicTokenStorage(self.directory_fd)
            for _, value, load, save, delete, _ in self.records():
                for operation in (load, lambda: save(value), delete):
                    with self.assertRaises(SecureStorageUnsafeError):
                        operation()
        finally:
            self.public.chmod(0o700)
        storage = PublicTokenStorage(self.directory_fd)
        del storage
        self.assertEqual(os.fstat(self.directory_fd).st_ino, self.public.stat().st_ino)
        self.storage.save_stored_token(self.pending)
        self.assertEqual(self.storage.load_stored_token(), self.pending)

    def test_repeated_operations_no_fd_leak(self):
        fd_dir = Path("/proc/self/fd")
        count = len(list(fd_dir.iterdir()))
        for _ in range(8):
            for _, value, load, save, delete, _ in self.records():
                save(value)
                self.assertEqual(load(), value)
                self.assertIs(delete(), True)
                self.assertIs(delete(), False)
        self.assertEqual(len(list(fd_dir.iterdir())), count)

    def test_regular_traceback_does_not_show_synthetic_secret(self):
        secret = "SYNTHETIC_R3_PRIVATE_MARKER"
        for path, value, load, save, _, _ in self.records():
            self.write_raw(path, ("{invalid:" + secret).encode())
            try:
                load()
            except AuthSchemaInvalidError:
                self.assertNotIn(secret, traceback.format_exc())
            else:
                self.fail("invalid JSON accepted")
            with patch("core.secure_storage.os.write", side_effect=OSError(secret)):
                try:
                    save(value)
                except SecureStorageWriteError:
                    self.assertNotIn(secret, traceback.format_exc())
                else:
                    self.fail("injected failure accepted")

    def test_independent_import_orders(self):
        root = Path(__file__).resolve().parents[1]
        for modules in (("twitch.public_token_storage", "twitch.auth_schema"),
                        ("twitch.auth_schema", "twitch.public_token_storage")):
            code = ("import sys, importlib; sys.path.insert(0, sys.argv[1]); "
                    "[importlib.import_module(m) for m in sys.argv[2:]]; "
                    "from twitch.public_token_storage import PublicTokenStorage; "
                    "from twitch.auth_schema import encode_stored_token, decode_auth_status")
            result = subprocess.run([sys.executable, "-I", "-B", "-c", code,
                                     str(root), *modules],
                                    capture_output=True, check=False, timeout=20)
            self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))


if __name__ == "__main__":
    unittest.main()
