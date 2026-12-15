"""
Twitch Public OAuth認証情報のJSONスキーマ検証テスト。
"""

import json
import unittest
import traceback

from dataclasses import fields, replace
from enum import Enum
from unittest.mock import Mock, patch

from core.secure_storage import MAX_PRIVATE_FILE_BYTES

from twitch.auth_schema import (
    MAX_JSON_NESTING_DEPTH,
    MAX_SCHEMA_INTEGER,
    MIN_JSON_INTEGER,
    AuthSchemaError,
    AuthSchemaInvalidError,
    AuthSchemaUnsupportedError,
    decode_stored_token,
    encode_stored_token,
    decode_auth_status,
    encode_auth_status,
    _AUTH_STATUS_FIELDS,
    _validate_auth_status_json_fields,
    _validate_auth_status_model_fields,
    _STORED_TOKEN_FIELDS,
    _decode_json_object,
    _encode_json_object,
    _require_string,
    _require_optional_string,
    _require_integer,
    _require_optional_integer,
    _require_boolean,
    _require_enum,
    _require_optional_enum,
    _require_array,
    _require_string_array,
    _require_exact_fields,
    _require_schema_version,
    _require_stored_token_schema_version,
    _require_stored_token_auth_method,
    _require_stored_token_type,
    _validate_stored_token_json_fields,
    _require_model_enum,
    _require_model_optional_enum,
    _validate_stored_token_model_fields,
    _validate_stored_token_timestamps,
    _validate_stored_token_pending,
    _validate_stored_token_verified,
    _validate_stored_token_rejected,
    _validate_stored_token_consistency,
)

from twitch.auth_state import (
    AUTH_STATUS_SCHEMA_VERSION,
    AuthStatus,
    AuthState,
    AuthErrorCode,
    OperationState,
    PersistenceState,
    OwnershipState,
)

from twitch.public_token_storage import (
    ValidationState,
    RejectionReason,
    RefreshState,
    DisconnectState,
    StoredToken,
)


class AuthSchemaExceptionTests(unittest.TestCase):

    def test_base_error_inherits_runtime_error(self):
        self.assertTrue(
            issubclass(
                AuthSchemaError,
                RuntimeError,
            )
        )

    def test_invalid_error_inherits_base_error(self):
        self.assertTrue(
            issubclass(
                AuthSchemaInvalidError,
                AuthSchemaError,
            )
        )

    def test_unsupported_error_inherits_base_error(self):
        self.assertTrue(
            issubclass(
                AuthSchemaUnsupportedError,
                AuthSchemaError,
            )
        )


class DecodeJsonObjectTests(unittest.TestCase):

    def test_accepts_empty_object(self):
        self.assertEqual(
            _decode_json_object(b"{}"),
            {},
        )

    def test_accepts_valid_object(self):
        self.assertEqual(
            _decode_json_object(
                b'{"schema_version": 1}'
            ),
            {"schema_version": 1},
        )

    def test_accepts_unicode(self):
        data = '{"display_name": "日本語🎵"}'.encode(
            "utf-8"
        )

        self.assertEqual(
            _decode_json_object(data),
            {"display_name": "日本語🎵"},
        )

    def test_accepts_valid_surrogate_pair(self):
        self.assertEqual(
            _decode_json_object(
                b'{"name": "\\ud83d\\ude00"}'
            ),
            {"name": "😀"},
        )

    def test_accepts_nested_object(self):
        self.assertEqual(
            _decode_json_object(
                b'{"outer": {"inner": 1}}'
            ),
            {"outer": {"inner": 1}},
        )

    def test_accepts_json_whitespace(self):
        self.assertEqual(
            _decode_json_object(
                b' \n\t{"value": 1}\r\n'
            ),
            {"value": 1},
        )

    def test_rejects_non_bytes_input(self):
        for value in (
            "{}",
            bytearray(b"{}"),
            memoryview(b"{}"),
            None,
            1,
            True,
        ):
            with self.subTest(
                value_type=type(value).__name__
            ):
                with self.assertRaises(
                    AuthSchemaInvalidError
                ):
                    _decode_json_object(value)

    def test_rejects_empty_data(self):
        with self.assertRaises(
            AuthSchemaInvalidError
        ):
            _decode_json_object(b"")

    def test_rejects_whitespace_only_data(self):
        with self.assertRaises(
            AuthSchemaInvalidError
        ):
            _decode_json_object(b" \n\t")

    def test_rejects_invalid_utf8(self):
        with self.assertRaises(
            AuthSchemaInvalidError
        ):
            _decode_json_object(b'{"value": "\xff"}')

    def test_rejects_utf8_bom(self):
        with self.assertRaises(
            AuthSchemaInvalidError
        ):
            _decode_json_object(
                b"\xef\xbb\xbf{}"
            )

    def test_rejects_utf16(self):
        with self.assertRaises(
            AuthSchemaInvalidError
        ):
            _decode_json_object(
                "{}".encode("utf-16")
            )

    def test_rejects_utf32(self):
        with self.assertRaises(
            AuthSchemaInvalidError
        ):
            _decode_json_object(
                "{}".encode("utf-32")
            )

    def test_rejects_invalid_json(self):
        for data in (
            b"{",
            b'{"value":}',
            b'{"value": 1,}',
            b"{'value': 1}",
            b'{"value": 1}{}',
        ):
            with self.subTest(data=data):
                with self.assertRaises(
                    AuthSchemaInvalidError
                ):
                    _decode_json_object(data)

    def test_rejects_non_object_root(self):
        for data in (
            b"[]",
            b"null",
            b"true",
            b"false",
            b"1",
            b"1.5",
            b'"text"',
        ):
            with self.subTest(data=data):
                with self.assertRaises(
                    AuthSchemaInvalidError
                ):
                    _decode_json_object(data)

    def test_rejects_duplicate_root_keys(self):
        with self.assertRaises(
            AuthSchemaInvalidError
        ):
            _decode_json_object(
                b'{"value": 1, "value": 2}'
            )

    def test_rejects_duplicate_nested_keys(self):
        with self.assertRaises(
            AuthSchemaInvalidError
        ):
            _decode_json_object(
                b'{"outer": {"value": 1, "value": 2}}'
            )

    def test_rejects_duplicate_keys_inside_array(self):
        with self.assertRaises(
            AuthSchemaInvalidError
        ):
            _decode_json_object(
                b'{"items": [{"value": 1, "value": 2}]}'
            )

    def test_rejects_equivalent_escaped_duplicate_keys(self):
        with self.assertRaises(
            AuthSchemaInvalidError
        ):
            _decode_json_object(
                b'{"value": 1, "\\u0076alue": 2}'
            )

    def test_rejects_nan(self):
        with self.assertRaises(
            AuthSchemaInvalidError
        ):
            _decode_json_object(
                b'{"value": NaN}'
            )

    def test_rejects_positive_infinity(self):
        with self.assertRaises(
            AuthSchemaInvalidError
        ):
            _decode_json_object(
                b'{"value": Infinity}'
            )

    def test_rejects_negative_infinity(self):
        with self.assertRaises(
            AuthSchemaInvalidError
        ):
            _decode_json_object(
                b'{"value": -Infinity}'
            )

    def test_accepts_finite_float(self):
        self.assertEqual(
            _decode_json_object(
                b'{"value": 1.25}'
            ),
            {"value": 1.25},
        )

    def test_accepts_finite_exponent(self):
        self.assertEqual(
            _decode_json_object(
                b'{"value": 1e100}'
            ),
            {"value": 1e100},
        )

    def test_rejects_positive_float_overflow(self):
        with self.assertRaises(
            AuthSchemaInvalidError
        ):
            _decode_json_object(
                b'{"value": 1e999}'
            )

    def test_rejects_negative_float_overflow(self):
        with self.assertRaises(
            AuthSchemaInvalidError
        ):
            _decode_json_object(
                b'{"value": -1e999}'
            )

    def test_rejects_unpaired_high_surrogate(self):
        with self.assertRaises(
            AuthSchemaInvalidError
        ):
            _decode_json_object(
                b'{"value": "\\ud800"}'
            )

    def test_rejects_unpaired_low_surrogate(self):
        with self.assertRaises(
            AuthSchemaInvalidError
        ):
            _decode_json_object(
                b'{"value": "\\udfff"}'
            )

    def test_rejects_surrogate_in_key(self):
        with self.assertRaises(
            AuthSchemaInvalidError
        ):
            _decode_json_object(
                b'{"\\ud800": 1}'
            )

    def test_rejects_surrogate_inside_array(self):
        with self.assertRaises(
            AuthSchemaInvalidError
        ):
            _decode_json_object(
                b'{"items": ["\\ud800"]}'
            )

    def test_accepts_size_one_byte_below_limit(self):
        data = b"{}" + (
            b" " * (MAX_PRIVATE_FILE_BYTES - 3)
        )

        self.assertEqual(
            len(data),
            MAX_PRIVATE_FILE_BYTES - 1,
        )

        self.assertEqual(
            _decode_json_object(data),
            {},
        )

    def test_accepts_exact_size_limit(self):
        data = b"{}" + (
            b" " * (MAX_PRIVATE_FILE_BYTES - 2)
        )

        self.assertEqual(
            len(data),
            MAX_PRIVATE_FILE_BYTES,
        )

        self.assertEqual(
            _decode_json_object(data),
            {},
        )

    def test_rejects_size_one_byte_above_limit(self):
        data = b"{}" + (
            b" " * (MAX_PRIVATE_FILE_BYTES - 1)
        )

        self.assertEqual(
            len(data),
            MAX_PRIVATE_FILE_BYTES + 1,
        )

        with self.assertRaises(
            AuthSchemaInvalidError
        ):
            _decode_json_object(data)

    def test_rejects_excessive_nesting(self):
        depth = 10000

        data = (
            b'{"value":'
            + b"[" * depth
            + b"0"
            + b"]" * depth
            + b"}"
        )

        self.assertLess(
            len(data),
            MAX_PRIVATE_FILE_BYTES,
        )

        with self.assertRaises(AuthSchemaInvalidError):
            _decode_json_object(data)

    def test_accepts_nesting_one_below_limit(self):
        depth = MAX_JSON_NESTING_DEPTH - 2

        data = (
            b'{"value":'
            + b"[" * depth
            + b"0"
            + b"]" * depth
            + b"}"
        )

        self.assertIsInstance(
            _decode_json_object(data),
            dict,
        )

    def test_accepts_exact_nesting_limit(self):
        depth = MAX_JSON_NESTING_DEPTH - 1

        data = (
            b'{"value":'
            + b"[" * depth
            + b"0"
            + b"]" * depth
            + b"}"
        )

        self.assertIsInstance(
            _decode_json_object(data),
            dict,
        )

    def test_rejects_nesting_one_above_limit(self):
        depth = MAX_JSON_NESTING_DEPTH

        data = (
            b'{"value":'
            + b"[" * depth
            + b"0"
            + b"]" * depth
            + b"}"
        )

        with self.assertRaises(
            AuthSchemaInvalidError
        ):
            _decode_json_object(data)

    def test_rejects_excessive_object_nesting(self):
        depth = MAX_JSON_NESTING_DEPTH + 1

        data = (
            b'{"value":' * depth
            + b"0"
            + b"}" * depth
        )

        with self.assertRaises(
            AuthSchemaInvalidError
        ):
            _decode_json_object(data)

    def test_accepts_brackets_inside_string(self):
        value = (
            "[{" * MAX_JSON_NESTING_DEPTH
            + "]}" * MAX_JSON_NESTING_DEPTH
        )

        data = json.dumps(
            {"value": value}
        ).encode("utf-8")

        self.assertEqual(
            _decode_json_object(data),
            {"value": value},
        )

    def test_accepts_escaped_quotes_with_brackets(self):
        value = (
            '"'
            + "[" * (MAX_JSON_NESTING_DEPTH + 1)
            + '"'
        )

        data = json.dumps(
            {"value": value}
        ).encode("utf-8")

        self.assertEqual(
            _decode_json_object(data),
            {"value": value},
        )

    def test_accepts_escaped_backslashes(self):
        value = "\\" * 5 + '"[{]}'

        data = json.dumps(
            {"value": value}
        ).encode("utf-8")

        self.assertEqual(
            _decode_json_object(data),
            {"value": value},
        )

    def test_nesting_error_does_not_expose_secret(self):
        secret = "dummy_secret_for_nesting_test"

        depth = MAX_JSON_NESTING_DEPTH + 1

        data = (
            b'{"access_token":"'
            + secret.encode("utf-8")
            + b'","value":'
            + b"[" * depth
            + b"0"
            + b"]" * depth
            + b"}"
        )

        with self.assertRaises(
            AuthSchemaInvalidError
        ) as context:
            _decode_json_object(data)

        error = context.exception

        self.assertNotIn(secret, str(error))
        self.assertNotIn(secret, repr(error))
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)

    def test_invalid_json_does_not_expose_secret(self):
        secret = "dummy_secret_for_schema_test"

        data = (
            '{"access_token": "'
            + secret
            + '"'
        ).encode("utf-8")

        with self.assertRaises(
            AuthSchemaInvalidError
        ) as context:
            _decode_json_object(data)

        error = context.exception

        self.assertNotIn(secret, str(error))
        self.assertNotIn(secret, repr(error))
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)

    def test_invalid_utf8_does_not_retain_original_error(self):
        with self.assertRaises(
            AuthSchemaInvalidError
        ) as context:
            _decode_json_object(b"\xff")

        self.assertIsNone(
            context.exception.__cause__
        )

        self.assertIsNone(
            context.exception.__context__
        )

    def test_duplicate_key_error_does_not_expose_key(self):
        secret = "dummy_secret_key"

        data = (
            '{"'
            + secret
            + '": 1, "'
            + secret
            + '": 2}'
        ).encode("utf-8")

        with self.assertRaises(
            AuthSchemaInvalidError
        ) as context:
            _decode_json_object(data)

        self.assertNotIn(
            secret,
            str(context.exception),
        )

        self.assertNotIn(
            secret,
            repr(context.exception),
        )


class EncodeJsonObjectTests(unittest.TestCase):

    def test_encodes_empty_object(self):
        self.assertEqual(
            _encode_json_object({}),
            b"{}\n",
        )

    def test_returns_bytes(self):
        self.assertIs(
            type(_encode_json_object({"value": 1})),
            bytes,
        )

    def test_uses_two_space_indentation(self):
        self.assertEqual(
            _encode_json_object(
                {"value": 1}
            ),
            b'{\n  "value": 1\n}\n',
        )

    def test_uses_single_trailing_newline(self):
        result = _encode_json_object(
            {"value": 1}
        )

        self.assertTrue(
            result.endswith(b"\n")
        )

        self.assertFalse(
            result.endswith(b"\n\n")
        )

    def test_preserves_key_order(self):
        result = _encode_json_object(
            {"z": 1, "a": 2}
        )

        self.assertEqual(
            result,
            b'{\n  "z": 1,\n  "a": 2\n}\n',
        )

    def test_preserves_unicode(self):
        result = _encode_json_object(
            {"display_name": "日本語🎵"}
        )

        self.assertEqual(
            result,
            '{\n  "display_name": "日本語🎵"\n}\n'.encode(
                "utf-8"
            ),
        )

    def test_does_not_add_bom(self):
        result = _encode_json_object(
            {"value": "日本語"}
        )

        self.assertFalse(
            result.startswith(b"\xef\xbb\xbf")
        )

    def test_accepts_supported_json_types(self):
        data = {
            "string": "text",
            "integer": 1,
            "float": 1.25,
            "true": True,
            "false": False,
            "null": None,
            "array": [1, "text"],
            "object": {"nested": 1},
        }

        self.assertEqual(
            _decode_json_object(
                _encode_json_object(data)
            ),
            data,
        )

    def test_rejects_non_object_root(self):
        for value in (
            [],
            (),
            None,
            True,
            1,
            "text",
            b"{}",
        ):
            with self.subTest(
                value_type=type(value).__name__
            ):
                with self.assertRaises(
                    AuthSchemaInvalidError
                ):
                    _encode_json_object(value)

    def test_rejects_non_string_keys(self):
        for key in (
            1,
            1.5,
            True,
            None,
            b"key",
        ):
            with self.subTest(
                key_type=type(key).__name__
            ):
                with self.assertRaises(
                    AuthSchemaInvalidError
                ):
                    _encode_json_object(
                        {key: "value"}
                    )

    def test_rejects_nested_non_string_keys(self):
        with self.assertRaises(
            AuthSchemaInvalidError
        ):
            _encode_json_object(
                {"outer": {1: "value"}}
            )

    def test_rejects_unsupported_value_types(self):
        for value in (
            (),
            (1, 2),
            set(),
            {1, 2},
            b"text",
            bytearray(b"text"),
            object(),
        ):
            with self.subTest(
                value_type=type(value).__name__
            ):
                with self.assertRaises(
                    AuthSchemaInvalidError
                ):
                    _encode_json_object(
                        {"value": value}
                    )

    def test_rejects_nan(self):
        with self.assertRaises(
            AuthSchemaInvalidError
        ):
            _encode_json_object(
                {"value": float("nan")}
            )

    def test_rejects_positive_infinity(self):
        with self.assertRaises(
            AuthSchemaInvalidError
        ):
            _encode_json_object(
                {"value": float("inf")}
            )

    def test_rejects_negative_infinity(self):
        with self.assertRaises(
            AuthSchemaInvalidError
        ):
            _encode_json_object(
                {"value": float("-inf")}
            )

    def test_rejects_surrogate_in_value(self):
        with self.assertRaises(
            AuthSchemaInvalidError
        ):
            _encode_json_object(
                {"value": "\ud800"}
            )

    def test_rejects_surrogate_in_key(self):
        with self.assertRaises(
            AuthSchemaInvalidError
        ):
            _encode_json_object(
                {"\ud800": "value"}
            )

    def test_rejects_surrogate_inside_array(self):
        with self.assertRaises(
            AuthSchemaInvalidError
        ):
            _encode_json_object(
                {"value": ["\udfff"]}
            )

    def test_rejects_circular_dictionary(self):
        data = {}
        data["self"] = data

        with self.assertRaises(
            AuthSchemaInvalidError
        ):
            _encode_json_object(data)

    def test_rejects_circular_list(self):
        items = []
        items.append(items)

        with self.assertRaises(
            AuthSchemaInvalidError
        ):
            _encode_json_object(
                {"items": items}
            )

    def test_rejects_indirect_circular_reference(self):
        data = {}
        items = [data]
        data["items"] = items

        with self.assertRaises(
            AuthSchemaInvalidError
        ):
            _encode_json_object(data)

    def test_accepts_shared_non_circular_reference(self):
        items = [1, 2, 3]

        data = {
            "first": items,
            "second": items,
        }

        self.assertEqual(
            _decode_json_object(
                _encode_json_object(data)
            ),
            {
                "first": [1, 2, 3],
                "second": [1, 2, 3],
            },
        )

    def test_accepts_exact_nesting_limit(self):
        value = 0

        for _ in range(
            MAX_JSON_NESTING_DEPTH - 1
        ):
            value = [value]

        data = {"value": value}

        self.assertEqual(
            _decode_json_object(
                _encode_json_object(data)
            ),
            data,
        )

    def test_rejects_nesting_one_above_limit(self):
        value = 0

        for _ in range(
            MAX_JSON_NESTING_DEPTH
        ):
            value = [value]

        with self.assertRaises(
            AuthSchemaInvalidError
        ):
            _encode_json_object(
                {"value": value}
            )

    def test_accepts_size_one_byte_below_limit(self):
        overhead = len(
            _encode_json_object({"value": ""})
        )

        data = {
            "value": "a" * (
                MAX_PRIVATE_FILE_BYTES
                - overhead
                - 1
            )
        }

        self.assertEqual(
            len(_encode_json_object(data)),
            MAX_PRIVATE_FILE_BYTES - 1,
        )

    def test_accepts_exact_size_limit(self):
        overhead = len(
            _encode_json_object({"value": ""})
        )

        data = {
            "value": "a" * (
                MAX_PRIVATE_FILE_BYTES
                - overhead
            )
        }

        self.assertEqual(
            len(_encode_json_object(data)),
            MAX_PRIVATE_FILE_BYTES,
        )

    def test_rejects_size_one_byte_above_limit(self):
        overhead = len(
            _encode_json_object({"value": ""})
        )

        data = {
            "value": "a" * (
                MAX_PRIVATE_FILE_BYTES
                - overhead
                + 1
            )
        }

        with self.assertRaises(
            AuthSchemaInvalidError
        ):
            _encode_json_object(data)

    def test_size_limit_counts_utf8_bytes(self):
        data = {
            "value": "あ" * 30000
        }

        with self.assertRaises(
            AuthSchemaInvalidError
        ):
            _encode_json_object(data)

    def test_size_limit_counts_escaped_characters(self):
        data = {
            "value": '"' * 40000
        }

        with self.assertRaises(
            AuthSchemaInvalidError
        ):
            _encode_json_object(data)

    def test_encode_does_not_modify_input(self):
        data = {
            "items": [1, 2],
            "value": "日本語",
        }

        _encode_json_object(data)

        self.assertEqual(
            data,
            {
                "items": [1, 2],
                "value": "日本語",
            },
        )

    def test_invalid_value_does_not_expose_secret(self):
        secret = "dummy_secret_for_encode_test"

        data = {
            "access_token": secret,
            "invalid": object(),
        }

        with self.assertRaises(
            AuthSchemaInvalidError
        ) as context:
            _encode_json_object(data)

        error = context.exception

        self.assertNotIn(secret, str(error))
        self.assertNotIn(secret, repr(error))
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)

    def test_oversized_data_does_not_expose_secret(self):
        secret = "dummy_secret_for_size_test"

        data = {
            "access_token": secret,
            "value": "a" * MAX_PRIVATE_FILE_BYTES,
        }

        with self.assertRaises(
            AuthSchemaInvalidError
        ) as context:
            _encode_json_object(data)

        error = context.exception

        self.assertNotIn(secret, str(error))
        self.assertNotIn(secret, repr(error))
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)

    def test_invalid_key_does_not_expose_secret(self):
        secret = "dummy_secret_key_for_encode"

        data = {
            secret: "value",
            1: "invalid",
        }

        with self.assertRaises(
            AuthSchemaInvalidError
        ) as context:
            _encode_json_object(data)

        error = context.exception

        self.assertNotIn(secret, str(error))
        self.assertNotIn(secret, repr(error))
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)


class RequireStringTests(unittest.TestCase):

    def test_accepts_normal_string(self):
        self.assertEqual(
            _require_string("example_user"),
            "example_user",
        )

    def test_accepts_opaque_token(self):
        value = "AbC123-_.+/="

        self.assertEqual(
            _require_string(value),
            value,
        )

    def test_accepts_unicode_string(self):
        self.assertEqual(
            _require_string("日本語🎵"),
            "日本語🎵",
        )

    def test_preserves_case(self):
        self.assertEqual(
            _require_string("AbCdEf"),
            "AbCdEf",
        )

    def test_rejects_empty_string(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_string("")

    def test_rejects_whitespace_only_string(self):
        for value in (
            " ",
            "   ",
            "\t",
            "\n",
            "\u3000",
            "\u00a0",
        ):
            with self.subTest(value=value):
                with self.assertRaises(AuthSchemaInvalidError):
                    _require_string(value)

    def test_rejects_leading_whitespace(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_string(" user")

    def test_rejects_trailing_whitespace(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_string("user ")

    def test_rejects_internal_whitespace(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_string("example user")

    def test_rejects_unicode_whitespace(self):
        for character in (
            "\u00a0",
            "\u2003",
            "\u202f",
            "\u3000",
        ):
            with self.subTest(character=character):
                with self.assertRaises(AuthSchemaInvalidError):
                    _require_string(
                        "example" + character + "user"
                    )

    def test_rejects_ascii_control_characters(self):
        for codepoint in range(32):
            with self.subTest(codepoint=codepoint):
                with self.assertRaises(AuthSchemaInvalidError):
                    _require_string(
                        "a" + chr(codepoint) + "b"
                    )

    def test_rejects_delete_character(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_string("a\x7fb")

    def test_rejects_c1_control_characters(self):
        for codepoint in range(0x80, 0xa0):
            with self.subTest(codepoint=codepoint):
                with self.assertRaises(AuthSchemaInvalidError):
                    _require_string(
                        "a" + chr(codepoint) + "b"
                    )

    def test_rejects_invalid_unicode(self):
        for value in (
            "\ud800",
            "\udfff",
            "a\ud800b",
        ):
            with self.assertRaises(AuthSchemaInvalidError):
                _require_string(value)

    def test_rejects_non_string_values(self):
        for value in (
            None,
            True,
            False,
            1,
            1.5,
            b"text",
            [],
            {},
        ):
            with self.subTest(value_type=type(value).__name__):
                with self.assertRaises(AuthSchemaInvalidError):
                    _require_string(value)

    def test_rejects_string_subclass(self):
        class CustomString(str):
            pass

        with self.assertRaises(AuthSchemaInvalidError):
            _require_string(CustomString("example"))

    def test_accepts_display_name_with_spaces(self):
        self.assertEqual(
            _require_string(
                "Example User",
                allow_whitespace=True,
            ),
            "Example User",
        )

    def test_preserves_display_name_whitespace(self):
        value = " Example User "

        self.assertEqual(
            _require_string(
                value,
                allow_whitespace=True,
            ),
            value,
        )

    def test_accepts_unicode_display_name(self):
        value = "日本語 ユーザー 🎵"

        self.assertEqual(
            _require_string(
                value,
                allow_whitespace=True,
            ),
            value,
        )

    def test_accepts_joined_emoji(self):
        value = "配信者 👩‍💻"

        self.assertEqual(
            _require_string(
                value,
                allow_whitespace=True,
            ),
            value,
        )

    def test_display_name_rejects_whitespace_only(self):
        for value in ("", " ", "\u3000"):
            with self.assertRaises(AuthSchemaInvalidError):
                _require_string(
                    value,
                    allow_whitespace=True,
                )

    def test_display_name_rejects_control_characters(self):
        for character in (
            "\x00",
            "\t",
            "\n",
            "\r",
            "\x7f",
            "\x85",
        ):
            with self.assertRaises(AuthSchemaInvalidError):
                _require_string(
                    "a" + character + "b",
                    allow_whitespace=True,
                )

    def test_display_name_rejects_invalid_unicode(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_string(
                "user\ud800",
                allow_whitespace=True,
            )

    def test_error_does_not_expose_secret(self):
        secret = "dummy_secret_string"

        with self.assertRaises(
            AuthSchemaInvalidError
        ) as context:
            _require_string(secret + "\n")

        error = context.exception

        self.assertNotIn(secret, str(error))
        self.assertNotIn(secret, repr(error))
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)


class RequireOptionalStringTests(unittest.TestCase):

    def test_accepts_none(self):
        self.assertIsNone(
            _require_optional_string(None)
        )

    def test_accepts_normal_string(self):
        self.assertEqual(
            _require_optional_string("example_user"),
            "example_user",
        )

    def test_accepts_display_name(self):
        self.assertEqual(
            _require_optional_string(
                "Example User",
                allow_whitespace=True,
            ),
            "Example User",
        )

    def test_rejects_empty_string(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_optional_string("")

    def test_rejects_whitespace_only_string(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_optional_string("   ")

    def test_rejects_invalid_types(self):
        for value in (True, False, 0, 1, [], {}):
            with self.assertRaises(AuthSchemaInvalidError):
                _require_optional_string(value)

    def test_rejects_control_characters(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_optional_string(
                "user\nname",
                allow_whitespace=True,
            )

    def test_rejects_invalid_unicode(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_optional_string("\ud800")


class RequireIntegerTests(unittest.TestCase):

    def test_maximum_integer_constant(self):
        self.assertEqual(
            MAX_SCHEMA_INTEGER,
            9223372036854775807,
        )

    def test_accepts_zero(self):
        self.assertEqual(
            _require_integer(0),
            0,
        )

    def test_accepts_positive_integer(self):
        self.assertEqual(
            _require_integer(123456789),
            123456789,
        )

    def test_accepts_maximum_integer(self):
        self.assertEqual(
            _require_integer(MAX_SCHEMA_INTEGER),
            MAX_SCHEMA_INTEGER,
        )

    def test_accepts_one_below_maximum(self):
        self.assertEqual(
            _require_integer(MAX_SCHEMA_INTEGER - 1),
            MAX_SCHEMA_INTEGER - 1,
        )

    def test_rejects_one_above_maximum(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_integer(MAX_SCHEMA_INTEGER + 1)

    def test_rejects_negative_integer(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_integer(-1)

    def test_rejects_true(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_integer(True)

    def test_rejects_false(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_integer(False)

    def test_rejects_float(self):
        for value in (
            0.0,
            1.0,
            1.5,
            float("inf"),
            float("nan"),
        ):
            with self.assertRaises(AuthSchemaInvalidError):
                _require_integer(value)

    def test_rejects_numeric_string(self):
        for value in ("0", "1", "123456789"):
            with self.assertRaises(AuthSchemaInvalidError):
                _require_integer(value)

    def test_rejects_none(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_integer(None)

    def test_rejects_other_types(self):
        for value in ([], {}, (), b"1"):
            with self.assertRaises(AuthSchemaInvalidError):
                _require_integer(value)

    def test_rejects_integer_subclass(self):
        class CustomInteger(int):
            pass

        with self.assertRaises(AuthSchemaInvalidError):
            _require_integer(CustomInteger(1))

    def test_accepts_generation_one(self):
        self.assertEqual(
            _require_integer(1, minimum=1),
            1,
        )

    def test_rejects_generation_zero(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_integer(0, minimum=1)

    def test_rejects_generation_below_minimum(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_integer(-1, minimum=1)

    def test_error_does_not_expose_input(self):
        secret = "dummy_secret_integer_test"

        with self.assertRaises(
            AuthSchemaInvalidError
        ) as context:
            _require_integer(secret)

        error = context.exception

        self.assertNotIn(secret, str(error))
        self.assertNotIn(secret, repr(error))
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)


class RequireOptionalIntegerTests(unittest.TestCase):

    def test_accepts_none(self):
        self.assertIsNone(
            _require_optional_integer(None)
        )

    def test_accepts_zero(self):
        self.assertEqual(
            _require_optional_integer(0),
            0,
        )

    def test_accepts_positive_integer(self):
        self.assertEqual(
            _require_optional_integer(123456789),
            123456789,
        )

    def test_accepts_maximum_integer(self):
        self.assertEqual(
            _require_optional_integer(MAX_SCHEMA_INTEGER),
            MAX_SCHEMA_INTEGER,
        )

    def test_rejects_negative_integer(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_optional_integer(-1)

    def test_rejects_integer_above_maximum(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_optional_integer(
                MAX_SCHEMA_INTEGER + 1
            )

    def test_rejects_invalid_types(self):
        for value in (
            True,
            False,
            1.0,
            "1",
            [],
            {},
        ):
            with self.assertRaises(AuthSchemaInvalidError):
                _require_optional_integer(value)

    def test_accepts_none_with_positive_minimum(self):
        self.assertIsNone(
            _require_optional_integer(
                None,
                minimum=1,
            )
        )

    def test_accepts_positive_minimum(self):
        self.assertEqual(
            _require_optional_integer(
                1,
                minimum=1,
            ),
            1,
        )

    def test_rejects_value_below_positive_minimum(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_optional_integer(
                0,
                minimum=1,
            )


class RequireBooleanTests(unittest.TestCase):

    def test_accepts_true(self):
        self.assertIs(
            _require_boolean(True),
            True,
        )

    def test_accepts_false(self):
        self.assertIs(
            _require_boolean(False),
            False,
        )

    def test_rejects_integer_zero(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_boolean(0)

    def test_rejects_integer_one(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_boolean(1)

    def test_rejects_other_integers(self):
        for value in (-1, 2, 100):
            with self.assertRaises(AuthSchemaInvalidError):
                _require_boolean(value)

    def test_rejects_boolean_strings(self):
        for value in (
            "true",
            "false",
            "True",
            "False",
            "0",
            "1",
            "",
        ):
            with self.assertRaises(AuthSchemaInvalidError):
                _require_boolean(value)

    def test_rejects_none(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_boolean(None)

    def test_rejects_other_types(self):
        for value in (
            0.0,
            1.0,
            [],
            {},
            (),
            b"true",
        ):
            with self.assertRaises(AuthSchemaInvalidError):
                _require_boolean(value)

    def test_error_does_not_expose_input(self):
        secret = "dummy_secret_boolean_test"

        with self.assertRaises(
            AuthSchemaInvalidError
        ) as context:
            _require_boolean(secret)

        error = context.exception

        self.assertNotIn(secret, str(error))
        self.assertNotIn(secret, repr(error))
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)


class RequireEnumTests(unittest.TestCase):

    def test_accepts_all_validation_states(self):
        for member in ValidationState:
            with self.subTest(member=member):
                self.assertIs(
                    _require_enum(
                        member.value,
                        ValidationState,
                    ),
                    member,
                )

    def test_accepts_all_auth_states(self):
        for member in AuthState:
            with self.subTest(member=member):
                self.assertIs(
                    _require_enum(
                        member.value,
                        AuthState,
                    ),
                    member,
                )

    def test_accepts_all_rejection_reasons(self):
        for member in RejectionReason:
            with self.subTest(member=member):
                self.assertIs(
                    _require_enum(
                        member.value,
                        RejectionReason,
                    ),
                    member,
                )

    def test_accepts_all_auth_error_codes(self):
        for member in AuthErrorCode:
            with self.subTest(member=member):
                self.assertIs(
                    _require_enum(
                        member.value,
                        AuthErrorCode,
                    ),
                    member,
                )

    def test_rejects_unknown_value(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_enum(
                "unknown",
                ValidationState,
            )

    def test_rejects_uppercase_value(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_enum(
                "PENDING",
                ValidationState,
            )

    def test_rejects_mixed_case_value(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_enum(
                "Pending",
                ValidationState,
            )

    def test_rejects_whitespace(self):
        for value in (
            " pending",
            "pending ",
            "pen ding",
            "\tpending",
        ):
            with self.assertRaises(AuthSchemaInvalidError):
                _require_enum(
                    value,
                    ValidationState,
                )

    def test_rejects_empty_string(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_enum(
                "",
                ValidationState,
            )

    def test_rejects_none(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_enum(
                None,
                ValidationState,
            )

    def test_rejects_non_string_values(self):
        for value in (
            True,
            False,
            0,
            1,
            1.0,
            [],
            {},
            b"pending",
        ):
            with self.subTest(
                value_type=type(value).__name__
            ):
                with self.assertRaises(
                    AuthSchemaInvalidError
                ):
                    _require_enum(
                        value,
                        ValidationState,
                    )

    def test_rejects_enum_instance_as_json_value(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_enum(
                ValidationState.PENDING,
                ValidationState,
            )

    def test_rejects_wrong_enum_value(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_enum(
                AuthState.AUTHENTICATED.value,
                ValidationState,
            )

    def test_rejects_invalid_unicode(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_enum(
                "\ud800",
                ValidationState,
            )

    def test_does_not_use_missing_hook(self):
        class CustomEnum(str, Enum):
            EXAMPLE = "example"

            @classmethod
            def _missing_(cls, value):
                return cls.EXAMPLE

        with self.assertRaises(AuthSchemaInvalidError):
            _require_enum(
                "unknown",
                CustomEnum,
            )

    def test_error_does_not_expose_secret(self):
        secret = "dummy_secret_enum_value"

        with self.assertRaises(
            AuthSchemaInvalidError
        ) as context:
            _require_enum(
                secret,
                ValidationState,
            )

        error = context.exception

        self.assertNotIn(secret, str(error))
        self.assertNotIn(secret, repr(error))
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)


class RequireOptionalEnumTests(unittest.TestCase):

    def test_accepts_none(self):
        self.assertIsNone(
            _require_optional_enum(
                None,
                RejectionReason,
            )
        )

    def test_accepts_all_rejection_reasons(self):
        for member in RejectionReason:
            with self.subTest(member=member):
                self.assertIs(
                    _require_optional_enum(
                        member.value,
                        RejectionReason,
                    ),
                    member,
                )

    def test_accepts_all_auth_error_codes(self):
        for member in AuthErrorCode:
            with self.subTest(member=member):
                self.assertIs(
                    _require_optional_enum(
                        member.value,
                        AuthErrorCode,
                    ),
                    member,
                )

    def test_rejects_unknown_value(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_optional_enum(
                "unknown",
                RejectionReason,
            )

    def test_rejects_empty_string(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_optional_enum(
                "",
                RejectionReason,
            )

    def test_rejects_invalid_types(self):
        for value in (True, False, 0, 1, [], {}):
            with self.assertRaises(AuthSchemaInvalidError):
                _require_optional_enum(
                    value,
                    RejectionReason,
                )

    def test_rejects_enum_instance(self):
        member = next(iter(RejectionReason))

        with self.assertRaises(AuthSchemaInvalidError):
            _require_optional_enum(
                member,
                RejectionReason,
            )


class RequireArrayTests(unittest.TestCase):

    def test_accepts_empty_list(self):
        self.assertEqual(
            _require_array([]),
            [],
        )

    def test_accepts_nonempty_list(self):
        self.assertEqual(
            _require_array(["a", "b"]),
            ["a", "b"],
        )

    def test_preserves_input_object(self):
        value = ["a", "b"]

        self.assertIs(
            _require_array(value),
            value,
        )

    def test_does_not_validate_elements(self):
        value = [
            None,
            True,
            1,
            "example",
            {},
            [],
        ]

        self.assertEqual(
            _require_array(value),
            value,
        )

    def test_rejects_tuple(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_array(("a", "b"))

    def test_rejects_string(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_array("example")

    def test_rejects_dictionary(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_array({"a": "b"})

    def test_rejects_other_types(self):
        for value in (
            None,
            True,
            False,
            1,
            1.0,
            b"example",
            {"a", "b"},
        ):
            with self.assertRaises(AuthSchemaInvalidError):
                _require_array(value)

    def test_rejects_list_subclass(self):
        class CustomList(list):
            pass

        with self.assertRaises(AuthSchemaInvalidError):
            _require_array(
                CustomList(["example"])
            )

    def test_error_does_not_expose_secret(self):
        secret = "dummy_secret_array_value"

        with self.assertRaises(
            AuthSchemaInvalidError
        ) as context:
            _require_array(secret)

        error = context.exception

        self.assertNotIn(secret, str(error))
        self.assertNotIn(secret, repr(error))
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)


class RequireStringArrayTests(unittest.TestCase):

    def test_accepts_empty_array(self):
        self.assertEqual(
            _require_string_array([]),
            (),
        )

    def test_returns_tuple(self):
        self.assertIs(
            type(_require_string_array(["example"])),
            tuple,
        )

    def test_accepts_required_scopes(self):
        self.assertEqual(
            _require_string_array([
                "user:read:chat",
                "user:write:chat",
            ]),
            (
                "user:read:chat",
                "user:write:chat",
            ),
        )

    def test_preserves_order(self):
        self.assertEqual(
            _require_string_array([
                "scope:c",
                "scope:a",
                "scope:b",
            ]),
            (
                "scope:c",
                "scope:a",
                "scope:b",
            ),
        )

    def test_preserves_duplicate_elements(self):
        self.assertEqual(
            _require_string_array([
                "user:read:chat",
                "user:read:chat",
            ]),
            (
                "user:read:chat",
                "user:read:chat",
            ),
        )

    def test_accepts_unknown_scope(self):
        self.assertEqual(
            _require_string_array([
                "example:future:scope",
            ]),
            ("example:future:scope",),
        )

    def test_preserves_case(self):
        self.assertEqual(
            _require_string_array(["Example:Scope"]),
            ("Example:Scope",),
        )

    def test_accepts_unicode_string(self):
        self.assertEqual(
            _require_string_array(["日本語"]),
            ("日本語",),
        )

    def test_rejects_empty_element(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_string_array([""])

    def test_rejects_whitespace_element(self):
        for value in (
            " ",
            "scope name",
            " scope",
            "scope ",
        ):
            with self.assertRaises(AuthSchemaInvalidError):
                _require_string_array([value])

    def test_rejects_control_character(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_string_array(["scope\nname"])

    def test_rejects_invalid_unicode(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_string_array(["\ud800"])

    def test_rejects_non_string_elements(self):
        for value in (
            None,
            True,
            False,
            1,
            1.0,
            [],
            {},
        ):
            with self.assertRaises(AuthSchemaInvalidError):
                _require_string_array([value])

    def test_rejects_tuple_input(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_string_array(("scope",))

    def test_does_not_modify_valid_input(self):
        value = ["scope:b", "scope:a", "scope:b"]
        original = value.copy()

        _require_string_array(value)

        self.assertEqual(value, original)

    def test_does_not_modify_invalid_input(self):
        value = ["scope:a", None, "scope:b"]
        original = value.copy()

        with self.assertRaises(AuthSchemaInvalidError):
            _require_string_array(value)

        self.assertEqual(value, original)

    def test_error_does_not_expose_secret(self):
        secret = "dummy_secret_scope_value"

        with self.assertRaises(
            AuthSchemaInvalidError
        ) as context:
            _require_string_array([
                "user:read:chat",
                secret + "\n",
            ])

        error = context.exception

        self.assertNotIn(secret, str(error))
        self.assertNotIn(secret, repr(error))
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)


class RequireExactFieldsTests(unittest.TestCase):

    EXPECTED_FIELDS = frozenset({
        "schema_version",
        "user_id",
    })

    def test_accepts_exact_fields(self):
        value = {
            "schema_version": 1,
            "user_id": "123456789",
        }

        self.assertEqual(
            _require_exact_fields(
                value,
                self.EXPECTED_FIELDS,
            ),
            value,
        )

    def test_accepts_reversed_field_order(self):
        value = {
            "user_id": "123456789",
            "schema_version": 1,
        }

        self.assertEqual(
            _require_exact_fields(
                value,
                self.EXPECTED_FIELDS,
            ),
            value,
        )

    def test_accepts_null_field_value(self):
        value = {
            "schema_version": 1,
            "user_id": None,
        }

        self.assertEqual(
            _require_exact_fields(
                value,
                self.EXPECTED_FIELDS,
            ),
            value,
        )

    def test_accepts_empty_object_for_empty_fields(self):
        self.assertEqual(
            _require_exact_fields(
                {},
                frozenset(),
            ),
            {},
        )

    def test_rejects_missing_required_field(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_exact_fields(
                {"user_id": None},
                self.EXPECTED_FIELDS,
            )

    def test_rejects_missing_nullable_field(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_exact_fields(
                {"schema_version": 1},
                self.EXPECTED_FIELDS,
            )

    def test_rejects_unknown_field(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_exact_fields(
                {
                    "schema_version": 1,
                    "user_id": None,
                    "unknown": True,
                },
                self.EXPECTED_FIELDS,
            )

    def test_rejects_missing_and_unknown_fields(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_exact_fields(
                {
                    "schema_version": 1,
                    "unknown": None,
                },
                self.EXPECTED_FIELDS,
            )

    def test_rejects_empty_object(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_exact_fields(
                {},
                self.EXPECTED_FIELDS,
            )

    def test_rejects_non_object_values(self):
        for value in (
            None,
            True,
            False,
            1,
            "example",
            [],
            (),
        ):
            with self.assertRaises(AuthSchemaInvalidError):
                _require_exact_fields(
                    value,
                    self.EXPECTED_FIELDS,
                )

    def test_rejects_non_string_key(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_exact_fields(
                {
                    "schema_version": 1,
                    "user_id": None,
                    1: "example",
                },
                self.EXPECTED_FIELDS,
            )

    def test_rejects_dictionary_subclass(self):
        class CustomDict(dict):
            pass

        with self.assertRaises(AuthSchemaInvalidError):
            _require_exact_fields(
                CustomDict({
                    "schema_version": 1,
                    "user_id": None,
                }),
                self.EXPECTED_FIELDS,
            )

    def test_preserves_input_object(self):
        value = {
            "schema_version": 1,
            "user_id": None,
        }

        self.assertIs(
            _require_exact_fields(
                value,
                self.EXPECTED_FIELDS,
            ),
            value,
        )

    def test_does_not_modify_input(self):
        value = {
            "schema_version": 1,
            "user_id": None,
            "unknown": "example",
        }
        original = value.copy()

        with self.assertRaises(AuthSchemaInvalidError):
            _require_exact_fields(
                value,
                self.EXPECTED_FIELDS,
            )

        self.assertEqual(value, original)

    def test_unknown_field_error_does_not_expose_secret(self):
        secret = "dummy_secret_field_name"

        with self.assertRaises(
            AuthSchemaInvalidError
        ) as context:
            _require_exact_fields(
                {
                    "schema_version": 1,
                    "user_id": None,
                    secret: True,
                },
                self.EXPECTED_FIELDS,
            )

        error = context.exception

        self.assertNotIn(secret, str(error))
        self.assertNotIn(secret, repr(error))
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)

    def test_missing_field_error_does_not_expose_value(self):
        secret = "dummy_secret_field_value"

        with self.assertRaises(
            AuthSchemaInvalidError
        ) as context:
            _require_exact_fields(
                {"user_id": secret},
                self.EXPECTED_FIELDS,
            )

        error = context.exception

        self.assertNotIn(secret, str(error))
        self.assertNotIn(secret, repr(error))
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)


class RequireSchemaVersionTests(unittest.TestCase):

    def test_accepts_supported_version(self):
        self.assertEqual(
            _require_schema_version(
                1,
                supported_version=1,
            ),
            1,
        )

    def test_accepts_other_configured_version(self):
        self.assertEqual(
            _require_schema_version(
                2,
                supported_version=2,
            ),
            2,
        )

    def test_rejects_future_version_as_unsupported(self):
        with self.assertRaises(AuthSchemaUnsupportedError):
            _require_schema_version(
                2,
                supported_version=1,
            )

    def test_rejects_old_version_as_unsupported(self):
        with self.assertRaises(AuthSchemaUnsupportedError):
            _require_schema_version(
                1,
                supported_version=2,
            )

    def test_rejects_maximum_unknown_version(self):
        with self.assertRaises(AuthSchemaUnsupportedError):
            _require_schema_version(
                MAX_SCHEMA_INTEGER,
                supported_version=1,
            )

    def test_rejects_zero_as_invalid(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_schema_version(
                0,
                supported_version=1,
            )

    def test_rejects_negative_version_as_invalid(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_schema_version(
                -1,
                supported_version=1,
            )

    def test_rejects_version_above_maximum(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_schema_version(
                MAX_SCHEMA_INTEGER + 1,
                supported_version=1,
            )

    def test_rejects_boolean_versions(self):
        for value in (True, False):
            with self.assertRaises(AuthSchemaInvalidError):
                _require_schema_version(
                    value,
                    supported_version=1,
                )

    def test_rejects_float_versions(self):
        for value in (1.0, 2.0, 1.5):
            with self.assertRaises(AuthSchemaInvalidError):
                _require_schema_version(
                    value,
                    supported_version=1,
                )

    def test_rejects_string_versions(self):
        for value in ("1", "2", ""):
            with self.assertRaises(AuthSchemaInvalidError):
                _require_schema_version(
                    value,
                    supported_version=1,
                )

    def test_rejects_none(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_schema_version(
                None,
                supported_version=1,
            )

    def test_rejects_other_types(self):
        for value in ([], {}, (), b"1"):
            with self.assertRaises(AuthSchemaInvalidError):
                _require_schema_version(
                    value,
                    supported_version=1,
                )

    def test_invalid_error_does_not_expose_secret(self):
        secret = "dummy_secret_schema_version"

        with self.assertRaises(
            AuthSchemaInvalidError
        ) as context:
            _require_schema_version(
                secret,
                supported_version=1,
            )

        error = context.exception

        self.assertNotIn(secret, str(error))
        self.assertNotIn(secret, repr(error))
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)

    def test_unsupported_error_does_not_expose_version(self):
        version = 987654321

        with self.assertRaises(
            AuthSchemaUnsupportedError
        ) as context:
            _require_schema_version(
                version,
                supported_version=1,
            )

        error = context.exception

        self.assertNotIn(str(version), str(error))
        self.assertNotIn(str(version), repr(error))
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)


class JsonResourceLimitTests(unittest.TestCase):

    def test_minimum_json_integer_constant(self):
        self.assertEqual(
            MIN_JSON_INTEGER,
            -9223372036854775808,
        )

    def test_decode_accepts_maximum_integer(self):
        data = (
            '{"value":'
            + str(MAX_SCHEMA_INTEGER)
            + '}'
        ).encode("utf-8")

        self.assertEqual(
            _decode_json_object(data),
            {"value": MAX_SCHEMA_INTEGER},
        )

    def test_decode_accepts_minimum_integer(self):
        data = (
            '{"value":'
            + str(MIN_JSON_INTEGER)
            + '}'
        ).encode("utf-8")

        self.assertEqual(
            _decode_json_object(data),
            {"value": MIN_JSON_INTEGER},
        )

    def test_decode_rejects_integer_above_maximum(self):
        data = (
            '{"value":'
            + str(MAX_SCHEMA_INTEGER + 1)
            + '}'
        ).encode("utf-8")

        with self.assertRaises(AuthSchemaInvalidError):
            _decode_json_object(data)

    def test_decode_rejects_integer_below_minimum(self):
        data = (
            '{"value":'
            + str(MIN_JSON_INTEGER - 1)
            + '}'
        ).encode("utf-8")

        with self.assertRaises(AuthSchemaInvalidError):
            _decode_json_object(data)

    def test_decode_rejects_huge_positive_integer(self):
        data = (
            b'{"value":'
            + b"9" * 10000
            + b"}"
        )

        with self.assertRaises(AuthSchemaInvalidError):
            _decode_json_object(data)

    def test_decode_rejects_huge_negative_integer(self):
        data = (
            b'{"value":-'
            + b"9" * 10000
            + b"}"
        )

        with self.assertRaises(AuthSchemaInvalidError):
            _decode_json_object(data)

    def test_encode_accepts_maximum_integer(self):
        data = {"value": MAX_SCHEMA_INTEGER}

        self.assertEqual(
            _decode_json_object(
                _encode_json_object(data)
            ),
            data,
        )

    def test_encode_accepts_minimum_integer(self):
        data = {"value": MIN_JSON_INTEGER}

        self.assertEqual(
            _decode_json_object(
                _encode_json_object(data)
            ),
            data,
        )

    def test_encode_rejects_integer_above_maximum(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _encode_json_object({
                "value": MAX_SCHEMA_INTEGER + 1,
            })

    def test_encode_rejects_integer_below_minimum(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _encode_json_object({
                "value": MIN_JSON_INTEGER - 1,
            })

    def test_encode_rejects_huge_positive_integer(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _encode_json_object({
                "value": 10 ** 10000,
            })

    def test_encode_rejects_huge_negative_integer(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _encode_json_object({
                "value": -(10 ** 10000),
            })

    def test_rejects_oversized_string_before_encoding(self):
        data = {
            "value": "a" * (
                MAX_PRIVATE_FILE_BYTES + 1
            ),
        }

        with patch(
            "twitch.auth_schema.json.JSONEncoder.iterencode"
        ) as encoder:
            with self.assertRaises(AuthSchemaInvalidError):
                _encode_json_object(data)

            encoder.assert_not_called()

    def test_rejects_oversized_key_before_encoding(self):
        data = {
            "a" * (MAX_PRIVATE_FILE_BYTES + 1): None,
        }

        with patch(
            "twitch.auth_schema.json.JSONEncoder.iterencode"
        ) as encoder:
            with self.assertRaises(AuthSchemaInvalidError):
                _encode_json_object(data)

            encoder.assert_not_called()

    def test_rejects_oversized_array_before_encoding(self):
        data = {
            "items": [None] * MAX_PRIVATE_FILE_BYTES,
        }

        with patch(
            "twitch.auth_schema.json.JSONEncoder.iterencode"
        ) as encoder:
            with self.assertRaises(AuthSchemaInvalidError):
                _encode_json_object(data)

            encoder.assert_not_called()

    def test_rejects_oversized_shared_reference(self):
        shared = ["a" * 1024]

        data = {
            "items": [shared] * 100,
        }

        with patch(
            "twitch.auth_schema.json.JSONEncoder.iterencode"
        ) as encoder:
            with self.assertRaises(AuthSchemaInvalidError):
                _encode_json_object(data)

            encoder.assert_not_called()

    def test_rejects_nested_shared_reference_expansion(self):
        value = ["example"]

        for _ in range(8):
            value = [value] * 4

        data = {"value": value}

        with patch(
            "twitch.auth_schema.json.JSONEncoder.iterencode"
        ) as encoder:
            with self.assertRaises(AuthSchemaInvalidError):
                _encode_json_object(data)

            encoder.assert_not_called()

    def test_accepts_small_nested_shared_reference(self):
        shared = ["example"]

        data = {
            "first": [shared, shared],
            "second": shared,
        }

        self.assertEqual(
            _decode_json_object(
                _encode_json_object(data)
            ),
            data,
        )

    def test_rejects_multibyte_output_during_encoding(self):
        data = {
            "value": "あ" * 30000,
        }

        with self.assertRaises(AuthSchemaInvalidError):
            _encode_json_object(data)

    def test_rejects_escaped_output_during_encoding(self):
        data = {
            "value": '"' * 40000,
        }

        with self.assertRaises(AuthSchemaInvalidError):
            _encode_json_object(data)

    def test_rejects_indentation_size_overflow(self):
        data = {
            "items": [0] * 10000,
        }

        with self.assertRaises(AuthSchemaInvalidError):
            _encode_json_object(data)

    def test_stops_iterating_after_size_overflow(self):
        consumed = []

        def chunks():
            consumed.append(1)
            yield "a" * MAX_PRIVATE_FILE_BYTES

            consumed.append(2)
            yield "unexpected"

        with patch(
            "twitch.auth_schema.json.JSONEncoder.iterencode",
            return_value=chunks(),
        ):
            with self.assertRaises(AuthSchemaInvalidError):
                _encode_json_object({})

        self.assertEqual(consumed, [1])

    def test_preserves_original_json_output_format(self):
        data = {
            "z": "日本語🎵",
            "a": [
                True,
                False,
                None,
                -123,
                1.25,
                {"nested": '"\\\n'},
            ],
        }

        expected = (
            json.dumps(
                data,
                ensure_ascii=False,
                indent=2,
                allow_nan=False,
                check_circular=True,
                sort_keys=False,
            )
            + "\n"
        ).encode("utf-8")

        self.assertEqual(
            _encode_json_object(data),
            expected,
        )

    def test_size_rejection_does_not_modify_shared_input(self):
        shared = ["a" * 1024]
        items = [shared] * 100
        data = {"items": items}

        with self.assertRaises(AuthSchemaInvalidError):
            _encode_json_object(data)

        self.assertIs(data["items"], items)
        self.assertEqual(len(items), 100)
        self.assertEqual(shared, ["a" * 1024])

        for item in items:
            self.assertIs(item, shared)

    def test_huge_integer_error_does_not_expose_secret(self):
        secret = "dummy_secret_resource_limit"

        data = {
            "access_token": secret,
            "value": 10 ** 10000,
        }

        with self.assertRaises(
            AuthSchemaInvalidError
        ) as context:
            _encode_json_object(data)

        error = context.exception

        self.assertNotIn(secret, str(error))
        self.assertNotIn(secret, repr(error))
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)

    def test_shared_reference_error_does_not_expose_secret(self):
        secret = "dummy_secret_shared_reference"

        shared = [secret + "a" * 1024]

        data = {
            "items": [shared] * 100,
        }

        with self.assertRaises(
            AuthSchemaInvalidError
        ) as context:
            _encode_json_object(data)

        error = context.exception

        self.assertNotIn(secret, str(error))
        self.assertNotIn(secret, repr(error))
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)


class JsonRoundTripTests(unittest.TestCase):

    def assert_same_json_value(self, expected, actual):
        self.assertIs(type(actual), type(expected))

        if type(expected) is dict:
            self.assertEqual(
                list(actual.keys()),
                list(expected.keys()),
            )

            for key in expected:
                self.assert_same_json_value(
                    expected[key],
                    actual[key],
                )

        elif type(expected) is list:
            self.assertEqual(
                len(actual),
                len(expected),
            )

            for expected_item, actual_item in zip(
                expected,
                actual,
            ):
                self.assert_same_json_value(
                    expected_item,
                    actual_item,
                )

        else:
            self.assertEqual(actual, expected)

    def assert_json_round_trip(self, data):
        encoded = _encode_json_object(data)
        decoded = _decode_json_object(encoded)

        self.assert_same_json_value(data, decoded)

        self.assertEqual(
            _encode_json_object(decoded),
            encoded,
        )

    def test_round_trip_empty_object(self):
        self.assert_json_round_trip({})

    def test_round_trip_basic_types(self):
        self.assert_json_round_trip({
            "string": "example",
            "integer": 123,
            "float": 1.25,
            "true": True,
            "false": False,
            "null": None,
        })

    def test_round_trip_nested_objects(self):
        self.assert_json_round_trip({
            "outer": {
                "inner": {
                    "value": "example",
                },
            },
        })

    def test_round_trip_nested_arrays(self):
        self.assert_json_round_trip({
            "items": [
                [1, 2],
                [True, False],
                [None, "example"],
            ],
        })

    def test_round_trip_empty_containers(self):
        self.assert_json_round_trip({
            "object": {},
            "array": [],
        })

    def test_round_trip_unicode(self):
        self.assert_json_round_trip({
            "日本語": "日本語の表示名",
            "emoji": "🎵",
            "joined_emoji": "👩‍💻",
            "combining": "e\u0301",
        })

    def test_round_trip_escaped_characters(self):
        self.assert_json_round_trip({
            "quote": '"',
            "backslash": "\\",
            "newline": "\n",
            "tab": "\t",
            "null_character": "\x00",
            "brackets": "{}[]",
        })

    def test_round_trip_integer_boundaries(self):
        self.assert_json_round_trip({
            "minimum": MIN_JSON_INTEGER,
            "maximum": MAX_SCHEMA_INTEGER,
            "zero": 0,
        })

    def test_round_trip_boolean_and_integer_types(self):
        self.assert_json_round_trip({
            "values": [
                True,
                1,
                False,
                0,
                1.0,
                0.0,
            ],
        })

    def test_round_trip_float_values(self):
        self.assert_json_round_trip({
            "values": [
                0.0,
                -0.0,
                1.25,
                -1.25,
                1e100,
                1e-100,
            ],
        })

    def test_round_trip_preserves_negative_zero(self):
        encoded = _encode_json_object({
            "value": -0.0,
        })

        decoded = _decode_json_object(encoded)

        self.assertIs(type(decoded["value"]), float)
        self.assertEqual(
            repr(decoded["value"]),
            "-0.0",
        )

        self.assertEqual(
            _encode_json_object(decoded),
            encoded,
        )

    def test_round_trip_preserves_key_order(self):
        self.assert_json_round_trip({
            "z": 1,
            "a": 2,
            "m": 3,
        })

    def test_round_trip_preserves_duplicate_array_values(self):
        self.assert_json_round_trip({
            "scopes": [
                "user:read:chat",
                "user:write:chat",
                "user:read:chat",
            ],
        })

    def test_external_json_is_normalized(self):
        original = (
            b' { "value" : "\\u65e5" } '
        )

        decoded = _decode_json_object(original)
        encoded = _encode_json_object(decoded)

        self.assertEqual(
            decoded,
            {"value": "日"},
        )

        self.assertNotEqual(encoded, original)

        self.assertEqual(
            _encode_json_object(
                _decode_json_object(encoded)
            ),
            encoded,
        )

    def test_round_trip_does_not_modify_input(self):
        data = {
            "items": [
                {"value": "example"},
                None,
                True,
            ],
        }

        original = {
            "items": [
                {"value": "example"},
                None,
                True,
            ],
        }

        self.assert_json_round_trip(data)

        self.assertEqual(data, original)


class JsonCombinedInvalidTests(unittest.TestCase):

    def test_rejects_duplicate_key_and_invalid_constant(self):
        data = (
            b'{"value":1,"value":2,"other":NaN}'
        )

        with self.assertRaises(AuthSchemaInvalidError):
            _decode_json_object(data)

    def test_rejects_duplicate_key_and_invalid_unicode(self):
        data = (
            b'{"value":"\\ud800","value":"example"}'
        )

        with self.assertRaises(AuthSchemaInvalidError):
            _decode_json_object(data)

    def test_rejects_invalid_unicode_and_float_overflow(self):
        data = (
            b'{"value":"\\ud800","number":1e999}'
        )

        with self.assertRaises(AuthSchemaInvalidError):
            _decode_json_object(data)

    def test_rejects_huge_integer_and_duplicate_key(self):
        data = (
            b'{"value":'
            + b"9" * 10000
            + b',"value":1}'
        )

        with self.assertRaises(AuthSchemaInvalidError):
            _decode_json_object(data)

    def test_rejects_bom_and_invalid_json(self):
        data = b"\xef\xbb\xbf" + b'{"value":'

        with self.assertRaises(AuthSchemaInvalidError):
            _decode_json_object(data)

    def test_rejects_invalid_utf8_and_duplicate_key(self):
        data = (
            b'{"value":1,"value":"\xff"}'
        )

        with self.assertRaises(AuthSchemaInvalidError):
            _decode_json_object(data)

    def test_rejects_excessive_nesting_and_nan(self):
        depth = MAX_JSON_NESTING_DEPTH + 1

        data = (
            b'{"value":'
            + b"[" * depth
            + b"NaN"
            + b"]" * depth
            + b"}"
        )

        with self.assertRaises(AuthSchemaInvalidError):
            _decode_json_object(data)

    def test_rejects_excessive_size_and_invalid_json(self):
        data = (
            b'{"value":"'
            + b"a" * MAX_PRIVATE_FILE_BYTES
        )

        with self.assertRaises(AuthSchemaInvalidError):
            _decode_json_object(data)

    def test_rejects_invalid_unicode_and_unsupported_type(self):
        data = {
            "unicode": "\ud800",
            "unsupported": object(),
        }

        with self.assertRaises(AuthSchemaInvalidError):
            _encode_json_object(data)

    def test_rejects_huge_integer_and_nonfinite_float(self):
        data = {
            "integer": 10 ** 10000,
            "float": float("inf"),
        }

        with self.assertRaises(AuthSchemaInvalidError):
            _encode_json_object(data)

    def test_rejects_circular_reference_and_invalid_key(self):
        data = {}

        data["self"] = data
        data[123] = "example"

        with self.assertRaises(AuthSchemaInvalidError):
            _encode_json_object(data)

    def test_rejects_oversized_value_and_invalid_unicode(self):
        data = {
            "value": "a" * MAX_PRIVATE_FILE_BYTES,
            "unicode": "\ud800",
        }

        with self.assertRaises(AuthSchemaInvalidError):
            _encode_json_object(data)


class JsonCombinedBoundaryTests(unittest.TestCase):

    def make_nested_value(self, value, depth):
        for _ in range(depth - 1):
            value = [value]

        return {"value": value}

    def make_exact_size_object(self, data):
        data["padding"] = ""

        overhead = len(
            _encode_json_object(data)
        )

        self.assertLessEqual(
            overhead,
            MAX_PRIVATE_FILE_BYTES,
        )

        data["padding"] = "a" * (
            MAX_PRIVATE_FILE_BYTES - overhead
        )

        return data

    def test_accepts_exact_size_with_unicode(self):
        data = self.make_exact_size_object({
            "value": "日本語🎵",
        })

        encoded = _encode_json_object(data)

        self.assertEqual(
            len(encoded),
            MAX_PRIVATE_FILE_BYTES,
        )

        self.assertEqual(
            _decode_json_object(encoded),
            data,
        )

    def test_rejects_unicode_object_one_byte_above_limit(self):
        data = self.make_exact_size_object({
            "value": "日本語🎵",
        })

        data["padding"] += "a"

        with self.assertRaises(AuthSchemaInvalidError):
            _encode_json_object(data)

    def test_accepts_exact_size_with_escaped_characters(self):
        data = self.make_exact_size_object({
            "value": '"\\\n\t\x00',
        })

        encoded = _encode_json_object(data)

        self.assertEqual(
            len(encoded),
            MAX_PRIVATE_FILE_BYTES,
        )

        self.assertEqual(
            _decode_json_object(encoded),
            data,
        )

    def test_rejects_escaped_object_one_byte_above_limit(self):
        data = self.make_exact_size_object({
            "value": '"\\\n\t\x00',
        })

        data["padding"] += "a"

        with self.assertRaises(AuthSchemaInvalidError):
            _encode_json_object(data)

    def test_accepts_exact_depth_with_unicode(self):
        data = self.make_nested_value(
            "日本語🎵",
            MAX_JSON_NESTING_DEPTH,
        )

        self.assertEqual(
            _decode_json_object(
                _encode_json_object(data)
            ),
            data,
        )

    def test_rejects_unicode_one_level_above_depth_limit(self):
        data = self.make_nested_value(
            "日本語🎵",
            MAX_JSON_NESTING_DEPTH + 1,
        )

        with self.assertRaises(AuthSchemaInvalidError):
            _encode_json_object(data)

    def test_accepts_exact_depth_and_exact_size(self):
        data = self.make_nested_value(
            "日本語🎵",
            MAX_JSON_NESTING_DEPTH,
        )

        data = self.make_exact_size_object(data)

        encoded = _encode_json_object(data)

        self.assertEqual(
            len(encoded),
            MAX_PRIVATE_FILE_BYTES,
        )

        self.assertEqual(
            _decode_json_object(encoded),
            data,
        )

    def test_rejects_exact_depth_and_excessive_size(self):
        data = self.make_nested_value(
            "日本語🎵",
            MAX_JSON_NESTING_DEPTH,
        )

        data = self.make_exact_size_object(data)
        data["padding"] += "a"

        with self.assertRaises(AuthSchemaInvalidError):
            _encode_json_object(data)

    def test_decode_accepts_exact_depth_and_exact_size(self):
        depth = MAX_JSON_NESTING_DEPTH - 1

        data = (
            b'{"value":'
            + b"[" * depth
            + b'"example"'
            + b"]" * depth
            + b"}"
        )

        data += b" " * (
            MAX_PRIVATE_FILE_BYTES - len(data)
        )

        self.assertEqual(
            len(data),
            MAX_PRIVATE_FILE_BYTES,
        )

        result = _decode_json_object(data)

        self.assertEqual(
            result,
            self.make_nested_value(
                "example",
                MAX_JSON_NESTING_DEPTH,
            ),
        )

    def test_decode_rejects_excessive_depth_at_exact_size(self):
        depth = MAX_JSON_NESTING_DEPTH

        data = (
            b'{"value":'
            + b"[" * depth
            + b'"example"'
            + b"]" * depth
            + b"}"
        )

        data += b" " * (
            MAX_PRIVATE_FILE_BYTES - len(data)
        )

        self.assertEqual(
            len(data),
            MAX_PRIVATE_FILE_BYTES,
        )

        with self.assertRaises(AuthSchemaInvalidError):
            _decode_json_object(data)

    def test_decode_rejects_exact_depth_one_byte_above_size(self):
        depth = MAX_JSON_NESTING_DEPTH - 1

        data = (
            b'{"value":'
            + b"[" * depth
            + b'"example"'
            + b"]" * depth
            + b"}"
        )

        data += b" " * (
            MAX_PRIVATE_FILE_BYTES + 1 - len(data)
        )

        self.assertEqual(
            len(data),
            MAX_PRIVATE_FILE_BYTES + 1,
        )

        with self.assertRaises(AuthSchemaInvalidError):
            _decode_json_object(data)


class JsonEnumCoverageTests(unittest.TestCase):

    ENUM_TYPES = (
        ValidationState,
        RefreshState,
        DisconnectState,
        RejectionReason,
        AuthState,
        OperationState,
        PersistenceState,
        OwnershipState,
        AuthErrorCode,
    )

    def assert_enum_round_trip(self, enum_type):
        for member in enum_type:
            with self.subTest(
                enum_type=enum_type.__name__,
                member=member.name,
            ):
                encoded = _encode_json_object({
                    "value": member.value,
                })

                decoded = _decode_json_object(encoded)

                restored = _require_enum(
                    decoded["value"],
                    enum_type,
                )

                self.assertIs(restored, member)

    def test_round_trip_all_validation_states(self):
        self.assert_enum_round_trip(ValidationState)

    def test_round_trip_all_refresh_states(self):
        self.assert_enum_round_trip(RefreshState)

    def test_round_trip_all_disconnect_states(self):
        self.assert_enum_round_trip(DisconnectState)

    def test_round_trip_all_rejection_reasons(self):
        self.assert_enum_round_trip(RejectionReason)

    def test_round_trip_all_auth_states(self):
        self.assert_enum_round_trip(AuthState)

    def test_round_trip_all_operation_states(self):
        self.assert_enum_round_trip(OperationState)

    def test_round_trip_all_persistence_states(self):
        self.assert_enum_round_trip(PersistenceState)

    def test_round_trip_all_ownership_states(self):
        self.assert_enum_round_trip(OwnershipState)

    def test_round_trip_all_auth_error_codes(self):
        self.assert_enum_round_trip(AuthErrorCode)

    def test_all_enum_values_are_plain_strings(self):
        for enum_type in self.ENUM_TYPES:
            for member in enum_type:
                with self.subTest(
                    enum_type=enum_type.__name__,
                    member=member.name,
                ):
                    self.assertIs(
                        type(member.value),
                        str,
                    )

    def test_all_enum_types_reject_unknown_value(self):
        for enum_type in self.ENUM_TYPES:
            with self.subTest(
                enum_type=enum_type.__name__,
            ):
                with self.assertRaises(
                    AuthSchemaInvalidError
                ):
                    _require_enum(
                        "__unknown_enum_value__",
                        enum_type,
                    )

    def test_all_enum_types_reject_raw_enum_instances(self):
        for enum_type in self.ENUM_TYPES:
            for member in enum_type:
                with self.subTest(
                    enum_type=enum_type.__name__,
                    member=member.name,
                ):
                    with self.assertRaises(
                        AuthSchemaInvalidError
                    ):
                        _require_enum(
                            member,
                            enum_type,
                        )

    def test_all_enum_types_reject_direct_json_encoding(self):
        for enum_type in self.ENUM_TYPES:
            for member in enum_type:
                with self.subTest(
                    enum_type=enum_type.__name__,
                    member=member.name,
                ):
                    with self.assertRaises(
                        AuthSchemaInvalidError
                    ):
                        _encode_json_object({
                            "value": member,
                        })


class JsonTracebackSecurityTests(unittest.TestCase):
    """
    JSON検証時の例外および通常のトレースバックに
    機密情報が含まれないことを確認する。
    """

    def assert_safe_exception(
        self,
        operation,
        secret,
        expected_error=AuthSchemaInvalidError,
    ):
        try:
            operation()

        except expected_error as error:
            self.assertIs(
                type(error),
                expected_error,
            )

            self.assertIsNotNone(
                error.__traceback__
            )

            self.assertNotIn(
                secret,
                str(error),
            )

            self.assertNotIn(
                secret,
                repr(error),
            )

            self.assertNotIn(
                secret,
                repr(error.args),
            )

            self.assertIsNone(
                error.__cause__
            )

            self.assertIsNone(
                error.__context__
            )

            formatted = "".join(
                traceback.format_exception(
                    type(error),
                    error,
                    error.__traceback__,
                    chain=True,
                )
            )

            self.assertIn(
                "Traceback (most recent call last):",
                formatted,
            )

            self.assertIn(
                expected_error.__name__,
                formatted,
            )

            self.assertNotIn(
                secret,
                formatted,
            )

        else:
            self.fail(
                "Expected schema exception was not raised"
            )

    def test_malformed_json_traceback_is_safe(self):
        secret = "dummy_secret_malformed_json"

        data = (
            b'{"access_token":"'
            + secret.encode("utf-8")
            + b'",'
        )

        self.assert_safe_exception(
            lambda: _decode_json_object(data),
            secret,
        )

    def test_invalid_utf8_traceback_is_safe(self):
        secret = "dummy_secret_invalid_utf8"

        data = (
            b'{"access_token":"'
            + secret.encode("utf-8")
            + b'\xff"}'
        )

        self.assert_safe_exception(
            lambda: _decode_json_object(data),
            secret,
        )

    def test_duplicate_key_traceback_is_safe(self):
        secret = "dummy_secret_duplicate_key"

        key = secret.encode("utf-8")

        data = (
            b'{"'
            + key
            + b'":1,"'
            + key
            + b'":2}'
        )

        self.assert_safe_exception(
            lambda: _decode_json_object(data),
            secret,
        )

    def test_nonfinite_number_traceback_is_safe(self):
        secret = "dummy_secret_nonfinite_number"

        data = (
            b'{"access_token":"'
            + secret.encode("utf-8")
            + b'","value":NaN}'
        )

        self.assert_safe_exception(
            lambda: _decode_json_object(data),
            secret,
        )

    def test_surrogate_traceback_is_safe(self):
        secret = "dummy_secret_surrogate"

        data = (
            b'{"access_token":"'
            + secret.encode("utf-8")
            + b'","value":"\\ud800"}'
        )

        self.assert_safe_exception(
            lambda: _decode_json_object(data),
            secret,
        )

    def test_excessive_nesting_traceback_is_safe(self):
        secret = "dummy_secret_excessive_nesting"

        depth = MAX_JSON_NESTING_DEPTH + 1

        data = (
            b'{"access_token":"'
            + secret.encode("utf-8")
            + b'","value":'
            + b"[" * depth
            + b"0"
            + b"]" * depth
            + b"}"
        )

        self.assert_safe_exception(
            lambda: _decode_json_object(data),
            secret,
        )

    def test_huge_integer_traceback_is_safe(self):
        secret = "dummy_secret_huge_integer"

        data = (
            b'{"access_token":"'
            + secret.encode("utf-8")
            + b'","value":'
            + b"9" * 10000
            + b"}"
        )

        self.assert_safe_exception(
            lambda: _decode_json_object(data),
            secret,
        )

    def test_oversized_input_traceback_is_safe(self):
        secret = "dummy_secret_oversized_input"

        data = (
            b'{"access_token":"'
            + secret.encode("utf-8")
            + b"a" * MAX_PRIVATE_FILE_BYTES
            + b'"}'
        )

        self.assert_safe_exception(
            lambda: _decode_json_object(data),
            secret,
        )

    def test_invalid_encode_type_traceback_is_safe(self):
        secret = "dummy_secret_invalid_encode_type"

        data = {
            "access_token": secret,
            "value": object(),
        }

        self.assert_safe_exception(
            lambda: _encode_json_object(data),
            secret,
        )

    def test_circular_reference_traceback_is_safe(self):
        secret = "dummy_secret_circular_reference"

        data = {
            "access_token": secret,
        }

        data["value"] = data

        self.assert_safe_exception(
            lambda: _encode_json_object(data),
            secret,
        )

    def test_oversized_output_traceback_is_safe(self):
        secret = "dummy_secret_oversized_output"

        data = {
            "access_token": secret,
            "value": "a" * MAX_PRIVATE_FILE_BYTES,
        }

        self.assert_safe_exception(
            lambda: _encode_json_object(data),
            secret,
        )

    def test_encode_surrogate_traceback_is_safe(self):
        secret = "dummy_secret_encode_surrogate"

        data = {
            "access_token": secret,
            "value": "\ud800",
        }

        self.assert_safe_exception(
            lambda: _encode_json_object(data),
            secret,
        )

    def test_internal_decode_exception_is_sanitized(self):
        secret = "dummy_secret_internal_decode"

        data = b'{"value":1}'

        with patch(
            "twitch.auth_schema.json.loads",
            side_effect=ValueError(secret),
        ):
            self.assert_safe_exception(
                lambda: _decode_json_object(data),
                secret,
            )

    def test_internal_encode_exception_is_sanitized(self):
        secret = "dummy_secret_internal_encode"

        data = {
            "value": 1,
        }

        with patch(
            "twitch.auth_schema.json.JSONEncoder.iterencode",
            side_effect=TypeError(secret),
        ):
            self.assert_safe_exception(
                lambda: _encode_json_object(data),
                secret,
            )

    def test_invalid_string_traceback_is_safe(self):
        secret = "dummy_secret_invalid_string"

        value = secret + "\n"

        self.assert_safe_exception(
            lambda: _require_string(value),
            secret,
        )

    def test_unknown_enum_traceback_is_safe(self):
        secret = "dummy_secret_unknown_enum"

        self.assert_safe_exception(
            lambda: _require_enum(
                secret,
                AuthState,
            ),
            secret,
        )

    def test_unknown_field_traceback_is_safe(self):
        secret = "dummy_secret_unknown_field"

        data = {
            "value": 1,
            secret: 2,
        }

        self.assert_safe_exception(
            lambda: _require_exact_fields(
                data,
                frozenset({"value"}),
            ),
            secret,
        )

    def test_unsupported_version_traceback_is_safe(self):
        version = 987654321012345678

        self.assert_safe_exception(
            lambda: _require_schema_version(
                version,
                supported_version=1,
            ),
            str(version),
            expected_error=AuthSchemaUnsupportedError,
        )


class StoredTokenFieldDefinitionTests(unittest.TestCase):
    """
    StoredToken保存スキーマの必須フィールドを検証する。
    """

    EXPECTED_FIELDS = frozenset(
        {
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
        }
    )

    def test_field_definition_is_frozenset(self):
        self.assertIs(
            type(_STORED_TOKEN_FIELDS),
            frozenset,
        )

    def test_field_count(self):
        self.assertEqual(
            len(_STORED_TOKEN_FIELDS),
            19,
        )

    def test_exact_field_definition(self):
        self.assertEqual(
            _STORED_TOKEN_FIELDS,
            self.EXPECTED_FIELDS,
        )

    def test_all_field_names_are_plain_strings(self):
        for name in _STORED_TOKEN_FIELDS:
            with self.subTest(field=name):
                self.assertIs(
                    type(name),
                    str,
                )

    def test_field_definition_matches_model(self):
        model_fields = frozenset(
            item.name
            for item in fields(StoredToken)
        )

        self.assertEqual(
            _STORED_TOKEN_FIELDS,
            model_fields,
        )

    def test_nullable_fields_are_required(self):
        nullable_fields = frozenset(
            {
                "expected_user_id",
                "user_id",
                "login",
                "validated_at",
                "rejection_reason",
            }
        )

        self.assertTrue(
            nullable_fields.issubset(
                _STORED_TOKEN_FIELDS
            )
        )

    def test_sensitive_fields_are_required(self):
        self.assertIn(
            "access_token",
            _STORED_TOKEN_FIELDS,
        )

        self.assertIn(
            "refresh_token",
            _STORED_TOKEN_FIELDS,
        )

    def test_unexpected_sensitive_fields_are_excluded(self):
        unexpected_fields = frozenset(
            {
                "client_secret",
                "device_code",
                "user_code",
                "verification_uri",
                "authorization_url",
                "headers",
                "response",
                "exception",
                "traceback",
            }
        )

        self.assertTrue(
            _STORED_TOKEN_FIELDS.isdisjoint(
                unexpected_fields
            )
        )


class StoredTokenFixedFieldTests(unittest.TestCase):
    """
    StoredTokenのスキーマバージョン、
    認証方式およびトークン種別を検証する。
    """

    def test_accepts_supported_schema_version(self):
        self.assertEqual(
            _require_stored_token_schema_version(1),
            1,
        )

    def test_rejects_unsupported_schema_version(self):
        with self.assertRaises(AuthSchemaUnsupportedError):
            _require_stored_token_schema_version(2)

    def test_rejects_maximum_unsupported_schema_version(self):
        with self.assertRaises(AuthSchemaUnsupportedError):
            _require_stored_token_schema_version(
                MAX_SCHEMA_INTEGER
            )

    def test_rejects_zero_schema_version(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_stored_token_schema_version(0)

    def test_rejects_negative_schema_version(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_stored_token_schema_version(-1)

    def test_rejects_boolean_schema_version(self):
        for value in (True, False):
            with self.subTest(value=value):
                with self.assertRaises(AuthSchemaInvalidError):
                    _require_stored_token_schema_version(value)

    def test_rejects_non_integer_schema_version(self):
        for value in ("1", 1.0, None, [], {}):
            with self.subTest(value=value):
                with self.assertRaises(AuthSchemaInvalidError):
                    _require_stored_token_schema_version(value)

    def test_rejects_out_of_range_schema_version(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_stored_token_schema_version(
                MAX_SCHEMA_INTEGER + 1
            )

    def test_accepts_device_code_auth_method(self):
        self.assertEqual(
            _require_stored_token_auth_method(
                "device_code"
            ),
            "device_code",
        )

    def test_rejects_unknown_auth_method(self):
        for value in (
            "authorization_code",
            "client_credentials",
            "implicit",
        ):
            with self.subTest(value=value):
                with self.assertRaises(AuthSchemaInvalidError):
                    _require_stored_token_auth_method(value)

    def test_rejects_auth_method_case_variations(self):
        for value in (
            "DEVICE_CODE",
            "Device_Code",
        ):
            with self.subTest(value=value):
                with self.assertRaises(AuthSchemaInvalidError):
                    _require_stored_token_auth_method(value)

    def test_rejects_auth_method_whitespace(self):
        for value in (
            " device_code",
            "device_code ",
            "device code",
            "device_code\n",
        ):
            with self.subTest(value=value):
                with self.assertRaises(AuthSchemaInvalidError):
                    _require_stored_token_auth_method(value)

    def test_rejects_empty_auth_method(self):
        for value in ("", " ", "\t"):
            with self.subTest(value=value):
                with self.assertRaises(AuthSchemaInvalidError):
                    _require_stored_token_auth_method(value)

    def test_rejects_non_string_auth_method(self):
        for value in (None, True, 1, 1.0, [], {}):
            with self.subTest(value=value):
                with self.assertRaises(AuthSchemaInvalidError):
                    _require_stored_token_auth_method(value)

    def test_accepts_bearer_token_type(self):
        self.assertEqual(
            _require_stored_token_type("bearer"),
            "bearer",
        )

    def test_rejects_unknown_token_type(self):
        for value in (
            "basic",
            "oauth",
            "jwt",
        ):
            with self.subTest(value=value):
                with self.assertRaises(AuthSchemaInvalidError):
                    _require_stored_token_type(value)

    def test_rejects_token_type_case_variations(self):
        for value in ("Bearer", "BEARER"):
            with self.subTest(value=value):
                with self.assertRaises(AuthSchemaInvalidError):
                    _require_stored_token_type(value)

    def test_rejects_token_type_whitespace(self):
        for value in (
            " bearer",
            "bearer ",
            "bear er",
            "bearer\n",
        ):
            with self.subTest(value=value):
                with self.assertRaises(AuthSchemaInvalidError):
                    _require_stored_token_type(value)

    def test_rejects_empty_token_type(self):
        for value in ("", " ", "\t"):
            with self.subTest(value=value):
                with self.assertRaises(AuthSchemaInvalidError):
                    _require_stored_token_type(value)

    def test_rejects_non_string_token_type(self):
        for value in (None, True, 1, 1.0, [], {}):
            with self.subTest(value=value):
                with self.assertRaises(AuthSchemaInvalidError):
                    _require_stored_token_type(value)

    def test_auth_method_error_does_not_expose_input(self):
        secret = "dummy_secret_auth_method"

        with self.assertRaises(AuthSchemaInvalidError) as caught:
            _require_stored_token_auth_method(secret)

        error = caught.exception

        self.assertNotIn(secret, str(error))
        self.assertNotIn(secret, repr(error))
        self.assertNotIn(secret, repr(error.args))
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)

    def test_token_type_error_does_not_expose_input(self):
        secret = "dummy_secret_token_type"

        with self.assertRaises(AuthSchemaInvalidError) as caught:
            _require_stored_token_type(secret)

        error = caught.exception

        self.assertNotIn(secret, str(error))
        self.assertNotIn(secret, repr(error))
        self.assertNotIn(secret, repr(error.args))
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)

    def test_schema_version_error_does_not_expose_input(self):
        version = 987654321012345678

        with self.assertRaises(
            AuthSchemaUnsupportedError
        ) as caught:
            _require_stored_token_schema_version(version)

        error = caught.exception

        self.assertNotIn(str(version), str(error))
        self.assertNotIn(str(version), repr(error))
        self.assertNotIn(str(version), repr(error.args))
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)


class StoredTokenJsonFieldTests(unittest.TestCase):
    """
    StoredTokenのJSONフィールドの基本検証を確認する。
    """

    def make_data(self):
        return {
            "schema_version": 1,
            "auth_method": "device_code",
            "client_id": "example_client_id",
            "generation": 1,
            "expected_user_id": None,
            "user_id": None,
            "login": None,
            "access_token": "example_access_token",
            "refresh_token": "example_refresh_token",
            "token_type": "bearer",
            "scopes": [],
            "issued_at": 1796000000,
            "expires_at": 1796014400,
            "validated_at": None,
            "updated_at": 1796000000,
            "validation_state": "pending",
            "refresh_state": "idle",
            "disconnect_state": "none",
            "rejection_reason": None,
        }

    def test_accepts_valid_data(self):
        result = _validate_stored_token_json_fields(
            self.make_data()
        )

        self.assertIs(type(result), dict)
        self.assertEqual(
            frozenset(result),
            _STORED_TOKEN_FIELDS,
        )

    def test_preserves_field_order(self):
        data = self.make_data()

        result = _validate_stored_token_json_fields(data)

        self.assertEqual(
            tuple(result),
            tuple(data),
        )

    def test_accepts_reversed_field_order(self):
        data = self.make_data()
        reversed_data = dict(
            reversed(tuple(data.items()))
        )

        self.assertEqual(
            _validate_stored_token_json_fields(
                reversed_data
            ),
            _validate_stored_token_json_fields(data),
        )

    def test_returns_new_dictionary(self):
        data = self.make_data()

        result = _validate_stored_token_json_fields(data)

        self.assertIsNot(result, data)

    def test_does_not_modify_input(self):
        data = self.make_data()
        original = self.make_data()

        _validate_stored_token_json_fields(data)

        self.assertEqual(data, original)

    def test_preserves_string_values(self):
        data = self.make_data()

        result = _validate_stored_token_json_fields(data)

        for field in (
            "auth_method",
            "client_id",
            "access_token",
            "refresh_token",
            "token_type",
        ):
            with self.subTest(field=field):
                self.assertEqual(
                    result[field],
                    data[field],
                )

    def test_preserves_integer_values(self):
        data = self.make_data()

        result = _validate_stored_token_json_fields(data)

        for field in (
            "schema_version",
            "generation",
            "issued_at",
            "expires_at",
            "updated_at",
        ):
            with self.subTest(field=field):
                self.assertIs(type(result[field]), int)
                self.assertEqual(
                    result[field],
                    data[field],
                )

    def test_preserves_nullable_fields(self):
        result = _validate_stored_token_json_fields(
            self.make_data()
        )

        for field in (
            "expected_user_id",
            "user_id",
            "login",
            "validated_at",
            "rejection_reason",
        ):
            with self.subTest(field=field):
                self.assertIsNone(result[field])

    def test_accepts_non_null_optional_strings(self):
        data = self.make_data()

        data["expected_user_id"] = "123456789"
        data["user_id"] = "123456789"
        data["login"] = "example_user"

        result = _validate_stored_token_json_fields(data)

        for field in (
            "expected_user_id",
            "user_id",
            "login",
        ):
            with self.subTest(field=field):
                self.assertEqual(
                    result[field],
                    data[field],
                )

    def test_accepts_non_null_validated_at(self):
        data = self.make_data()
        data["validated_at"] = 1796000001

        result = _validate_stored_token_json_fields(data)

        self.assertEqual(
            result["validated_at"],
            1796000001,
        )

    def test_converts_scopes_to_tuple(self):
        data = self.make_data()
        data["scopes"] = [
            "user:read:chat",
            "user:write:chat",
        ]

        result = _validate_stored_token_json_fields(data)

        self.assertIs(type(result["scopes"]), tuple)
        self.assertEqual(
            result["scopes"],
            (
                "user:read:chat",
                "user:write:chat",
            ),
        )

    def test_preserves_scope_order_and_duplicates(self):
        data = self.make_data()
        data["scopes"] = [
            "user:write:chat",
            "example:extra:scope",
            "user:read:chat",
            "user:write:chat",
        ]

        result = _validate_stored_token_json_fields(data)

        self.assertEqual(
            result["scopes"],
            tuple(data["scopes"]),
        )

    def test_converts_default_enum_values(self):
        result = _validate_stored_token_json_fields(
            self.make_data()
        )

        self.assertIs(
            result["validation_state"],
            ValidationState.PENDING,
        )
        self.assertIs(
            result["refresh_state"],
            RefreshState.IDLE,
        )
        self.assertIs(
            result["disconnect_state"],
            DisconnectState.NONE,
        )

    def test_accepts_all_validation_states(self):
        for member in ValidationState:
            with self.subTest(member=member):
                data = self.make_data()
                data["validation_state"] = member.value

                result = _validate_stored_token_json_fields(
                    data
                )

                self.assertIs(
                    result["validation_state"],
                    member,
                )

    def test_accepts_all_refresh_states(self):
        for member in RefreshState:
            with self.subTest(member=member):
                data = self.make_data()
                data["refresh_state"] = member.value

                result = _validate_stored_token_json_fields(
                    data
                )

                self.assertIs(
                    result["refresh_state"],
                    member,
                )

    def test_accepts_all_disconnect_states(self):
        for member in DisconnectState:
            with self.subTest(member=member):
                data = self.make_data()
                data["disconnect_state"] = member.value

                result = _validate_stored_token_json_fields(
                    data
                )

                self.assertIs(
                    result["disconnect_state"],
                    member,
                )

    def test_accepts_all_rejection_reasons(self):
        for member in RejectionReason:
            with self.subTest(member=member):
                data = self.make_data()
                data["rejection_reason"] = member.value

                result = _validate_stored_token_json_fields(
                    data
                )

                self.assertIs(
                    result["rejection_reason"],
                    member,
                )

    def test_accepts_maximum_generation(self):
        data = self.make_data()
        data["generation"] = MAX_SCHEMA_INTEGER

        result = _validate_stored_token_json_fields(data)

        self.assertEqual(
            result["generation"],
            MAX_SCHEMA_INTEGER,
        )

    def test_accepts_timestamp_boundaries(self):
        for field in (
            "issued_at",
            "expires_at",
            "validated_at",
            "updated_at",
        ):
            for value in (0, MAX_SCHEMA_INTEGER):
                with self.subTest(
                    field=field,
                    value=value,
                ):
                    data = self.make_data()
                    data[field] = value

                    result = (
                        _validate_stored_token_json_fields(
                            data
                        )
                    )

                    self.assertEqual(
                        result[field],
                        value,
                    )

    def test_rejects_non_object_input(self):
        for value in (None, [], (), "", 1, True):
            with self.subTest(value=value):
                with self.assertRaises(
                    AuthSchemaInvalidError
                ):
                    _validate_stored_token_json_fields(
                        value
                    )

    def test_rejects_dictionary_subclass(self):
        class CustomDict(dict):
            pass

        with self.assertRaises(AuthSchemaInvalidError):
            _validate_stored_token_json_fields(
                CustomDict(self.make_data())
            )

    def test_rejects_every_missing_field(self):
        for field in _STORED_TOKEN_FIELDS:
            with self.subTest(field=field):
                data = self.make_data()
                del data[field]

                with self.assertRaises(
                    AuthSchemaInvalidError
                ):
                    _validate_stored_token_json_fields(
                        data
                    )

    def test_rejects_unknown_field(self):
        data = self.make_data()
        data["unknown_field"] = "example"

        with self.assertRaises(AuthSchemaInvalidError):
            _validate_stored_token_json_fields(data)

    def test_rejects_non_string_field_name(self):
        data = self.make_data()
        data[123] = "example"

        with self.assertRaises(AuthSchemaInvalidError):
            _validate_stored_token_json_fields(data)

    def test_rejects_non_string_keys_before_version_check(self):
        for key in (
            123,
            True,
            None,
            1.5,
            b"example",
            ("example",),
        ):
            with self.subTest(
                key_type=type(key).__name__,
            ):
                data = self.make_data()
                data["schema_version"] = 2
                data[key] = "example"

                with self.assertRaises(
                    AuthSchemaInvalidError
                ):
                    _validate_stored_token_json_fields(
                        data
                    )

    def test_rejects_string_subclass_key(self):
        class CustomString(str):
            pass

        data = self.make_data()
        data[CustomString("example_field")] = "example"

        with self.assertRaises(AuthSchemaInvalidError):
            _validate_stored_token_json_fields(data)

    def test_rejects_string_subclass_key_before_version_check(self):
        class CustomString(str):
            pass

        data = self.make_data()
        data["schema_version"] = 2
        data[CustomString("example_field")] = "example"

        with self.assertRaises(AuthSchemaInvalidError):
            _validate_stored_token_json_fields(data)

    def test_rejects_non_string_key_before_missing_version(self):
        data = self.make_data()
        del data["schema_version"]
        data[123] = "example"

        with self.assertRaises(
            AuthSchemaInvalidError
        ) as context:
            _validate_stored_token_json_fields(data)

        self.assertEqual(
            str(context.exception),
            "認証情報のフィールド名の型が不正です。",
        )

    def test_non_string_key_error_does_not_expose_input(self):
        secret = "private_example_key_value"

        data = self.make_data()
        data["schema_version"] = 2
        data[(secret,)] = secret

        with self.assertRaises(
            AuthSchemaInvalidError
        ) as context:
            _validate_stored_token_json_fields(data)

        error = context.exception

        self.assertNotIn(secret, str(error))
        self.assertNotIn(secret, repr(error))
        self.assertNotIn(secret, repr(error.args))
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)

    def test_rejects_custom_key_without_lookup(self):
        class CustomKey:
            armed = False

            def __hash__(self):
                if self.armed:
                    raise AssertionError(
                        "Unexpected key hashing"
                    )

                return hash("schema_version")

            def __eq__(self, other):
                if self.armed:
                    raise AssertionError(
                        "Unexpected key comparison"
                    )

                return self is other

        data = self.make_data()
        del data["schema_version"]

        key = CustomKey()
        data[key] = 1

        key.armed = True

        with self.assertRaises(
            AuthSchemaInvalidError
        ) as context:
            _validate_stored_token_json_fields(data)

        self.assertEqual(
            str(context.exception),
            "認証情報のフィールド名の型が不正です。",
        )

        self.assertIsNone(
            context.exception.__cause__
        )

        self.assertIsNone(
            context.exception.__context__
        )

    def test_rejects_custom_key_before_unsupported_version(self):
        class CustomKey:
            armed = False

            def __hash__(self):
                if self.armed:
                    raise AssertionError(
                        "Unexpected key hashing"
                    )

                return hash("schema_version")

            def __eq__(self, other):
                if self.armed:
                    raise AssertionError(
                        "Unexpected key comparison"
                    )

                return self is other

        data = self.make_data()
        del data["schema_version"]
        del data["client_id"]

        key = CustomKey()
        data[key] = 1
        data["schema_version"] = 2

        key.armed = True

        with self.assertRaises(
            AuthSchemaInvalidError
        ) as context:
            _validate_stored_token_json_fields(data)

        self.assertEqual(
            str(context.exception),
            "認証情報のフィールド名の型が不正です。",
        )

        self.assertIsNone(
            context.exception.__cause__
        )

        self.assertIsNone(
            context.exception.__context__
        )

    def test_compound_invalid_json_does_not_expose_secrets(self):
        secrets = (
            "private_example_access_token",
            "private_example_refresh_token",
            "private_example_client_id",
            "private_example_unknown_field",
            "private_example_unknown_value",
        )

        data = self.make_data()

        data["access_token"] = secrets[0]
        data["refresh_token"] = secrets[1]
        data["client_id"] = secrets[2]
        data[secrets[3]] = secrets[4]

        data["generation"] = 0
        data["validation_state"] = "invalid_state"

        del data["issued_at"]

        try:
            _validate_stored_token_json_fields(data)

        except AuthSchemaInvalidError as error:
            self.assertIs(
                type(error),
                AuthSchemaInvalidError,
            )

            self.assertEqual(
                str(error),
                "認証情報に必須フィールドがありません。",
            )

            self.assertIsNone(error.__cause__)
            self.assertIsNone(error.__context__)

            representations = (
                str(error),
                repr(error),
                repr(error.args),
                "".join(
                    traceback.format_exception(
                        type(error),
                        error,
                        error.__traceback__,
                        chain=True,
                    )
                ),
            )

            for index, secret in enumerate(secrets):
                with self.subTest(secret_index=index):
                    for representation in representations:
                        self.assertNotIn(
                            secret,
                            representation,
                        )

        else:
            self.fail(
                "複合異常入力が拒否されませんでした。"
            )

    def test_rejects_unsupported_schema_version(self):
        data = self.make_data()
        data["schema_version"] = 2

        with self.assertRaises(
            AuthSchemaUnsupportedError
        ):
            _validate_stored_token_json_fields(data)

    def test_checks_version_before_exact_fields(self):
        data = {
            "schema_version": 2,
            "future_field": "example",
        }

        with self.assertRaises(
            AuthSchemaUnsupportedError
        ):
            _validate_stored_token_json_fields(data)

    def test_rejects_invalid_fixed_fields(self):
        invalid_fields = (
            ("schema_version", True),
            ("auth_method", "authorization_code"),
            ("token_type", "Bearer"),
        )

        for field, value in invalid_fields:
            with self.subTest(field=field):
                data = self.make_data()
                data[field] = value

                with self.assertRaises(
                    AuthSchemaInvalidError
                ):
                    _validate_stored_token_json_fields(
                        data
                    )

    def test_rejects_invalid_required_strings(self):
        for field in (
            "client_id",
            "access_token",
            "refresh_token",
        ):
            for value in (
                None,
                "",
                " ",
                "a b",
                "a\nb",
                True,
                123,
                [],
                {},
                "\ud800",
            ):
                with self.subTest(field=field):
                    data = self.make_data()
                    data[field] = value

                    with self.assertRaises(
                        AuthSchemaInvalidError
                    ):
                        _validate_stored_token_json_fields(
                            data
                        )

    def test_rejects_invalid_optional_strings(self):
        for field in (
            "expected_user_id",
            "user_id",
            "login",
        ):
            for value in (
                "",
                " ",
                "a b",
                "a\nb",
                True,
                123,
                [],
                {},
                "\ud800",
            ):
                with self.subTest(field=field):
                    data = self.make_data()
                    data[field] = value

                    with self.assertRaises(
                        AuthSchemaInvalidError
                    ):
                        _validate_stored_token_json_fields(
                            data
                        )

    def test_rejects_invalid_generation(self):
        for value in (
            None,
            False,
            True,
            0,
            -1,
            1.0,
            "1",
            MAX_SCHEMA_INTEGER + 1,
        ):
            with self.subTest(value=value):
                data = self.make_data()
                data["generation"] = value

                with self.assertRaises(
                    AuthSchemaInvalidError
                ):
                    _validate_stored_token_json_fields(
                        data
                    )

    def test_rejects_invalid_required_timestamps(self):
        for field in (
            "issued_at",
            "expires_at",
            "updated_at",
        ):
            for value in (
                None,
                True,
                False,
                -1,
                1.0,
                "1",
                MAX_SCHEMA_INTEGER + 1,
            ):
                with self.subTest(field=field):
                    data = self.make_data()
                    data[field] = value

                    with self.assertRaises(
                        AuthSchemaInvalidError
                    ):
                        _validate_stored_token_json_fields(
                            data
                        )

    def test_rejects_invalid_optional_timestamp(self):
        for value in (
            True,
            False,
            -1,
            1.0,
            "1",
            MAX_SCHEMA_INTEGER + 1,
        ):
            with self.subTest(value=value):
                data = self.make_data()
                data["validated_at"] = value

                with self.assertRaises(
                    AuthSchemaInvalidError
                ):
                    _validate_stored_token_json_fields(
                        data
                    )

    def test_rejects_invalid_scopes(self):
        for value in (
            None,
            "",
            (),
            {},
            [None],
            [True],
            [1],
            [""],
            ["a b"],
            ["a\nb"],
            ["\ud800"],
        ):
            with self.subTest(value=value):
                data = self.make_data()
                data["scopes"] = value

                with self.assertRaises(
                    AuthSchemaInvalidError
                ):
                    _validate_stored_token_json_fields(
                        data
                    )

    def test_rejects_invalid_required_enums(self):
        for field in (
            "validation_state",
            "refresh_state",
            "disconnect_state",
        ):
            for value in (
                None,
                "",
                "unknown",
                " ",
                True,
                1,
                [],
                {},
            ):
                with self.subTest(field=field):
                    data = self.make_data()
                    data[field] = value

                    with self.assertRaises(
                        AuthSchemaInvalidError
                    ):
                        _validate_stored_token_json_fields(
                            data
                        )

    def test_rejects_invalid_rejection_reason(self):
        for value in (
            "",
            "unknown",
            " ",
            True,
            1,
            [],
            {},
        ):
            with self.subTest(value=value):
                data = self.make_data()
                data["rejection_reason"] = value

                with self.assertRaises(
                    AuthSchemaInvalidError
                ):
                    _validate_stored_token_json_fields(
                        data
                    )

    def test_rejects_enum_instances_as_json_values(self):
        enum_fields = (
            (
                "validation_state",
                ValidationState.PENDING,
            ),
            (
                "refresh_state",
                RefreshState.IDLE,
            ),
            (
                "disconnect_state",
                DisconnectState.NONE,
            ),
            (
                "rejection_reason",
                RejectionReason.ACCESS_TOKEN_INVALID,
            ),
        )

        for field, value in enum_fields:
            with self.subTest(field=field):
                data = self.make_data()
                data[field] = value

                with self.assertRaises(
                    AuthSchemaInvalidError
                ):
                    _validate_stored_token_json_fields(
                        data
                    )

    def test_error_does_not_expose_tokens(self):
        data = self.make_data()
        data["generation"] = 0

        with self.assertRaises(
            AuthSchemaInvalidError
        ) as context:
            _validate_stored_token_json_fields(data)

        error = context.exception

        for field in (
            "access_token",
            "refresh_token",
        ):
            self.assertNotIn(
                data[field],
                str(error),
            )
            self.assertNotIn(
                data[field],
                repr(error),
            )

    def test_invalid_token_error_does_not_expose_input(self):
        for field in (
            "access_token",
            "refresh_token",
        ):
            with self.subTest(field=field):
                data = self.make_data()
                secret = "private_example_token_value"
                data[field] = secret + " "

                with self.assertRaises(
                    AuthSchemaInvalidError
                ) as context:
                    _validate_stored_token_json_fields(
                        data
                    )

                self.assertNotIn(
                    secret,
                    str(context.exception),
                )
                self.assertNotIn(
                    secret,
                    repr(context.exception),
                )

    def test_does_not_validate_timestamp_relationships(self):
        data = self.make_data()
        data["expires_at"] = data["issued_at"]

        result = _validate_stored_token_json_fields(data)

        self.assertEqual(
            result["expires_at"],
            result["issued_at"],
        )

    def test_does_not_validate_state_relationships(self):
        data = self.make_data()
        data["validation_state"] = "verified"

        result = _validate_stored_token_json_fields(data)

        self.assertIs(
            result["validation_state"],
            ValidationState.VERIFIED,
        )
        self.assertIsNone(result["user_id"])
        self.assertEqual(result["scopes"], ())


class ModelEnumValidationTests(unittest.TestCase):
    """
    Pythonモデル側のEnum型検証を確認する。
    """

    def test_accepts_exact_enum_type(self):
        self.assertIs(
            _require_model_enum(
                ValidationState.PENDING,
                ValidationState,
            ),
            ValidationState.PENDING,
        )

    def test_accepts_all_enum_members(self):
        for enum_type in (
            ValidationState,
            RefreshState,
            DisconnectState,
            RejectionReason,
        ):
            for member in enum_type:
                with self.subTest(
                    enum_type=enum_type.__name__,
                    member=member.name,
                ):
                    self.assertIs(
                        _require_model_enum(
                            member,
                            enum_type,
                        ),
                        member,
                    )

    def test_rejects_string_value(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_model_enum(
                ValidationState.PENDING.value,
                ValidationState,
            )

    def test_rejects_other_enum_type(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_model_enum(
                RefreshState.IDLE,
                ValidationState,
            )

    def test_rejects_other_enum_with_same_value(self):
        class OtherState(str, Enum):
            PENDING = "pending"

        with self.assertRaises(AuthSchemaInvalidError):
            _require_model_enum(
                OtherState.PENDING,
                ValidationState,
            )

    def test_rejects_none_for_required_enum(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_model_enum(
                None,
                ValidationState,
            )

    def test_rejects_invalid_enum_types(self):
        for value in (
            True,
            False,
            1,
            1.0,
            [],
            (),
            {},
        ):
            with self.subTest(
                value_type=type(value).__name__,
            ):
                with self.assertRaises(
                    AuthSchemaInvalidError
                ):
                    _require_model_enum(
                        value,
                        ValidationState,
                    )

    def test_optional_enum_accepts_none(self):
        self.assertIsNone(
            _require_model_optional_enum(
                None,
                RejectionReason,
            )
        )

    def test_optional_enum_accepts_member(self):
        for member in RejectionReason:
            with self.subTest(member=member.name):
                self.assertIs(
                    _require_model_optional_enum(
                        member,
                        RejectionReason,
                    ),
                    member,
                )

    def test_optional_enum_rejects_string(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_model_optional_enum(
                RejectionReason.ACCESS_TOKEN_INVALID.value,
                RejectionReason,
            )

    def test_optional_enum_rejects_other_enum(self):
        with self.assertRaises(AuthSchemaInvalidError):
            _require_model_optional_enum(
                ValidationState.PENDING,
                RejectionReason,
            )

    def test_enum_error_does_not_expose_input(self):
        secret = "private_example_enum_value"

        with self.assertRaises(
            AuthSchemaInvalidError
        ) as context:
            _require_model_enum(
                secret,
                ValidationState,
            )

        error = context.exception

        self.assertNotIn(secret, str(error))
        self.assertNotIn(secret, repr(error))
        self.assertNotIn(secret, repr(error.args))
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)


class StoredTokenModelFieldTests(unittest.TestCase):
    """
    StoredTokenモデルの基本検証を確認する。
    """

    def make_token(self):
        return StoredToken(
            schema_version=1,
            auth_method="device_code",
            client_id="example_client_id",
            generation=1,
            expected_user_id=None,
            user_id=None,
            login=None,
            access_token="example_access_token",
            refresh_token="example_refresh_token",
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

    def assert_invalid_field(self, field, value):
        token = replace(
            self.make_token(),
            **{field: value},
        )

        with self.assertRaises(AuthSchemaInvalidError):
            _validate_stored_token_model_fields(token)

    def test_accepts_valid_model(self):
        token = self.make_token()

        result = _validate_stored_token_model_fields(
            token
        )

        self.assertIs(type(result), dict)
        self.assertEqual(
            frozenset(result),
            _STORED_TOKEN_FIELDS,
        )

    def test_preserves_all_field_values(self):
        token = self.make_token()

        result = _validate_stored_token_model_fields(
            token
        )

        for field in _STORED_TOKEN_FIELDS:
            with self.subTest(field=field):
                original = getattr(token, field)

                self.assertEqual(
                    result[field],
                    original,
                )
                self.assertIs(
                    type(result[field]),
                    type(original),
                )

    def test_preserves_field_order(self):
        result = _validate_stored_token_model_fields(
            self.make_token()
        )

        self.assertEqual(
            tuple(result),
            tuple(
                field.name
                for field in fields(StoredToken)
            ),
        )

    def test_returns_new_dictionary(self):
        token = self.make_token()

        first = _validate_stored_token_model_fields(
            token
        )
        second = _validate_stored_token_model_fields(
            token
        )

        self.assertEqual(first, second)
        self.assertIsNot(first, second)

    def test_does_not_modify_model(self):
        token = self.make_token()
        original = self.make_token()

        _validate_stored_token_model_fields(token)

        self.assertEqual(token, original)

    def test_accepts_non_null_optional_fields(self):
        token = replace(
            self.make_token(),
            expected_user_id="123456789",
            user_id="123456789",
            login="example_user",
            validated_at=1796000001,
            rejection_reason=(
                RejectionReason.ACCESS_TOKEN_INVALID
            ),
        )

        result = _validate_stored_token_model_fields(
            token
        )

        for field in (
            "expected_user_id",
            "user_id",
            "login",
            "validated_at",
            "rejection_reason",
        ):
            with self.subTest(field=field):
                self.assertEqual(
                    result[field],
                    getattr(token, field),
                )

    def test_preserves_scope_order_and_duplicates(self):
        scopes = (
            "user:write:chat",
            "example:extra:scope",
            "user:read:chat",
            "user:write:chat",
        )

        token = replace(
            self.make_token(),
            scopes=scopes,
        )

        result = _validate_stored_token_model_fields(
            token
        )

        self.assertIs(type(result["scopes"]), tuple)
        self.assertEqual(result["scopes"], scopes)

    def test_accepts_all_enum_members(self):
        enum_fields = (
            ("validation_state", ValidationState),
            ("refresh_state", RefreshState),
            ("disconnect_state", DisconnectState),
            ("rejection_reason", RejectionReason),
        )

        for field, enum_type in enum_fields:
            for member in enum_type:
                with self.subTest(
                    field=field,
                    member=member.name,
                ):
                    token = replace(
                        self.make_token(),
                        **{field: member},
                    )

                    result = (
                        _validate_stored_token_model_fields(
                            token
                        )
                    )

                    self.assertIs(
                        result[field],
                        member,
                    )

    def test_accepts_integer_boundaries(self):
        token = replace(
            self.make_token(),
            generation=MAX_SCHEMA_INTEGER,
            issued_at=0,
            expires_at=MAX_SCHEMA_INTEGER,
            validated_at=0,
            updated_at=MAX_SCHEMA_INTEGER,
        )

        result = _validate_stored_token_model_fields(
            token
        )

        for field in (
            "generation",
            "issued_at",
            "expires_at",
            "validated_at",
            "updated_at",
        ):
            with self.subTest(field=field):
                self.assertEqual(
                    result[field],
                    getattr(token, field),
                )

    def test_rejects_non_model_input(self):
        for value in (
            None,
            {},
            [],
            (),
            "",
            1,
            True,
            object(),
        ):
            with self.subTest(
                value_type=type(value).__name__,
            ):
                with self.assertRaises(
                    AuthSchemaInvalidError
                ):
                    _validate_stored_token_model_fields(
                        value
                    )

    def test_rejects_model_subclass(self):
        class CustomToken(StoredToken):
            pass

        token = CustomToken(
            **_validate_stored_token_model_fields(
                self.make_token()
            )
        )

        with self.assertRaises(AuthSchemaInvalidError):
            _validate_stored_token_model_fields(token)

    def test_rejects_uninitialized_model(self):
        token = object.__new__(StoredToken)

        with self.assertRaises(AuthSchemaInvalidError):
            _validate_stored_token_model_fields(token)

    def test_rejects_every_missing_attribute(self):
        for field in _STORED_TOKEN_FIELDS:
            with self.subTest(field=field):
                token = self.make_token()
                object.__delattr__(token, field)

                with self.assertRaises(
                    AuthSchemaInvalidError
                ):
                    _validate_stored_token_model_fields(
                        token
                    )

    def test_rejects_unsupported_schema_version(self):
        token = replace(
            self.make_token(),
            schema_version=2,
        )

        with self.assertRaises(
            AuthSchemaUnsupportedError
        ):
            _validate_stored_token_model_fields(token)

    def test_rejects_invalid_schema_version(self):
        for value in (
            None,
            True,
            False,
            0,
            -1,
            "1",
            1.0,
            MAX_SCHEMA_INTEGER + 1,
        ):
            with self.subTest(
                value_type=type(value).__name__,
            ):
                self.assert_invalid_field(
                    "schema_version",
                    value,
                )

    def test_rejects_invalid_auth_method(self):
        for value in (
            None,
            "",
            "DEVICE_CODE",
            "authorization_code",
            "device_code ",
            True,
            1,
        ):
            with self.subTest(
                value_type=type(value).__name__,
            ):
                self.assert_invalid_field(
                    "auth_method",
                    value,
                )

    def test_rejects_invalid_token_type(self):
        for value in (
            None,
            "",
            "Bearer",
            "BEARER",
            "bearer ",
            "basic",
            True,
            1,
        ):
            with self.subTest(
                value_type=type(value).__name__,
            ):
                self.assert_invalid_field(
                    "token_type",
                    value,
                )

    def test_rejects_invalid_required_strings(self):
        for field in (
            "client_id",
            "access_token",
            "refresh_token",
        ):
            for value in (
                None,
                "",
                " ",
                "a b",
                "a\nb",
                "a\x00b",
                True,
                123,
                [],
                {},
                "\ud800",
            ):
                with self.subTest(
                    field=field,
                    value_type=type(value).__name__,
                ):
                    self.assert_invalid_field(
                        field,
                        value,
                    )

    def test_rejects_invalid_optional_strings(self):
        for field in (
            "expected_user_id",
            "user_id",
            "login",
        ):
            for value in (
                "",
                " ",
                "a b",
                "a\nb",
                "a\x00b",
                True,
                123,
                [],
                {},
                "\ud800",
            ):
                with self.subTest(
                    field=field,
                    value_type=type(value).__name__,
                ):
                    self.assert_invalid_field(
                        field,
                        value,
                    )

    def test_rejects_string_subclass(self):
        class CustomString(str):
            pass

        for field in (
            "client_id",
            "access_token",
            "refresh_token",
            "expected_user_id",
            "user_id",
            "login",
        ):
            with self.subTest(field=field):
                self.assert_invalid_field(
                    field,
                    CustomString("example"),
                )

    def test_rejects_invalid_generation(self):
        for value in (
            None,
            True,
            False,
            0,
            -1,
            1.0,
            "1",
            MAX_SCHEMA_INTEGER + 1,
        ):
            with self.subTest(
                value_type=type(value).__name__,
            ):
                self.assert_invalid_field(
                    "generation",
                    value,
                )

    def test_rejects_invalid_required_timestamps(self):
        for field in (
            "issued_at",
            "expires_at",
            "updated_at",
        ):
            for value in (
                None,
                True,
                False,
                -1,
                1.0,
                "1",
                MAX_SCHEMA_INTEGER + 1,
            ):
                with self.subTest(
                    field=field,
                    value_type=type(value).__name__,
                ):
                    self.assert_invalid_field(
                        field,
                        value,
                    )

    def test_rejects_invalid_optional_timestamp(self):
        for value in (
            True,
            False,
            -1,
            1.0,
            "1",
            MAX_SCHEMA_INTEGER + 1,
        ):
            with self.subTest(
                value_type=type(value).__name__,
            ):
                self.assert_invalid_field(
                    "validated_at",
                    value,
                )

    def test_rejects_integer_subclass(self):
        class CustomInteger(int):
            pass

        for field in (
            "schema_version",
            "generation",
            "issued_at",
            "expires_at",
            "validated_at",
            "updated_at",
        ):
            with self.subTest(field=field):
                self.assert_invalid_field(
                    field,
                    CustomInteger(1),
                )

    def test_rejects_non_tuple_scopes(self):
        for value in (
            None,
            [],
            ["user:read:chat"],
            "user:read:chat",
            {},
            set(),
            True,
            1,
        ):
            with self.subTest(
                value_type=type(value).__name__,
            ):
                self.assert_invalid_field(
                    "scopes",
                    value,
                )

    def test_rejects_tuple_subclass(self):
        class CustomTuple(tuple):
            pass

        self.assert_invalid_field(
            "scopes",
            CustomTuple(("user:read:chat",)),
        )

    def test_rejects_invalid_scope_elements(self):
        for value in (
            (None,),
            (True,),
            (1,),
            ("",),
            (" ",),
            ("a b",),
            ("a\nb",),
            ("a\x00b",),
            ("\ud800",),
            ([],),
            ((),),
            ({},),
        ):
            with self.subTest(
                element_type=type(value[0]).__name__,
            ):
                self.assert_invalid_field(
                    "scopes",
                    value,
                )

    def test_rejects_string_subclass_in_scopes(self):
        class CustomString(str):
            pass

        self.assert_invalid_field(
            "scopes",
            (CustomString("user:read:chat"),),
        )

    def test_rejects_string_enum_values(self):
        enum_fields = (
            (
                "validation_state",
                ValidationState.PENDING,
            ),
            (
                "refresh_state",
                RefreshState.IDLE,
            ),
            (
                "disconnect_state",
                DisconnectState.NONE,
            ),
            (
                "rejection_reason",
                RejectionReason.ACCESS_TOKEN_INVALID,
            ),
        )

        for field, member in enum_fields:
            with self.subTest(field=field):
                self.assert_invalid_field(
                    field,
                    member.value,
                )

    def test_compound_invalid_model_does_not_expose_secrets(self):
        secrets = (
            "private_example_access_token",
            "private_example_refresh_token",
            "private_example_client_id",
            "private_example_expected_user_id",
            "private_example_user_id",
            "private_example_login",
            "private_example_scope",
            "private_example_invalid_state",
        )

        token = replace(
            self.make_token(),
            access_token=secrets[0],
            refresh_token=secrets[1],
            client_id=secrets[2],
            expected_user_id=secrets[3],
            user_id=secrets[4],
            login=secrets[5],
            scopes=(secrets[6], 123),
            validation_state=secrets[7],
            generation=0,
            expires_at=-1,
        )

        try:
            _validate_stored_token_model_fields(token)

        except AuthSchemaInvalidError as error:
            self.assertIs(
                type(error),
                AuthSchemaInvalidError,
            )

            self.assertEqual(
                str(error),
                "認証情報の整数フィールドが最小値未満です。",
            )

            self.assertIsNone(error.__cause__)
            self.assertIsNone(error.__context__)

            representations = (
                str(error),
                repr(error),
                repr(error.args),
                "".join(
                    traceback.format_exception(
                        type(error),
                        error,
                        error.__traceback__,
                        chain=True,
                    )
                ),
            )

            for index, secret in enumerate(secrets):
                with self.subTest(secret_index=index):
                    for representation in representations:
                        self.assertNotIn(
                            secret,
                            representation,
                        )

        else:
            self.fail(
                "複合異常モデルが拒否されませんでした。"
            )

    def test_rejects_wrong_enum_types(self):
        invalid_fields = (
            ("validation_state", RefreshState.IDLE),
            ("refresh_state", ValidationState.PENDING),
            ("disconnect_state", RefreshState.IDLE),
            ("rejection_reason", ValidationState.PENDING),
        )

        for field, value in invalid_fields:
            with self.subTest(field=field):
                self.assert_invalid_field(
                    field,
                    value,
                )

    def assert_rejects_unregistered_enum(
        self,
        field,
        enum_type,
    ):
        for member in enum_type:
            with self.subTest(
                field=field,
                member=member.name,
            ):
                value = str.__new__(
                    enum_type,
                    member.value,
                )

                self.assertIs(
                    type(value),
                    enum_type,
                )

                self.assertEqual(
                    str.__str__(value),
                    member.value,
                )

                self.assertIsNot(
                    value,
                    member,
                )

                token = replace(
                    self.make_token(),
                    **{field: value},
                )

                self.assertIs(
                    getattr(token, field),
                    value,
                )

                with self.assertRaises(
                    AuthSchemaInvalidError
                ) as context:
                    _validate_stored_token_model_fields(
                        token
                    )

                self.assertEqual(
                    str(context.exception),
                    "認証情報のモデルのEnumフィールドの値が不正です。",
                )

                self.assertIsNone(
                    context.exception.__cause__
                )

                self.assertIsNone(
                    context.exception.__context__
                )

    def test_rejects_unregistered_validation_state(self):
        self.assert_rejects_unregistered_enum(
            "validation_state",
            ValidationState,
        )

    def test_rejects_unregistered_refresh_state(self):
        self.assert_rejects_unregistered_enum(
            "refresh_state",
            RefreshState,
        )

    def test_rejects_unregistered_disconnect_state(self):
        self.assert_rejects_unregistered_enum(
            "disconnect_state",
            DisconnectState,
        )

    def test_rejects_unregistered_rejection_reason(self):
        self.assert_rejects_unregistered_enum(
            "rejection_reason",
            RejectionReason,
        )

    def test_rejects_none_for_required_enums(self):
        for field in (
            "validation_state",
            "refresh_state",
            "disconnect_state",
        ):
            with self.subTest(field=field):
                self.assert_invalid_field(
                    field,
                    None,
                )

    def test_rejects_invalid_enum_types(self):
        for field in (
            "validation_state",
            "refresh_state",
            "disconnect_state",
            "rejection_reason",
        ):
            for value in (
                True,
                False,
                1,
                1.0,
                [],
                (),
                {},
            ):
                with self.subTest(
                    field=field,
                    value_type=type(value).__name__,
                ):
                    self.assert_invalid_field(
                        field,
                        value,
                    )

    def test_matches_json_field_validation(self):
        data = {
            "schema_version": 1,
            "auth_method": "device_code",
            "client_id": "example_client_id",
            "generation": 1,
            "expected_user_id": None,
            "user_id": None,
            "login": None,
            "access_token": "example_access_token",
            "refresh_token": "example_refresh_token",
            "token_type": "bearer",
            "scopes": [],
            "issued_at": 1796000000,
            "expires_at": 1796014400,
            "validated_at": None,
            "updated_at": 1796000000,
            "validation_state": "pending",
            "refresh_state": "idle",
            "disconnect_state": "none",
            "rejection_reason": None,
        }

        json_result = _validate_stored_token_json_fields(
            data
        )
        model_result = (
            _validate_stored_token_model_fields(
                self.make_token()
            )
        )

        self.assertEqual(
            json_result,
            model_result,
        )

        for field in _STORED_TOKEN_FIELDS:
            with self.subTest(field=field):
                self.assertIs(
                    type(json_result[field]),
                    type(model_result[field]),
                )

    def test_matches_json_field_validation_across_states(self):
        verified = replace(
            self.make_token(),
            expected_user_id="123456789",
            user_id="123456789",
            login="example_user",
            scopes=(
                "user:write:chat",
                "user:read:chat",
                "example:additional:scope",
                "user:read:chat",
            ),
            validated_at=1796000001,
            updated_at=1796000001,
            validation_state=ValidationState.VERIFIED,
        )

        refreshing = replace(
            verified,
            refresh_state=RefreshState.IN_PROGRESS,
            updated_at=1796000100,
        )

        uncertain = replace(
            refreshing,
            refresh_state=RefreshState.UNCERTAIN,
            updated_at=1796000200,
        )

        refreshed = replace(
            self.make_token(),
            generation=2,
            expected_user_id="123456789",
            access_token="example_new_access_token",
            refresh_token="example_new_refresh_token",
            issued_at=1796000101,
            expires_at=1796014501,
            updated_at=1796000101,
        )

        rejected = replace(
            refreshed,
            validation_state=ValidationState.REJECTED,
            rejection_reason=(
                RejectionReason.ACCESS_TOKEN_INVALID
            ),
            updated_at=1796000300,
        )

        cases = (
            (
                "verified",
                verified,
            ),
            (
                "refresh_in_progress",
                refreshing,
            ),
            (
                "refresh_uncertain",
                uncertain,
            ),
            (
                "refreshed_pending",
                refreshed,
            ),
            (
                "rejected",
                rejected,
            ),
            (
                "local_pending",
                replace(
                    verified,
                    disconnect_state=(
                        DisconnectState.LOCAL_PENDING
                    ),
                    updated_at=1796000400,
                ),
            ),
            (
                "revoke_pending",
                replace(
                    verified,
                    disconnect_state=(
                        DisconnectState.REVOKE_PENDING
                    ),
                    updated_at=1796000400,
                ),
            ),
            (
                "revoke_uncertain",
                replace(
                    verified,
                    disconnect_state=(
                        DisconnectState.REVOKE_UNCERTAIN
                    ),
                    updated_at=1796000500,
                ),
            ),
        )

        enum_fields = (
            "validation_state",
            "refresh_state",
            "disconnect_state",
            "rejection_reason",
        )

        expected_field_order = tuple(
            field.name
            for field in fields(StoredToken)
        )

        for case_name, token in cases:
            with self.subTest(case=case_name):
                data = {
                    "schema_version": token.schema_version,
                    "auth_method": token.auth_method,
                    "client_id": token.client_id,
                    "generation": token.generation,
                    "expected_user_id": token.expected_user_id,
                    "user_id": token.user_id,
                    "login": token.login,
                    "access_token": token.access_token,
                    "refresh_token": token.refresh_token,
                    "token_type": token.token_type,
                    "scopes": list(token.scopes),
                    "issued_at": token.issued_at,
                    "expires_at": token.expires_at,
                    "validated_at": token.validated_at,
                    "updated_at": token.updated_at,
                    "validation_state": (
                        token.validation_state.value
                    ),
                    "refresh_state": (
                        token.refresh_state.value
                    ),
                    "disconnect_state": (
                        token.disconnect_state.value
                    ),
                    "rejection_reason": (
                        token.rejection_reason.value
                        if token.rejection_reason is not None
                        else None
                    ),
                }

                json_result = (
                    _validate_stored_token_json_fields(
                        data
                    )
                )

                model_result = (
                    _validate_stored_token_model_fields(
                        token
                    )
                )

                self.assertIs(type(json_result), dict)
                self.assertIs(type(model_result), dict)

                self.assertEqual(
                    frozenset(json_result),
                    _STORED_TOKEN_FIELDS,
                )

                self.assertEqual(
                    frozenset(model_result),
                    _STORED_TOKEN_FIELDS,
                )

                self.assertEqual(
                    tuple(json_result),
                    expected_field_order,
                )

                self.assertEqual(
                    tuple(model_result),
                    expected_field_order,
                )

                self.assertEqual(
                    json_result,
                    model_result,
                )

                for field in expected_field_order:
                    with self.subTest(field=field):
                        original = getattr(token, field)

                        self.assertEqual(
                            json_result[field],
                            original,
                        )

                        self.assertEqual(
                            model_result[field],
                            original,
                        )

                        self.assertIs(
                            type(json_result[field]),
                            type(original),
                        )

                        self.assertIs(
                            type(model_result[field]),
                            type(original),
                        )

                        if field in enum_fields:
                            self.assertIs(
                                json_result[field],
                                original,
                            )

                            self.assertIs(
                                model_result[field],
                                original,
                            )

    def test_does_not_validate_timestamp_relationships(self):
        token = self.make_token()

        token = replace(
            token,
            expires_at=token.issued_at,
        )

        result = _validate_stored_token_model_fields(
            token
        )

        self.assertEqual(
            result["expires_at"],
            result["issued_at"],
        )

    def test_does_not_validate_state_relationships(self):
        token = replace(
            self.make_token(),
            validation_state=ValidationState.VERIFIED,
        )

        result = _validate_stored_token_model_fields(
            token
        )

        self.assertIs(
            result["validation_state"],
            ValidationState.VERIFIED,
        )
        self.assertIsNone(result["user_id"])
        self.assertEqual(result["scopes"], ())

    def test_error_does_not_expose_tokens(self):
        token = replace(
            self.make_token(),
            generation=0,
        )

        with self.assertRaises(
            AuthSchemaInvalidError
        ) as context:
            _validate_stored_token_model_fields(token)

        error = context.exception

        for secret in (
            token.access_token,
            token.refresh_token,
        ):
            self.assertNotIn(secret, str(error))
            self.assertNotIn(secret, repr(error))
            self.assertNotIn(secret, repr(error.args))

        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)

    def test_invalid_token_error_does_not_expose_input(self):
        secret = "private_example_model_token"

        for field in (
            "access_token",
            "refresh_token",
        ):
            with self.subTest(field=field):
                token = replace(
                    self.make_token(),
                    **{field: secret + " "},
                )

                with self.assertRaises(
                    AuthSchemaInvalidError
                ) as context:
                    _validate_stored_token_model_fields(
                        token
                    )

                error = context.exception

                self.assertNotIn(secret, str(error))
                self.assertNotIn(secret, repr(error))
                self.assertNotIn(
                    secret,
                    repr(error.args),
                )
                self.assertIsNone(error.__cause__)
                self.assertIsNone(error.__context__)

    def test_traceback_does_not_expose_tokens(self):
        token = replace(
            self.make_token(),
            access_token="private_example_access_token",
            refresh_token="private_example_refresh_token",
            generation=0,
        )

        try:
            _validate_stored_token_model_fields(token)
        except AuthSchemaInvalidError as error:
            formatted = "".join(
                traceback.format_exception(
                    type(error),
                    error,
                    error.__traceback__,
                    chain=True,
                )
            )

            self.assertIn(
                "AuthSchemaInvalidError",
                formatted,
            )

            self.assertNotIn(
                token.access_token,
                formatted,
            )
            self.assertNotIn(
                token.refresh_token,
                formatted,
            )
        else:
            self.fail(
                "Expected schema exception was not raised"
            )


class ModelEnumMembershipTests(unittest.TestCase):

    def test_accepts_registered_enum_member(self):
        class ExampleEnum(Enum):
            MEMBER = "example"

        result = _require_model_enum(
            ExampleEnum.MEMBER,
            ExampleEnum,
        )

        self.assertIs(
            result,
            ExampleEnum.MEMBER,
        )

    def test_accepts_registered_enum_alias(self):
        class ExampleEnum(Enum):
            MEMBER = "example"
            ALIAS = "example"

        result = _require_model_enum(
            ExampleEnum.ALIAS,
            ExampleEnum,
        )

        self.assertIs(
            result,
            ExampleEnum.MEMBER,
        )

    def test_rejects_unregistered_enum_instance(self):
        class ExampleEnum(Enum):
            MEMBER = "example"

        value = object.__new__(ExampleEnum)

        self.assertIs(
            type(value),
            ExampleEnum,
        )

        with self.assertRaises(
            AuthSchemaInvalidError
        ):
            _require_model_enum(
                value,
                ExampleEnum,
            )

    def test_rejects_unregistered_string_enum_instance(self):
        class ExampleEnum(str, Enum):
            MEMBER = "example"

        value = str.__new__(
            ExampleEnum,
            "example",
        )

        self.assertIs(
            type(value),
            ExampleEnum,
        )

        self.assertIsNot(
            value,
            ExampleEnum.MEMBER,
        )

        with self.assertRaises(
            AuthSchemaInvalidError
        ):
            _require_model_enum(
                value,
                ExampleEnum,
            )

    def test_rejects_unregistered_optional_enum_instance(self):
        class ExampleEnum(Enum):
            MEMBER = "example"

        value = object.__new__(ExampleEnum)

        with self.assertRaises(
            AuthSchemaInvalidError
        ):
            _require_model_optional_enum(
                value,
                ExampleEnum,
            )

    def test_optional_enum_still_accepts_none(self):
        class ExampleEnum(Enum):
            MEMBER = "example"

        result = _require_model_optional_enum(
            None,
            ExampleEnum,
        )

        self.assertIsNone(result)

    def test_optional_enum_accepts_registered_member(self):
        class ExampleEnum(Enum):
            MEMBER = "example"

        result = _require_model_optional_enum(
            ExampleEnum.MEMBER,
            ExampleEnum,
        )

        self.assertIs(
            result,
            ExampleEnum.MEMBER,
        )

    def test_membership_error_does_not_expose_input(self):
        class ExampleEnum(str, Enum):
            MEMBER = "example"

        secret = "private_example_enum_value"

        value = str.__new__(
            ExampleEnum,
            secret,
        )

        with self.assertRaises(
            AuthSchemaInvalidError
        ) as context:
            _require_model_enum(
                value,
                ExampleEnum,
            )

        error = context.exception

        self.assertEqual(
            str(error),
            "認証情報のモデルのEnumフィールドの値が不正です。",
        )

        self.assertNotIn(secret, str(error))
        self.assertNotIn(secret, repr(error))
        self.assertNotIn(secret, repr(error.args))
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)

        formatted = "".join(
            traceback.format_exception(
                type(error),
                error,
                error.__traceback__,
                chain=True,
            )
        )

        self.assertNotIn(secret, formatted)


class StoredTokenTimestampConsistencyTests(unittest.TestCase):
    """
    StoredTokenのタイムスタンプ間の整合性を確認する。

    基本フィールド検証済みの辞書を使用し、
    expires_atとissued_atの関係のみを検証する。
    """

    def make_data(self, **overrides):
        data = {
            "schema_version": 1,
            "auth_method": "device_code",
            "client_id": "example_client_id",
            "generation": 1,
            "expected_user_id": None,
            "user_id": None,
            "login": None,
            "access_token": "example_access_token",
            "refresh_token": "example_refresh_token",
            "token_type": "bearer",
            "scopes": [],
            "issued_at": 1796000000,
            "expires_at": 1796014400,
            "validated_at": None,
            "updated_at": 1796000000,
            "validation_state": "pending",
            "refresh_state": "idle",
            "disconnect_state": "none",
            "rejection_reason": None,
        }

        data.update(overrides)

        return _validate_stored_token_json_fields(data)

    def test_accepts_valid_timestamps(self):
        data = self.make_data()

        self.assertIsNone(
            _validate_stored_token_timestamps(data)
        )

    def test_accepts_one_second_lifetime(self):
        data = self.make_data(
            issued_at=1796000000,
            expires_at=1796000001,
        )

        self.assertIsNone(
            _validate_stored_token_timestamps(data)
        )

    def test_rejects_equal_issued_and_expires_at(self):
        data = self.make_data(
            issued_at=1796000000,
            expires_at=1796000000,
        )

        with self.assertRaises(
            AuthSchemaInvalidError
        ) as context:
            _validate_stored_token_timestamps(data)

        self.assertEqual(
            str(context.exception),
            "保存されたトークンの有効期限が発行時刻より後ではありません。",
        )

    def test_rejects_expires_at_before_issued_at(self):
        data = self.make_data(
            issued_at=1796000000,
            expires_at=1795999999,
        )

        with self.assertRaises(
            AuthSchemaInvalidError
        ) as context:
            _validate_stored_token_timestamps(data)

        self.assertEqual(
            str(context.exception),
            "保存されたトークンの有効期限が発行時刻より後ではありません。",
        )

    def test_accepts_minimum_timestamp_boundary(self):
        data = self.make_data(
            issued_at=0,
            expires_at=1,
            updated_at=0,
        )

        self.assertIsNone(
            _validate_stored_token_timestamps(data)
        )

    def test_accepts_maximum_timestamp_boundary(self):
        data = self.make_data(
            issued_at=MAX_SCHEMA_INTEGER - 1,
            expires_at=MAX_SCHEMA_INTEGER,
            updated_at=MAX_SCHEMA_INTEGER,
        )

        self.assertIsNone(
            _validate_stored_token_timestamps(data)
        )

    def test_rejects_equal_maximum_timestamps(self):
        data = self.make_data(
            issued_at=MAX_SCHEMA_INTEGER,
            expires_at=MAX_SCHEMA_INTEGER,
            updated_at=MAX_SCHEMA_INTEGER,
        )

        with self.assertRaises(
            AuthSchemaInvalidError
        ) as context:
            _validate_stored_token_timestamps(data)

        self.assertEqual(
            str(context.exception),
            "保存されたトークンの有効期限が発行時刻より後ではありません。",
        )

    def test_accepts_expired_historical_timestamps(self):
        data = self.make_data(
            issued_at=100,
            expires_at=200,
            updated_at=100,
        )

        self.assertIsNone(
            _validate_stored_token_timestamps(data)
        )

    def test_does_not_restrict_validated_at_relationships(self):
        for validated_at in (
            None,
            0,
            99,
            100,
            150,
            200,
            201,
            MAX_SCHEMA_INTEGER,
        ):
            with self.subTest(validated_at=validated_at):
                data = self.make_data(
                    issued_at=100,
                    expires_at=200,
                    validated_at=validated_at,
                    updated_at=150,
                )

                self.assertIsNone(
                    _validate_stored_token_timestamps(data)
                )

    def test_does_not_restrict_updated_at_relationships(self):
        for updated_at in (
            0,
            99,
            100,
            149,
            150,
            200,
            201,
            MAX_SCHEMA_INTEGER,
        ):
            with self.subTest(updated_at=updated_at):
                data = self.make_data(
                    issued_at=100,
                    expires_at=200,
                    validated_at=150,
                    updated_at=updated_at,
                )

                self.assertIsNone(
                    _validate_stored_token_timestamps(data)
                )

    def test_does_not_modify_input(self):
        valid_data = self.make_data()

        invalid_data = self.make_data(
            issued_at=100,
            expires_at=100,
        )

        for name, data, should_reject in (
            ("valid", valid_data, False),
            ("invalid", invalid_data, True),
        ):
            with self.subTest(case=name):
                original = data.copy()
                original_keys = tuple(data)
                original_values = tuple(data.values())

                if should_reject:
                    with self.assertRaises(
                        AuthSchemaInvalidError
                    ):
                        _validate_stored_token_timestamps(data)
                else:
                    self.assertIsNone(
                        _validate_stored_token_timestamps(data)
                    )

                self.assertEqual(data, original)
                self.assertEqual(
                    tuple(data),
                    original_keys,
                )

                for actual, expected in zip(
                    data.values(),
                    original_values,
                    strict=True,
                ):
                    self.assertIs(actual, expected)

    def test_error_does_not_expose_sensitive_values(self):
        secrets = (
            "secret_timestamp_test_access_token",
            "secret_timestamp_test_refresh_token",
            "secret_timestamp_test_client_id",
            "secret_timestamp_test_expected_user_id",
            "secret_timestamp_test_user_id",
            "secret_timestamp_test_login",
            "secret_timestamp_test_scope",
        )

        issued_at = 1234567890123456789
        expires_at = 1234567890123456788

        data = self.make_data(
            access_token=secrets[0],
            refresh_token=secrets[1],
            client_id=secrets[2],
            expected_user_id=secrets[3],
            user_id=secrets[4],
            login=secrets[5],
            scopes=[secrets[6]],
            issued_at=issued_at,
            expires_at=expires_at,
        )

        try:
            _validate_stored_token_timestamps(data)
        except AuthSchemaInvalidError as error:
            self.assertIs(
                type(error),
                AuthSchemaInvalidError,
            )

            self.assertEqual(
                str(error),
                "保存されたトークンの有効期限が発行時刻より後ではありません。",
            )

            self.assertIsNone(error.__cause__)
            self.assertIsNone(error.__context__)

            formatted_traceback = "".join(
                traceback.format_exception(
                    type(error),
                    error,
                    error.__traceback__,
                    chain=True,
                )
            )

            outputs = (
                str(error),
                repr(error),
                repr(error.args),
                formatted_traceback,
            )

            sensitive_values = (
                *secrets,
                str(issued_at),
                str(expires_at),
            )

            for value in sensitive_values:
                for output in outputs:
                    self.assertNotIn(value, output)
        else:
            self.fail(
                "AuthSchemaInvalidError was not raised"
            )


class StoredTokenPendingConsistencyTests(unittest.TestCase):
    """
    PENDING状態のStoredTokenの整合性を確認する。

    基本フィールド検証済みの辞書を使用し、
    PENDING状態に固有の制約のみを検証する。
    """

    def make_data(self, **overrides):
        data = {
            "schema_version": 1,
            "auth_method": "device_code",
            "client_id": "example_client_id",
            "generation": 1,
            "expected_user_id": None,
            "user_id": None,
            "login": None,
            "access_token": "example_access_token",
            "refresh_token": "example_refresh_token",
            "token_type": "bearer",
            "scopes": [],
            "issued_at": 1796000000,
            "expires_at": 1796014400,
            "validated_at": None,
            "updated_at": 1796000000,
            "validation_state": "pending",
            "refresh_state": "idle",
            "disconnect_state": "none",
            "rejection_reason": None,
        }

        data.update(overrides)

        return _validate_stored_token_json_fields(data)

    def assert_pending_invalid(
        self,
        expected_message,
        **overrides,
    ):
        data = self.make_data(**overrides)

        with self.assertRaises(
            AuthSchemaInvalidError
        ) as context:
            _validate_stored_token_pending(data)

        self.assertIs(
            type(context.exception),
            AuthSchemaInvalidError,
        )

        self.assertEqual(
            str(context.exception),
            expected_message,
        )

        self.assertIsNone(context.exception.__cause__)
        self.assertIsNone(context.exception.__context__)

    def test_accepts_initial_pending_token(self):
        data = self.make_data()

        self.assertIsNone(data["expected_user_id"])
        self.assertEqual(data["generation"], 1)

        self.assertIsNone(
            _validate_stored_token_pending(data)
        )

    def test_accepts_refreshed_pending_token(self):
        data = self.make_data(
            generation=2,
            expected_user_id="123456789",
            access_token="example_new_access_token",
            refresh_token="example_new_refresh_token",
            issued_at=1796000101,
            expires_at=1796014501,
            updated_at=1796000101,
        )

        self.assertEqual(
            data["expected_user_id"],
            "123456789",
        )

        self.assertIsNone(
            _validate_stored_token_pending(data)
        )

    def test_accepts_expected_user_id(self):
        for expected_user_id in (
            None,
            "123456789",
            "example_user_id",
        ):
            with self.subTest(
                expected_user_id=expected_user_id
            ):
                data = self.make_data(
                    expected_user_id=expected_user_id,
                )

                self.assertIsNone(
                    _validate_stored_token_pending(data)
                )

                self.assertEqual(
                    data["expected_user_id"],
                    expected_user_id,
                )

    def test_rejects_user_id(self):
        self.assert_pending_invalid(
            "未検証のトークンにユーザーIDが設定されています。",
            user_id="123456789",
        )

    def test_rejects_login(self):
        self.assert_pending_invalid(
            "未検証のトークンにログイン名が設定されています。",
            login="example_user",
        )

    def test_rejects_single_scope(self):
        self.assert_pending_invalid(
            "未検証のトークンにスコープが設定されています。",
            scopes=["user:read:chat"],
        )

    def test_rejects_all_required_scopes(self):
        self.assert_pending_invalid(
            "未検証のトークンにスコープが設定されています。",
            scopes=[
                "user:read:chat",
                "user:write:chat",
            ],
        )

    def test_rejects_unknown_scope(self):
        self.assert_pending_invalid(
            "未検証のトークンにスコープが設定されています。",
            scopes=["example:unknown:scope"],
        )

    def test_rejects_validated_at(self):
        self.assert_pending_invalid(
            "未検証のトークンに検証時刻が設定されています。",
            validated_at=1796000001,
        )

    def test_rejects_zero_validated_at(self):
        self.assert_pending_invalid(
            "未検証のトークンに検証時刻が設定されています。",
            validated_at=0,
        )

    def test_rejects_maximum_validated_at(self):
        self.assert_pending_invalid(
            "未検証のトークンに検証時刻が設定されています。",
            validated_at=MAX_SCHEMA_INTEGER,
        )

    def test_rejects_all_rejection_reasons(self):
        for reason in RejectionReason:
            with self.subTest(reason=reason):
                self.assert_pending_invalid(
                    "未検証のトークンに拒否理由が設定されています。",
                    rejection_reason=reason.value,
                )

    def test_rejects_multiple_inconsistent_fields(self):
        cases = (
            (
                {
                    "user_id": "123456789",
                    "login": "example_user",
                    "scopes": ["user:read:chat"],
                    "validated_at": 1796000001,
                    "rejection_reason": (
                        RejectionReason.ACCESS_TOKEN_INVALID.value
                    ),
                },
                "未検証のトークンにユーザーIDが設定されています。",
            ),
            (
                {
                    "login": "example_user",
                    "scopes": ["user:read:chat"],
                    "validated_at": 1796000001,
                },
                "未検証のトークンにログイン名が設定されています。",
            ),
            (
                {
                    "scopes": ["user:read:chat"],
                    "validated_at": 1796000001,
                },
                "未検証のトークンにスコープが設定されています。",
            ),
            (
                {
                    "validated_at": 1796000001,
                    "rejection_reason": (
                        RejectionReason.ACCESS_TOKEN_INVALID.value
                    ),
                },
                "未検証のトークンに検証時刻が設定されています。",
            ),
        )

        for index, (overrides, message) in enumerate(cases):
            with self.subTest(case=index):
                self.assert_pending_invalid(
                    message,
                    **overrides,
                )

    def test_does_not_restrict_generation(self):
        for generation in (
            1,
            2,
            100,
            MAX_SCHEMA_INTEGER,
        ):
            for expected_user_id in (
                None,
                "123456789",
            ):
                with self.subTest(
                    generation=generation,
                    expected_user_id=expected_user_id,
                ):
                    data = self.make_data(
                        generation=generation,
                        expected_user_id=expected_user_id,
                    )

                    self.assertIsNone(
                        _validate_stored_token_pending(data)
                    )

    def test_does_not_restrict_refresh_state(self):
        for refresh_state in RefreshState:
            with self.subTest(refresh_state=refresh_state):
                data = self.make_data(
                    refresh_state=refresh_state.value,
                )

                self.assertIsNone(
                    _validate_stored_token_pending(data)
                )

    def test_does_not_restrict_disconnect_state(self):
        for disconnect_state in DisconnectState:
            with self.subTest(
                disconnect_state=disconnect_state
            ):
                data = self.make_data(
                    disconnect_state=disconnect_state.value,
                )

                self.assertIsNone(
                    _validate_stored_token_pending(data)
                )

    def test_does_not_modify_input(self):
        valid_data = self.make_data(
            expected_user_id="123456789",
        )

        invalid_data = self.make_data(
            user_id="123456789",
        )

        for name, data, should_reject in (
            ("valid", valid_data, False),
            ("invalid", invalid_data, True),
        ):
            with self.subTest(case=name):
                original = data.copy()
                original_keys = tuple(data)
                original_values = tuple(data.values())

                if should_reject:
                    with self.assertRaises(
                        AuthSchemaInvalidError
                    ):
                        _validate_stored_token_pending(data)
                else:
                    self.assertIsNone(
                        _validate_stored_token_pending(data)
                    )

                self.assertEqual(data, original)

                self.assertEqual(
                    tuple(data),
                    original_keys,
                )

                for actual, expected in zip(
                    data.values(),
                    original_values,
                    strict=True,
                ):
                    self.assertIs(actual, expected)

    def test_errors_do_not_expose_sensitive_values(self):
        secrets = (
            "secret_pending_test_access_token",
            "secret_pending_test_refresh_token",
            "secret_pending_test_client_id",
            "secret_pending_test_expected_user_id",
            "secret_pending_test_user_id",
            "secret_pending_test_login",
            "secret_pending_test_scope",
        )

        validated_at = 1234567890123456789

        cases = (
            (
                {"user_id": secrets[4]},
                "未検証のトークンにユーザーIDが設定されています。",
            ),
            (
                {"login": secrets[5]},
                "未検証のトークンにログイン名が設定されています。",
            ),
            (
                {"scopes": [secrets[6]]},
                "未検証のトークンにスコープが設定されています。",
            ),
            (
                {"validated_at": validated_at},
                "未検証のトークンに検証時刻が設定されています。",
            ),
            (
                {
                    "rejection_reason": (
                        RejectionReason.ACCESS_TOKEN_INVALID.value
                    ),
                },
                "未検証のトークンに拒否理由が設定されています。",
            ),
        )

        for index, (overrides, message) in enumerate(cases):
            with self.subTest(case=index):
                data = self.make_data(
                    access_token=secrets[0],
                    refresh_token=secrets[1],
                    client_id=secrets[2],
                    expected_user_id=secrets[3],
                    **overrides,
                )

                try:
                    _validate_stored_token_pending(data)
                except AuthSchemaInvalidError as error:
                    self.assertIs(
                        type(error),
                        AuthSchemaInvalidError,
                    )

                    self.assertEqual(str(error), message)
                    self.assertIsNone(error.__cause__)
                    self.assertIsNone(error.__context__)

                    formatted_traceback = "".join(
                        traceback.format_exception(
                            type(error),
                            error,
                            error.__traceback__,
                            chain=True,
                        )
                    )

                    outputs = (
                        str(error),
                        repr(error),
                        repr(error.args),
                        formatted_traceback,
                    )

                    sensitive_values = (
                        *secrets,
                        str(validated_at),
                        RejectionReason.ACCESS_TOKEN_INVALID.value,
                    )

                    for value in sensitive_values:
                        for output in outputs:
                            self.assertNotIn(value, output)
                else:
                    self.fail(
                        "AuthSchemaInvalidError was not raised"
                    )


class StoredTokenVerifiedConsistencyTests(unittest.TestCase):
    """
    VERIFIED状態のStoredTokenの整合性を確認する。

    基本フィールド検証済みの辞書を使用し、
    VERIFIED状態に固有の制約のみを検証する。
    """

    def make_data(self, **overrides):
        data = {
            "schema_version": 1,
            "auth_method": "device_code",
            "client_id": "example_client_id",
            "generation": 1,
            "expected_user_id": "123456789",
            "user_id": "123456789",
            "login": "example_user",
            "access_token": "example_access_token",
            "refresh_token": "example_refresh_token",
            "token_type": "bearer",
            "scopes": [
                "user:read:chat",
                "user:write:chat",
            ],
            "issued_at": 1796000000,
            "expires_at": 1796014400,
            "validated_at": 1796000001,
            "updated_at": 1796000001,
            "validation_state": "verified",
            "refresh_state": "idle",
            "disconnect_state": "none",
            "rejection_reason": None,
        }

        data.update(overrides)

        return _validate_stored_token_json_fields(data)

    def assert_verified_invalid(
        self,
        expected_message,
        **overrides,
    ):
        data = self.make_data(**overrides)

        with self.assertRaises(
            AuthSchemaInvalidError
        ) as context:
            _validate_stored_token_verified(data)

        self.assertIs(
            type(context.exception),
            AuthSchemaInvalidError,
        )

        self.assertEqual(
            str(context.exception),
            expected_message,
        )

        self.assertIsNone(context.exception.__cause__)
        self.assertIsNone(context.exception.__context__)

    def test_accepts_verified_token(self):
        data = self.make_data()

        self.assertIs(
            data["validation_state"],
            ValidationState.VERIFIED,
        )

        self.assertIsNone(
            _validate_stored_token_verified(data)
        )

    def test_accepts_refreshed_verified_token(self):
        data = self.make_data(
            generation=2,
            access_token="example_new_access_token",
            refresh_token="example_new_refresh_token",
            issued_at=1796000101,
            expires_at=1796014501,
            validated_at=1796000102,
            updated_at=1796000102,
        )

        self.assertIsNone(
            _validate_stored_token_verified(data)
        )

    def test_rejects_missing_expected_user_id(self):
        self.assert_verified_invalid(
            "VERIFIED状態のトークンに期待ユーザーIDがありません。",
            expected_user_id=None,
        )

    def test_rejects_missing_user_id(self):
        self.assert_verified_invalid(
            "VERIFIED状態のトークンにユーザーIDがありません。",
            user_id=None,
        )

    def test_rejects_missing_login(self):
        self.assert_verified_invalid(
            "VERIFIED状態のトークンにログイン名がありません。",
            login=None,
        )

    def test_rejects_mismatched_user_id(self):
        self.assert_verified_invalid(
            "VERIFIED状態のトークンのユーザーIDが一致しません。",
            expected_user_id="123456789",
            user_id="987654321",
        )

    def test_rejects_case_mismatched_user_id(self):
        self.assert_verified_invalid(
            "VERIFIED状態のトークンのユーザーIDが一致しません。",
            expected_user_id="ExampleUserID",
            user_id="exampleuserid",
        )

    def test_rejects_numeric_equivalent_user_id(self):
        self.assert_verified_invalid(
            "VERIFIED状態のトークンのユーザーIDが一致しません。",
            expected_user_id="001234",
            user_id="1234",
        )

    def test_accepts_matching_non_numeric_user_id(self):
        data = self.make_data(
            expected_user_id="example_user_id",
            user_id="example_user_id",
        )

        self.assertIsNone(
            _validate_stored_token_verified(data)
        )

    def test_rejects_empty_scopes(self):
        self.assert_verified_invalid(
            "VERIFIED状態のトークンに必須スコープがありません。",
            scopes=[],
        )

    def test_rejects_missing_read_scope(self):
        self.assert_verified_invalid(
            "VERIFIED状態のトークンに必須スコープがありません。",
            scopes=["user:write:chat"],
        )

    def test_rejects_missing_write_scope(self):
        self.assert_verified_invalid(
            "VERIFIED状態のトークンに必須スコープがありません。",
            scopes=["user:read:chat"],
        )

    def test_rejects_unknown_scopes_only(self):
        self.assert_verified_invalid(
            "VERIFIED状態のトークンに必須スコープがありません。",
            scopes=[
                "example:unknown:scope",
                "example:another:scope",
            ],
        )

    def test_rejects_case_mismatched_scopes(self):
        cases = (
            [
                "USER:READ:CHAT",
                "user:write:chat",
            ],
            [
                "user:read:chat",
                "USER:WRITE:CHAT",
            ],
        )

        for index, scopes in enumerate(cases):
            with self.subTest(case=index):
                self.assert_verified_invalid(
                    "VERIFIED状態のトークンに必須スコープがありません。",
                    scopes=scopes,
                )

    def test_rejects_duplicate_scope_without_other_required_scope(self):
        cases = (
            [
                "user:read:chat",
                "user:read:chat",
            ],
            [
                "user:write:chat",
                "user:write:chat",
            ],
        )

        for index, scopes in enumerate(cases):
            with self.subTest(case=index):
                self.assert_verified_invalid(
                    "VERIFIED状態のトークンに必須スコープがありません。",
                    scopes=scopes,
                )

    def test_accepts_reversed_scope_order(self):
        data = self.make_data(
            scopes=[
                "user:write:chat",
                "user:read:chat",
            ],
        )

        self.assertIsNone(
            _validate_stored_token_verified(data)
        )

        self.assertEqual(
            data["scopes"],
            (
                "user:write:chat",
                "user:read:chat",
            ),
        )

    def test_accepts_additional_scopes(self):
        scopes = [
            "example:additional:scope",
            "user:read:chat",
            "user:write:chat",
            "example:another:scope",
        ]

        data = self.make_data(scopes=scopes)

        self.assertIsNone(
            _validate_stored_token_verified(data)
        )

        self.assertEqual(
            data["scopes"],
            tuple(scopes),
        )

    def test_accepts_duplicate_required_scopes(self):
        scopes = [
            "user:read:chat",
            "user:write:chat",
            "user:read:chat",
            "user:write:chat",
        ]

        data = self.make_data(scopes=scopes)

        self.assertIsNone(
            _validate_stored_token_verified(data)
        )

        self.assertEqual(
            data["scopes"],
            tuple(scopes),
        )

    def test_rejects_additional_scopes_without_all_required_scopes(self):
        cases = (
            [
                "user:read:chat",
                "example:additional:scope",
            ],
            [
                "user:write:chat",
                "example:additional:scope",
            ],
        )

        for index, scopes in enumerate(cases):
            with self.subTest(case=index):
                self.assert_verified_invalid(
                    "VERIFIED状態のトークンに必須スコープがありません。",
                    scopes=scopes,
                )

    def test_rejects_missing_validated_at(self):
        self.assert_verified_invalid(
            "VERIFIED状態のトークンに検証時刻がありません。",
            validated_at=None,
        )

    def test_accepts_zero_validated_at(self):
        data = self.make_data(validated_at=0)

        self.assertIsNone(
            _validate_stored_token_verified(data)
        )

        self.assertEqual(
            data["validated_at"],
            0,
        )

    def test_accepts_maximum_validated_at(self):
        data = self.make_data(
            validated_at=MAX_SCHEMA_INTEGER,
        )

        self.assertIsNone(
            _validate_stored_token_verified(data)
        )

        self.assertEqual(
            data["validated_at"],
            MAX_SCHEMA_INTEGER,
        )

    def test_rejects_all_rejection_reasons(self):
        for reason in RejectionReason:
            with self.subTest(reason=reason):
                self.assert_verified_invalid(
                    "VERIFIED状態のトークンに拒否理由が設定されています。",
                    rejection_reason=reason.value,
                )

    def test_rejects_multiple_inconsistent_fields(self):
        cases = (
            (
                {
                    "expected_user_id": None,
                    "user_id": None,
                    "login": None,
                    "scopes": [],
                    "validated_at": None,
                    "rejection_reason": (
                        RejectionReason.ACCESS_TOKEN_INVALID.value
                    ),
                },
                "VERIFIED状態のトークンに期待ユーザーIDがありません。",
            ),
            (
                {
                    "user_id": None,
                    "login": None,
                    "scopes": [],
                    "validated_at": None,
                },
                "VERIFIED状態のトークンにユーザーIDがありません。",
            ),
            (
                {
                    "login": None,
                    "user_id": "987654321",
                    "scopes": [],
                    "validated_at": None,
                },
                "VERIFIED状態のトークンにログイン名がありません。",
            ),
            (
                {
                    "user_id": "987654321",
                    "scopes": [],
                    "validated_at": None,
                },
                "VERIFIED状態のトークンのユーザーIDが一致しません。",
            ),
            (
                {
                    "scopes": [],
                    "validated_at": None,
                    "rejection_reason": (
                        RejectionReason.ACCESS_TOKEN_INVALID.value
                    ),
                },
                "VERIFIED状態のトークンに必須スコープがありません。",
            ),
            (
                {
                    "validated_at": None,
                    "rejection_reason": (
                        RejectionReason.ACCESS_TOKEN_INVALID.value
                    ),
                },
                "VERIFIED状態のトークンに検証時刻がありません。",
            ),
        )

        for index, (overrides, message) in enumerate(cases):
            with self.subTest(case=index):
                self.assert_verified_invalid(
                    message,
                    **overrides,
                )

    def test_does_not_restrict_generation(self):
        for generation in (
            1,
            2,
            100,
            MAX_SCHEMA_INTEGER,
        ):
            with self.subTest(generation=generation):
                data = self.make_data(
                    generation=generation,
                )

                self.assertIsNone(
                    _validate_stored_token_verified(data)
                )

    def test_does_not_restrict_refresh_state(self):
        for refresh_state in RefreshState:
            with self.subTest(refresh_state=refresh_state):
                data = self.make_data(
                    refresh_state=refresh_state.value,
                )

                self.assertIsNone(
                    _validate_stored_token_verified(data)
                )

    def test_does_not_restrict_disconnect_state(self):
        for disconnect_state in DisconnectState:
            with self.subTest(
                disconnect_state=disconnect_state
            ):
                data = self.make_data(
                    disconnect_state=disconnect_state.value,
                )

                self.assertIsNone(
                    _validate_stored_token_verified(data)
                )

    def test_does_not_restrict_timestamp_relationships(self):
        cases = (
            {
                "issued_at": 0,
                "expires_at": 1,
                "validated_at": 0,
                "updated_at": 0,
            },
            {
                "validated_at": 0,
            },
            {
                "validated_at": MAX_SCHEMA_INTEGER,
                "updated_at": 0,
            },
            {
                "issued_at": 1796000000,
                "expires_at": 1796000000,
            },
            {
                "issued_at": 1796000001,
                "expires_at": 1796000000,
            },
        )

        for index, overrides in enumerate(cases):
            with self.subTest(case=index):
                data = self.make_data(**overrides)

                self.assertIsNone(
                    _validate_stored_token_verified(data)
                )

    def test_does_not_modify_input(self):
        valid_data = self.make_data(
            scopes=[
                "user:write:chat",
                "example:additional:scope",
                "user:read:chat",
                "user:write:chat",
            ],
        )

        invalid_data = self.make_data(
            user_id="987654321",
        )

        for name, data, should_reject in (
            ("valid", valid_data, False),
            ("invalid", invalid_data, True),
        ):
            with self.subTest(case=name):
                original = data.copy()
                original_keys = tuple(data)
                original_values = tuple(data.values())

                if should_reject:
                    with self.assertRaises(
                        AuthSchemaInvalidError
                    ):
                        _validate_stored_token_verified(data)
                else:
                    self.assertIsNone(
                        _validate_stored_token_verified(data)
                    )

                self.assertEqual(data, original)

                self.assertEqual(
                    tuple(data),
                    original_keys,
                )

                for actual, expected in zip(
                    data.values(),
                    original_values,
                    strict=True,
                ):
                    self.assertIs(actual, expected)

    def test_errors_do_not_expose_sensitive_values(self):
        secrets = (
            "secret_verified_test_access_token",
            "secret_verified_test_refresh_token",
            "secret_verified_test_client_id",
            "secret_verified_test_expected_user_id",
            "secret_verified_test_other_user_id",
            "secret_verified_test_login",
            "secret_verified_test_scope",
        )

        validated_at = 1234567890123456789

        cases = (
            (
                {"expected_user_id": None},
                "VERIFIED状態のトークンに期待ユーザーIDがありません。",
            ),
            (
                {"user_id": None},
                "VERIFIED状態のトークンにユーザーIDがありません。",
            ),
            (
                {"login": None},
                "VERIFIED状態のトークンにログイン名がありません。",
            ),
            (
                {"user_id": secrets[4]},
                "VERIFIED状態のトークンのユーザーIDが一致しません。",
            ),
            (
                {"scopes": [secrets[6]]},
                "VERIFIED状態のトークンに必須スコープがありません。",
            ),
            (
                {"validated_at": None},
                "VERIFIED状態のトークンに検証時刻がありません。",
            ),
            (
                {
                    "rejection_reason": (
                        RejectionReason.ACCESS_TOKEN_INVALID.value
                    ),
                },
                "VERIFIED状態のトークンに拒否理由が設定されています。",
            ),
        )

        for index, (overrides, message) in enumerate(cases):
            with self.subTest(case=index):
                values = {
                    "access_token": secrets[0],
                    "refresh_token": secrets[1],
                    "client_id": secrets[2],
                    "expected_user_id": secrets[3],
                    "user_id": secrets[3],
                    "login": secrets[5],
                    "scopes": [
                        "user:read:chat",
                        "user:write:chat",
                        secrets[6],
                    ],
                    "validated_at": validated_at,
                }

                values.update(overrides)

                data = self.make_data(**values)

                try:
                    _validate_stored_token_verified(data)
                except AuthSchemaInvalidError as error:
                    self.assertIs(
                        type(error),
                        AuthSchemaInvalidError,
                    )

                    self.assertEqual(str(error), message)
                    self.assertIsNone(error.__cause__)
                    self.assertIsNone(error.__context__)

                    formatted_traceback = "".join(
                        traceback.format_exception(
                            type(error),
                            error,
                            error.__traceback__,
                            chain=True,
                        )
                    )

                    outputs = (
                        str(error),
                        repr(error),
                        repr(error.args),
                        formatted_traceback,
                    )

                    sensitive_values = (
                        *secrets,
                        str(validated_at),
                        RejectionReason.ACCESS_TOKEN_INVALID.value,
                    )

                    for value in sensitive_values:
                        for output in outputs:
                            self.assertNotIn(value, output)
                else:
                    self.fail(
                        "AuthSchemaInvalidError was not raised"
                    )


class StoredTokenRejectedConsistencyTests(unittest.TestCase):
    """
    REJECTED状態のStoredTokenの整合性を確認する。

    基本フィールド検証済みの辞書を使用し、
    拒否理由の必須条件と、その他のフィールドに
    不要な制約が設けられていないことを検証する。
    """

    def make_data(self, **overrides):
        data = {
            "schema_version": 1,
            "auth_method": "device_code",
            "client_id": "example_client_id",
            "generation": 1,
            "expected_user_id": None,
            "user_id": None,
            "login": None,
            "access_token": "example_access_token",
            "refresh_token": "example_refresh_token",
            "token_type": "bearer",
            "scopes": [],
            "issued_at": 1796000000,
            "expires_at": 1796014400,
            "validated_at": None,
            "updated_at": 1796000001,
            "validation_state": "rejected",
            "refresh_state": "idle",
            "disconnect_state": "none",
            "rejection_reason": "access_token_invalid",
        }

        data.update(overrides)

        return _validate_stored_token_json_fields(data)

    def assert_rejected_invalid(self, **overrides):
        data = self.make_data(**overrides)

        with self.assertRaises(
            AuthSchemaInvalidError
        ) as context:
            _validate_stored_token_rejected(data)

        self.assertIs(
            type(context.exception),
            AuthSchemaInvalidError,
        )

        self.assertEqual(
            str(context.exception),
            "REJECTED状態のトークンに拒否理由がありません。",
        )

        self.assertIsNone(context.exception.__cause__)
        self.assertIsNone(context.exception.__context__)

    def test_accepts_rejected_token(self):
        data = self.make_data()

        self.assertIs(
            data["validation_state"],
            ValidationState.REJECTED,
        )

        self.assertIs(
            data["rejection_reason"],
            RejectionReason.ACCESS_TOKEN_INVALID,
        )

        self.assertIsNone(
            _validate_stored_token_rejected(data)
        )

    def test_accepts_all_rejection_reasons(self):
        for reason in RejectionReason:
            with self.subTest(reason=reason):
                data = self.make_data(
                    rejection_reason=reason.value,
                )

                self.assertIs(
                    data["rejection_reason"],
                    reason,
                )

                self.assertIsNone(
                    _validate_stored_token_rejected(data)
                )

    def test_rejects_missing_rejection_reason(self):
        self.assert_rejected_invalid(
            rejection_reason=None,
        )

    def test_accepts_missing_user_information(self):
        data = self.make_data(
            expected_user_id=None,
            user_id=None,
            login=None,
        )

        self.assertIsNone(
            _validate_stored_token_rejected(data)
        )

    def test_accepts_partial_user_information(self):
        cases = (
            {
                "expected_user_id": "123456789",
            },
            {
                "user_id": "123456789",
            },
            {
                "login": "example_user",
            },
            {
                "expected_user_id": "123456789",
                "login": "example_user",
            },
            {
                "user_id": "123456789",
                "login": "example_user",
            },
            {
                "expected_user_id": "123456789",
                "user_id": "123456789",
            },
        )

        for index, overrides in enumerate(cases):
            with self.subTest(case=index):
                data = self.make_data(**overrides)

                self.assertIsNone(
                    _validate_stored_token_rejected(data)
                )

    def test_accepts_matching_user_information(self):
        data = self.make_data(
            expected_user_id="123456789",
            user_id="123456789",
            login="example_user",
        )

        self.assertIsNone(
            _validate_stored_token_rejected(data)
        )

    def test_accepts_mismatched_user_information(self):
        data = self.make_data(
            expected_user_id="123456789",
            user_id="987654321",
            login="example_user",
        )

        self.assertIsNone(
            _validate_stored_token_rejected(data)
        )

    def test_accepts_empty_scopes(self):
        data = self.make_data(scopes=[])

        self.assertIsNone(
            _validate_stored_token_rejected(data)
        )

    def test_accepts_incomplete_required_scopes(self):
        cases = (
            ["user:read:chat"],
            ["user:write:chat"],
        )

        for index, scopes in enumerate(cases):
            with self.subTest(case=index):
                data = self.make_data(scopes=scopes)

                self.assertIsNone(
                    _validate_stored_token_rejected(data)
                )

    def test_accepts_all_required_scopes(self):
        data = self.make_data(
            scopes=[
                "user:read:chat",
                "user:write:chat",
            ],
        )

        self.assertIsNone(
            _validate_stored_token_rejected(data)
        )

    def test_accepts_unknown_and_duplicate_scopes(self):
        cases = (
            ["example:unknown:scope"],
            [
                "user:read:chat",
                "user:read:chat",
            ],
            [
                "user:write:chat",
                "example:additional:scope",
                "user:read:chat",
                "user:write:chat",
            ],
        )

        for index, scopes in enumerate(cases):
            with self.subTest(case=index):
                data = self.make_data(scopes=scopes)

                self.assertIsNone(
                    _validate_stored_token_rejected(data)
                )

                self.assertEqual(
                    data["scopes"],
                    tuple(scopes),
                )

    def test_accepts_missing_validated_at(self):
        data = self.make_data(
            validated_at=None,
        )

        self.assertIsNone(
            _validate_stored_token_rejected(data)
        )

    def test_accepts_validated_at_boundaries(self):
        for validated_at in (
            0,
            1796000001,
            MAX_SCHEMA_INTEGER,
        ):
            with self.subTest(
                validated_at=validated_at
            ):
                data = self.make_data(
                    validated_at=validated_at,
                )

                self.assertIsNone(
                    _validate_stored_token_rejected(data)
                )

                self.assertEqual(
                    data["validated_at"],
                    validated_at,
                )

    def test_does_not_require_reason_specific_fields(self):
        cases = (
            (
                RejectionReason.USER_MISMATCH,
                {
                    "expected_user_id": None,
                    "user_id": None,
                },
            ),
            (
                RejectionReason.USER_MISMATCH,
                {
                    "expected_user_id": "123456789",
                    "user_id": "123456789",
                },
            ),
            (
                RejectionReason.SCOPE_MISSING,
                {
                    "scopes": [
                        "user:read:chat",
                        "user:write:chat",
                    ],
                },
            ),
            (
                RejectionReason.CLIENT_MISMATCH,
                {
                    "client_id": "example_client_id",
                },
            ),
            (
                RejectionReason.ACCESS_TOKEN_INVALID,
                {
                    "validated_at": 1796000001,
                },
            ),
            (
                RejectionReason.REFRESH_TOKEN_INVALID,
                {
                    "generation": 1,
                    "refresh_state": "idle",
                },
            ),
        )

        for index, (reason, overrides) in enumerate(cases):
            with self.subTest(case=index):
                data = self.make_data(
                    rejection_reason=reason.value,
                    **overrides,
                )

                self.assertIsNone(
                    _validate_stored_token_rejected(data)
                )

    def test_does_not_restrict_generation(self):
        for generation in (
            1,
            2,
            100,
            MAX_SCHEMA_INTEGER,
        ):
            with self.subTest(generation=generation):
                data = self.make_data(
                    generation=generation,
                )

                self.assertIsNone(
                    _validate_stored_token_rejected(data)
                )

    def test_does_not_restrict_refresh_state(self):
        for refresh_state in RefreshState:
            with self.subTest(
                refresh_state=refresh_state
            ):
                data = self.make_data(
                    refresh_state=refresh_state.value,
                )

                self.assertIsNone(
                    _validate_stored_token_rejected(data)
                )

    def test_does_not_restrict_disconnect_state(self):
        for disconnect_state in DisconnectState:
            with self.subTest(
                disconnect_state=disconnect_state
            ):
                data = self.make_data(
                    disconnect_state=disconnect_state.value,
                )

                self.assertIsNone(
                    _validate_stored_token_rejected(data)
                )

    def test_does_not_restrict_timestamp_relationships(self):
        cases = (
            {
                "issued_at": 0,
                "expires_at": 1,
                "validated_at": 0,
                "updated_at": 0,
            },
            {
                "validated_at": MAX_SCHEMA_INTEGER,
                "updated_at": 0,
            },
            {
                "issued_at": 1796000000,
                "expires_at": 1796000000,
            },
            {
                "issued_at": 1796000001,
                "expires_at": 1796000000,
            },
        )

        for index, overrides in enumerate(cases):
            with self.subTest(case=index):
                data = self.make_data(**overrides)

                self.assertIsNone(
                    _validate_stored_token_rejected(data)
                )

    def test_does_not_modify_input(self):
        valid_data = self.make_data(
            expected_user_id="123456789",
            user_id="987654321",
            login="example_user",
            scopes=[
                "user:write:chat",
                "example:additional:scope",
                "user:read:chat",
                "user:write:chat",
            ],
            validated_at=1796000001,
            rejection_reason="user_mismatch",
        )

        invalid_data = self.make_data(
            rejection_reason=None,
        )

        for name, data, should_reject in (
            ("valid", valid_data, False),
            ("invalid", invalid_data, True),
        ):
            with self.subTest(case=name):
                original = data.copy()
                original_keys = tuple(data)
                original_values = tuple(data.values())

                if should_reject:
                    with self.assertRaises(
                        AuthSchemaInvalidError
                    ):
                        _validate_stored_token_rejected(data)
                else:
                    self.assertIsNone(
                        _validate_stored_token_rejected(data)
                    )

                self.assertEqual(data, original)

                self.assertEqual(
                    tuple(data),
                    original_keys,
                )

                for actual, expected in zip(
                    data.values(),
                    original_values,
                    strict=True,
                ):
                    self.assertIs(actual, expected)

    def test_errors_do_not_expose_sensitive_values(self):
        secrets = (
            "secret_rejected_test_access_token",
            "secret_rejected_test_refresh_token",
            "secret_rejected_test_client_id",
            "secret_rejected_test_expected_user_id",
            "secret_rejected_test_user_id",
            "secret_rejected_test_login",
            "secret_rejected_test_scope",
        )

        validated_at = 1234567890123456789

        data = self.make_data(
            access_token=secrets[0],
            refresh_token=secrets[1],
            client_id=secrets[2],
            expected_user_id=secrets[3],
            user_id=secrets[4],
            login=secrets[5],
            scopes=[secrets[6]],
            validated_at=validated_at,
            rejection_reason=None,
        )

        try:
            _validate_stored_token_rejected(data)
        except AuthSchemaInvalidError as error:
            self.assertIs(
                type(error),
                AuthSchemaInvalidError,
            )

            self.assertEqual(
                str(error),
                "REJECTED状態のトークンに拒否理由がありません。",
            )

            self.assertIsNone(error.__cause__)
            self.assertIsNone(error.__context__)

            formatted_traceback = "".join(
                traceback.format_exception(
                    type(error),
                    error,
                    error.__traceback__,
                    chain=True,
                )
            )

            outputs = (
                str(error),
                repr(error),
                repr(error.args),
                formatted_traceback,
            )

            sensitive_values = (
                *secrets,
                str(validated_at),
            )

            for value in sensitive_values:
                for output in outputs:
                    self.assertNotIn(value, output)
        else:
            self.fail(
                "AuthSchemaInvalidError was not raised"
            )


class StoredTokenConsistencyTests(unittest.TestCase):
    """
    StoredTokenの共通整合性検証を確認する。

    タイムスタンプ検証と認証状態別の検証が
    正しい順序で実行されることを確認する。

    また、想定外の認証状態の拒否、
    例外の伝播および入力辞書の非破壊性を検証する。
    """

    def make_data(
        self,
        state=ValidationState.PENDING,
        **overrides,
    ):
        data = {
            "schema_version": 1,
            "auth_method": "device_code",
            "client_id": "example_client_id",
            "generation": 1,
            "expected_user_id": None,
            "user_id": None,
            "login": None,
            "access_token": "example_access_token",
            "refresh_token": "example_refresh_token",
            "token_type": "bearer",
            "scopes": [],
            "issued_at": 1796000000,
            "expires_at": 1796014400,
            "validated_at": None,
            "updated_at": 1796000001,
            "validation_state": state.value,
            "refresh_state": "idle",
            "disconnect_state": "none",
            "rejection_reason": None,
        }

        if state is ValidationState.VERIFIED:
            data.update(
                expected_user_id="123456789",
                user_id="123456789",
                login="example_user",
                scopes=[
                    "user:read:chat",
                    "user:write:chat",
                ],
                validated_at=1796000001,
            )

        elif state is ValidationState.REJECTED:
            data.update(
                rejection_reason="access_token_invalid",
            )

        data.update(overrides)

        return _validate_stored_token_json_fields(data)

    def assert_consistency_invalid(
        self,
        data,
        expected_message,
    ):
        with self.assertRaises(
            AuthSchemaInvalidError
        ) as context:
            _validate_stored_token_consistency(data)

        self.assertIs(
            type(context.exception),
            AuthSchemaInvalidError,
        )

        self.assertEqual(
            str(context.exception),
            expected_message,
        )

        self.assertIsNone(context.exception.__cause__)
        self.assertIsNone(context.exception.__context__)

    def make_validator_mocks(self):
        parent = Mock()

        validators = (
            "timestamps",
            "pending",
            "verified",
            "rejected",
        )

        for name in validators:
            patcher = patch(
                f"twitch.auth_schema."
                f"_validate_stored_token_{name}",
                return_value=None,
            )

            validator = patcher.start()
            self.addCleanup(patcher.stop)

            parent.attach_mock(
                validator,
                name,
            )

        return parent

    def assert_dispatch(self, state, expected_validator):
        data = self.make_data(state)
        validators = self.make_validator_mocks()

        self.assertIsNone(
            _validate_stored_token_consistency(data)
        )

        expected_calls = [
            ("timestamps", (data,), {}),
            (expected_validator, (data,), {}),
        ]

        self.assertEqual(
            validators.mock_calls,
            expected_calls,
        )

        for name in (
            "pending",
            "verified",
            "rejected",
        ):
            validator = getattr(validators, name)

            if name == expected_validator:
                validator.assert_called_once_with(data)

                self.assertIs(
                    validator.call_args.args[0],
                    data,
                )
            else:
                validator.assert_not_called()

        validators.timestamps.assert_called_once_with(
            data
        )

        self.assertIs(
            validators.timestamps.call_args.args[0],
            data,
        )

    def test_accepts_pending_state(self):
        data = self.make_data(
            ValidationState.PENDING,
        )

        self.assertIsNone(
            _validate_stored_token_consistency(data)
        )

    def test_accepts_verified_state(self):
        data = self.make_data(
            ValidationState.VERIFIED,
        )

        self.assertIsNone(
            _validate_stored_token_consistency(data)
        )

    def test_accepts_rejected_state(self):
        data = self.make_data(
            ValidationState.REJECTED,
        )

        self.assertIsNone(
            _validate_stored_token_consistency(data)
        )

    def test_dispatches_pending_state(self):
        self.assert_dispatch(
            ValidationState.PENDING,
            "pending",
        )

    def test_dispatches_verified_state(self):
        self.assert_dispatch(
            ValidationState.VERIFIED,
            "verified",
        )

    def test_dispatches_rejected_state(self):
        self.assert_dispatch(
            ValidationState.REJECTED,
            "rejected",
        )

    def test_rejects_equal_timestamps_in_all_states(self):
        for state in ValidationState:
            with self.subTest(state=state):
                data = self.make_data(
                    state,
                    issued_at=1796000000,
                    expires_at=1796000000,
                )

                self.assert_consistency_invalid(
                    data,
                    "保存されたトークンの有効期限が"
                    "発行時刻より後ではありません。",
                )

    def test_rejects_reversed_timestamps_in_all_states(self):
        for state in ValidationState:
            with self.subTest(state=state):
                data = self.make_data(
                    state,
                    issued_at=1796000001,
                    expires_at=1796000000,
                )

                self.assert_consistency_invalid(
                    data,
                    "保存されたトークンの有効期限が"
                    "発行時刻より後ではありません。",
                )

    def test_accepts_timestamp_boundaries_in_all_states(self):
        cases = (
            (0, 1),
            (
                MAX_SCHEMA_INTEGER - 1,
                MAX_SCHEMA_INTEGER,
            ),
        )

        for state in ValidationState:
            for issued_at, expires_at in cases:
                with self.subTest(
                    state=state,
                    issued_at=issued_at,
                    expires_at=expires_at,
                ):
                    data = self.make_data(
                        state,
                        issued_at=issued_at,
                        expires_at=expires_at,
                    )

                    self.assertIsNone(
                        _validate_stored_token_consistency(
                            data
                        )
                    )

    def test_rejects_inconsistent_pending_state(self):
        data = self.make_data(
            ValidationState.PENDING,
            user_id="123456789",
        )

        self.assert_consistency_invalid(
            data,
            "未検証のトークンにユーザーIDが"
            "設定されています。",
        )

    def test_rejects_inconsistent_verified_state(self):
        data = self.make_data(
            ValidationState.VERIFIED,
            expected_user_id=None,
        )

        self.assert_consistency_invalid(
            data,
            "VERIFIED状態のトークンに"
            "期待ユーザーIDがありません。",
        )

    def test_rejects_inconsistent_rejected_state(self):
        data = self.make_data(
            ValidationState.REJECTED,
            rejection_reason=None,
        )

        self.assert_consistency_invalid(
            data,
            "REJECTED状態のトークンに"
            "拒否理由がありません。",
        )

    def test_prioritizes_timestamp_error_in_all_states(self):
        cases = (
            (
                ValidationState.PENDING,
                {"user_id": "123456789"},
            ),
            (
                ValidationState.VERIFIED,
                {"expected_user_id": None},
            ),
            (
                ValidationState.REJECTED,
                {"rejection_reason": None},
            ),
        )

        for state, overrides in cases:
            with self.subTest(state=state):
                data = self.make_data(
                    state,
                    issued_at=1796000000,
                    expires_at=1796000000,
                    **overrides,
                )

                self.assert_consistency_invalid(
                    data,
                    "保存されたトークンの有効期限が"
                    "発行時刻より後ではありません。",
                )

    def test_stops_after_timestamp_error(self):
        data = self.make_data()
        validators = self.make_validator_mocks()

        expected_error = AuthSchemaInvalidError(
            "timestamp test error"
        )

        validators.timestamps.side_effect = expected_error

        with self.assertRaises(
            AuthSchemaInvalidError
        ) as context:
            _validate_stored_token_consistency(data)

        self.assertIs(
            context.exception,
            expected_error,
        )

        self.assertEqual(
            validators.mock_calls,
            [
                ("timestamps", (data,), {}),
            ],
        )

        validators.pending.assert_not_called()
        validators.verified.assert_not_called()
        validators.rejected.assert_not_called()

    def test_propagates_pending_error_unchanged(self):
        data = self.make_data(
            ValidationState.PENDING,
        )

        validators = self.make_validator_mocks()

        expected_error = AuthSchemaInvalidError(
            "pending test error"
        )

        validators.pending.side_effect = expected_error

        with self.assertRaises(
            AuthSchemaInvalidError
        ) as context:
            _validate_stored_token_consistency(data)

        self.assertIs(
            context.exception,
            expected_error,
        )

        self.assertEqual(
            validators.mock_calls,
            [
                ("timestamps", (data,), {}),
                ("pending", (data,), {}),
            ],
        )

        validators.verified.assert_not_called()
        validators.rejected.assert_not_called()

    def test_propagates_verified_error_unchanged(self):
        data = self.make_data(
            ValidationState.VERIFIED,
        )

        validators = self.make_validator_mocks()

        expected_error = AuthSchemaInvalidError(
            "verified test error"
        )

        validators.verified.side_effect = expected_error

        with self.assertRaises(
            AuthSchemaInvalidError
        ) as context:
            _validate_stored_token_consistency(data)

        self.assertIs(
            context.exception,
            expected_error,
        )

        self.assertEqual(
            validators.mock_calls,
            [
                ("timestamps", (data,), {}),
                ("verified", (data,), {}),
            ],
        )

        validators.pending.assert_not_called()
        validators.rejected.assert_not_called()

    def test_propagates_rejected_error_unchanged(self):
        data = self.make_data(
            ValidationState.REJECTED,
        )

        validators = self.make_validator_mocks()

        expected_error = AuthSchemaInvalidError(
            "rejected test error"
        )

        validators.rejected.side_effect = expected_error

        with self.assertRaises(
            AuthSchemaInvalidError
        ) as context:
            _validate_stored_token_consistency(data)

        self.assertIs(
            context.exception,
            expected_error,
        )

        self.assertEqual(
            validators.mock_calls,
            [
                ("timestamps", (data,), {}),
                ("rejected", (data,), {}),
            ],
        )

        validators.pending.assert_not_called()
        validators.verified.assert_not_called()

    def test_rejects_raw_state_strings(self):
        for state in ValidationState:
            with self.subTest(state=state):
                data = self.make_data(state)

                data["validation_state"] = state.value

                self.assert_consistency_invalid(
                    data,
                    "保存されたトークンの認証状態が不正です。",
                )

    def test_rejects_unexpected_state_values(self):
        values = (
            None,
            True,
            False,
            0,
            1,
            "",
            "unknown",
            [],
            {},
            AuthState.UNINITIALIZED,
        )

        for index, value in enumerate(values):
            with self.subTest(case=index):
                data = self.make_data()

                data["validation_state"] = value

                self.assert_consistency_invalid(
                    data,
                    "保存されたトークンの認証状態が不正です。",
                )

    def test_rejects_other_enum_with_matching_value(self):
        class OtherValidationState(str, Enum):
            PENDING = "pending"
            VERIFIED = "verified"
            REJECTED = "rejected"

        for state in OtherValidationState:
            with self.subTest(state=state):
                data = self.make_data()

                data["validation_state"] = state

                self.assert_consistency_invalid(
                    data,
                    "保存されたトークンの認証状態が不正です。",
                )

    def test_does_not_dispatch_unexpected_state(self):
        data = self.make_data()
        data["validation_state"] = "pending"

        validators = self.make_validator_mocks()

        self.assert_consistency_invalid(
            data,
            "保存されたトークンの認証状態が不正です。",
        )

        self.assertEqual(
            validators.mock_calls,
            [
                ("timestamps", (data,), {}),
            ],
        )

        validators.pending.assert_not_called()
        validators.verified.assert_not_called()
        validators.rejected.assert_not_called()

    def test_prioritizes_timestamp_error_over_invalid_state(self):
        data = self.make_data(
            issued_at=1796000000,
            expires_at=1796000000,
        )

        data["validation_state"] = "unknown"

        self.assert_consistency_invalid(
            data,
            "保存されたトークンの有効期限が"
            "発行時刻より後ではありません。",
        )

    def test_does_not_modify_valid_input(self):
        for state in ValidationState:
            with self.subTest(state=state):
                data = self.make_data(state)

                original = data.copy()
                original_keys = tuple(data)
                original_values = tuple(data.values())

                self.assertIsNone(
                    _validate_stored_token_consistency(
                        data
                    )
                )

                self.assertEqual(data, original)

                self.assertEqual(
                    tuple(data),
                    original_keys,
                )

                for actual, expected in zip(
                    data.values(),
                    original_values,
                    strict=True,
                ):
                    self.assertIs(actual, expected)

    def test_does_not_modify_invalid_input(self):
        cases = (
            (
                ValidationState.PENDING,
                {"user_id": "123456789"},
            ),
            (
                ValidationState.VERIFIED,
                {"expected_user_id": None},
            ),
            (
                ValidationState.REJECTED,
                {"rejection_reason": None},
            ),
            (
                ValidationState.PENDING,
                {
                    "issued_at": 1796000000,
                    "expires_at": 1796000000,
                },
            ),
        )

        for index, (state, overrides) in enumerate(cases):
            with self.subTest(case=index):
                data = self.make_data(
                    state,
                    **overrides,
                )

                original = data.copy()
                original_keys = tuple(data)
                original_values = tuple(data.values())

                with self.assertRaises(
                    AuthSchemaInvalidError
                ):
                    _validate_stored_token_consistency(
                        data
                    )

                self.assertEqual(data, original)

                self.assertEqual(
                    tuple(data),
                    original_keys,
                )

                for actual, expected in zip(
                    data.values(),
                    original_values,
                    strict=True,
                ):
                    self.assertIs(actual, expected)


class StoredTokenCodecTests(unittest.TestCase):
    """公開変換APIの結合検証。認証情報はすべてダミー値。"""

    def make_token(self, state=ValidationState.PENDING, **overrides):
        token = StoredToken(
            schema_version=1,
            auth_method="device_code",
            client_id="example_client_id",
            generation=1,
            expected_user_id=None,
            user_id=None,
            login=None,
            access_token="DUMMY_CODEC_ACCESS_A",
            refresh_token="DUMMY_CODEC_REFRESH_B",
            token_type="bearer",
            scopes=(),
            issued_at=10,
            expires_at=20,
            validated_at=None,
            updated_at=11,
            validation_state=state,
            refresh_state=RefreshState.IDLE,
            disconnect_state=DisconnectState.NONE,
            rejection_reason=None,
        )
        if state is ValidationState.VERIFIED:
            token = replace(
                token,
                expected_user_id="123",
                user_id="123",
                login="example_user",
                scopes=("user:write:chat", "user:read:chat",
                        "example:extra", "user:read:chat"),
                validated_at=11,
            )
        elif state is ValidationState.REJECTED:
            token = replace(
                token, rejection_reason=RejectionReason.ACCESS_TOKEN_INVALID,
            )
        return replace(token, **overrides)

    def wire_fields(self, token):
        # 独立した期待値。実装の非公開変換関数に依存しない。
        return {
            field.name: (
                value.value if isinstance(value, Enum)
                else list(value) if isinstance(value, tuple)
                else value
            )
            for field in fields(StoredToken)
            for value in (getattr(token, field.name),)
        }

    def wire_bytes(self, token):
        return json.dumps(
            self.wire_fields(token), ensure_ascii=False,
        ).encode("utf-8")

    def assert_model(self, actual, expected):
        self.assertIs(type(actual), StoredToken)
        for field in fields(StoredToken):
            with self.subTest(field=field.name):
                actual_value = getattr(actual, field.name)
                expected_value = getattr(expected, field.name)
                self.assertIs(type(actual_value), type(expected_value))
                if isinstance(expected_value, Enum):
                    self.assertIs(actual_value, expected_value)
                else:
                    self.assertTrue(actual_value == expected_value)

    def assert_safe_error(self, function, value, error, secrets=()):
        try:
            function(value)
        except AuthSchemaError as exc:
            self.assertIs(type(exc), error)
            self.assertIsNone(exc.__cause__)
            self.assertIsNone(exc.__context__)
            rendered = "".join(traceback.format_exception(exc))
            for secret in secrets:
                self.assertFalse(secret in str(exc))
                self.assertFalse(secret in rendered)
            return str(exc)
        self.fail("Expected schema error was not raised")

    def test_round_trip_all_36_state_combinations(self):
        for state in ValidationState:
            for refresh in RefreshState:
                for disconnect in DisconnectState:
                    with self.subTest(state=state, refresh=refresh,
                                      disconnect=disconnect):
                        token = self.make_token(
                            state, refresh_state=refresh,
                            disconnect_state=disconnect,
                        )
                        encoded = encode_stored_token(token)
                        self.assertIs(type(encoded), bytes)
                        self.assertTrue(json.loads(encoded) == self.wire_fields(token))
                        self.assert_model(decode_stored_token(encoded), token)
                        self.assert_model(decode_stored_token(self.wire_bytes(token)), token)
                        self.assertTrue(encode_stored_token(decode_stored_token(encoded)) == encoded)

    def test_rejected_reasons_and_historical_fields(self):
        for reason in RejectionReason:
            with self.subTest(reason=reason):
                token = self.make_token(
                    ValidationState.REJECTED, rejection_reason=reason,
                    expected_user_id="123", user_id="456",
                    login="previous_user", scopes=("example:extra",),
                    validated_at=0, updated_at=0,
                )
                self.assert_model(decode_stored_token(encode_stored_token(token)), token)

    def test_pending_pinned_user_and_numeric_boundaries(self):
        for generation, issued, expires, expected in (
            (1, 0, 1, None),
            (MAX_SCHEMA_INTEGER, MAX_SCHEMA_INTEGER - 1, MAX_SCHEMA_INTEGER, "123"),
        ):
            with self.subTest(generation=generation):
                token = self.make_token(
                    generation=generation, issued_at=issued, expires_at=expires,
                    expected_user_id=expected, updated_at=MAX_SCHEMA_INTEGER,
                )
                self.assert_model(decode_stored_token(encode_stored_token(token)), token)

    def test_utf8_layout_and_exact_fields(self):
        token = self.make_token(ValidationState.VERIFIED, login="日本語🎵")
        expected = self.wire_fields(token)
        raw = encode_stored_token(token)
        self.assertTrue(raw == (json.dumps(expected, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
        self.assertTrue("日本語🎵".encode("utf-8") in raw)
        self.assertEqual(tuple(json.loads(raw)), tuple(expected))
        self.assertEqual(len(json.loads(raw)), 19)
        self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))

    def test_decode_accepts_different_json_field_order(self):
        token = self.make_token(ValidationState.VERIFIED)
        data = dict(reversed(tuple(self.wire_fields(token).items())))
        self.assert_model(decode_stored_token(json.dumps(data).encode()), token)

    def test_model_and_input_bytes_not_modified(self):
        token = self.make_token(ValidationState.VERIFIED)
        originals = tuple(getattr(token, f.name) for f in fields(token))
        raw = self.wire_bytes(token)
        snapshot = bytes(bytearray(raw))
        encode_stored_token(token)
        decode_stored_token(raw)
        self.assertTrue(raw == snapshot)
        for field, original in zip(fields(token), originals, strict=True):
            self.assertIs(getattr(token, field.name), original)

    def test_exact_size_and_oversize_encode(self):
        token = self.make_token(access_token="A")
        size = len(encode_stored_token(token))
        exact = replace(token, access_token="A" * (MAX_PRIVATE_FILE_BYTES - size + 1))
        raw = encode_stored_token(exact)
        self.assertEqual(len(raw), MAX_PRIVATE_FILE_BYTES)
        self.assert_model(decode_stored_token(raw), exact)
        self.assert_safe_error(encode_stored_token, replace(exact, access_token=exact.access_token + "A"), AuthSchemaInvalidError)

    def test_multibyte_size_limit(self):
        token = self.make_token(access_token="あ" * (MAX_PRIVATE_FILE_BYTES // 3))
        self.assert_safe_error(encode_stored_token, token, AuthSchemaInvalidError)

    def test_decode_rejects_malformed_or_oversize_json(self):
        cases = (
            b"", b"\xff", b"\xef\xbb\xbf{}", b"[]", b"{",
            b'{"schema_version":1,"schema_version":1}',
            b'{"schema_version":NaN}',
            b" " * MAX_PRIVATE_FILE_BYTES + b"{}",
            "{}", bytearray(b"{}"), memoryview(b"{}"),
        )
        for index, raw in enumerate(cases):
            with self.subTest(case=index):
                self.assert_safe_error(decode_stored_token, raw, AuthSchemaInvalidError)

    def test_decode_rejects_invalid_field_and_key(self):
        for field, value in (
            ("generation", True), ("scopes", "user:read:chat"),
            ("access_token", "has whitespace"), ("refresh_state", "other"),
            ("schema_version", True),
        ):
            with self.subTest(field=field):
                data = self.wire_fields(self.make_token())
                data[field] = value
                self.assert_safe_error(decode_stored_token, json.dumps(data).encode(), AuthSchemaInvalidError)
        data = self.wire_fields(self.make_token())
        del data["validated_at"]
        self.assert_safe_error(decode_stored_token, json.dumps(data).encode(), AuthSchemaInvalidError)
        data = self.wire_fields(self.make_token())
        data["unexpected"] = None
        self.assert_safe_error(decode_stored_token, json.dumps(data).encode(), AuthSchemaInvalidError)

    def test_encode_rejects_wrong_model_and_field_types(self):
        token = self.make_token()
        cases = (
            self.wire_fields(token), None, object(),
            replace(token, generation=True), replace(token, scopes=[]),
            replace(token, validation_state="pending"),
            replace(token, refresh_token="has whitespace"),
            replace(token, schema_version=True),
        )
        for index, value in enumerate(cases):
            with self.subTest(case=index):
                self.assert_safe_error(encode_stored_token, value, AuthSchemaInvalidError)

    def test_unsupported_schema_distinct_on_both_paths(self):
        token = self.make_token(schema_version=2)
        self.assert_safe_error(encode_stored_token, token, AuthSchemaUnsupportedError)
        self.assert_safe_error(decode_stored_token, self.wire_bytes(token), AuthSchemaUnsupportedError)

    def test_consistency_errors_on_both_paths(self):
        for state, override in (
            (ValidationState.PENDING, {"user_id": "123"}),
            (ValidationState.VERIFIED, {"scopes": ("user:read:chat",)}),
            (ValidationState.REJECTED, {"rejection_reason": None}),
        ):
            with self.subTest(state=state):
                token = self.make_token(state, **override)
                a = self.assert_safe_error(encode_stored_token, token, AuthSchemaInvalidError)
                b = self.assert_safe_error(decode_stored_token, self.wire_bytes(token), AuthSchemaInvalidError)
                self.assertEqual(a, b)
                compound = replace(token, expires_at=token.issued_at)
                a = self.assert_safe_error(encode_stored_token, compound, AuthSchemaInvalidError)
                b = self.assert_safe_error(decode_stored_token, self.wire_bytes(compound), AuthSchemaInvalidError)
                self.assertEqual(a, b)
                self.assertEqual(a, "保存されたトークンの有効期限が発行時刻より後ではありません。")

    def test_secrets_not_in_normal_error_or_traceback(self):
        token = self.make_token(user_id="123")
        secrets = (token.access_token, token.refresh_token)
        self.assert_safe_error(encode_stored_token, token, AuthSchemaInvalidError, secrets)
        self.assert_safe_error(decode_stored_token, self.wire_bytes(token), AuthSchemaInvalidError, secrets)
        self.assert_safe_error(decode_stored_token, self.wire_bytes(token) + b"!", AuthSchemaInvalidError, secrets)


class AuthStatusCodecTests(unittest.TestCase):
    """AuthStatusの厳密な通知スキーマと公開変換の統合検証。"""

    FIELD_NAMES = (
        "schema_version", "state", "operation_state", "persistence_state",
        "ownership_state", "authenticated", "user_id", "login", "display_name",
        "generation", "validated_at", "expires_at", "updated_at",
        "persistence_pending", "reauthentication_required", "error_code",
    )
    ENUM_FIELDS = {
        "state": AuthState,
        "operation_state": OperationState,
        "persistence_state": PersistenceState,
        "ownership_state": OwnershipState,
        "error_code": AuthErrorCode,
    }

    def make_status(self, **overrides):
        data = {
            "schema_version": 1,
            "state": AuthState.UNINITIALIZED,
            "operation_state": OperationState.IDLE,
            "persistence_state": PersistenceState.NOT_APPLICABLE,
            "ownership_state": OwnershipState.NOT_ACQUIRED,
            "authenticated": False,
            "user_id": None,
            "login": None,
            "display_name": None,
            "generation": None,
            "validated_at": None,
            "expires_at": None,
            "updated_at": 1796000000,
            "persistence_pending": False,
            "reauthentication_required": False,
            "error_code": None,
        }
        data.update(overrides)
        return AuthStatus(**data)

    def make_authenticated(self, **overrides):
        data = {
            "state": AuthState.AUTHENTICATED,
            "persistence_state": PersistenceState.SYNCED,
            "ownership_state": OwnershipState.OWNED,
            "authenticated": True,
            "user_id": "123456789",
            "login": "example_user",
            "display_name": "Example User",
            "generation": 1,
            "validated_at": 1796000000,
            "expires_at": 1796014400,
        }
        data.update(overrides)
        return self.make_status(**data)

    def wire_fields(self, status):
        result = {}
        for field in self.FIELD_NAMES:
            value = getattr(status, field)
            result[field] = value.value if isinstance(value, Enum) else value
        return result

    def wire_bytes(self, status):
        return json.dumps(self.wire_fields(status), ensure_ascii=True).encode("utf-8")

    def assert_round_trip(self, status):
        encoded = encode_auth_status(status)
        decoded = decode_auth_status(encoded)
        self.assertIs(type(decoded), AuthStatus)
        self.assertEqual(decoded, status)
        self.assertEqual(decode_auth_status(self.wire_bytes(status)), status)
        self.assertEqual(encode_auth_status(decoded), encoded)
        for field, enum_type in self.ENUM_FIELDS.items():
            value = getattr(decoded, field)
            if value is not None:
                self.assertIs(type(value), enum_type)
                self.assertIs(value, getattr(status, field))
        return encoded

    def assert_rejected(self, fn, value, error=AuthSchemaInvalidError, *, markers=()):
        # 例外を捕捉した時点で通常のトレースバックも検証する。
        # unittest.assertRaisesは捕捉後にtracebackを除去するため使用しない。
        try:
            fn(value)
        except error as exc:
            self.assertIs(type(exc), error)
            message = str(exc)
            if markers:
                rendered = "".join(traceback.format_exception(exc))
                for marker in markers:
                    self.assertNotIn(marker, message)
                    self.assertNotIn(marker, rendered)
            return message
        self.fail("Expected AuthStatus schema error")

    def assert_consistency_rejected(self, status):
        encoded_error = self.assert_rejected(encode_auth_status, status)
        decoded_error = self.assert_rejected(decode_auth_status, self.wire_bytes(status))
        self.assertEqual(encoded_error, decoded_error)

    def test_exact_schema_fields_and_version(self):
        self.assertEqual(AUTH_STATUS_SCHEMA_VERSION, 1)
        self.assertIs(type(_AUTH_STATUS_FIELDS), frozenset)
        self.assertEqual(_AUTH_STATUS_FIELDS, frozenset(self.FIELD_NAMES))
        self.assertEqual(tuple(f.name for f in fields(AuthStatus)), self.FIELD_NAMES)
        self.assertEqual(len(_AUTH_STATUS_FIELDS), 16)

    def test_round_trip_initial_and_authenticated(self):
        for status in (self.make_status(), self.make_authenticated()):
            with self.subTest(state=status.state):
                encoded = self.assert_round_trip(status)
                self.assertEqual(json.loads(encoded), self.wire_fields(status))

    def test_utf8_layout_and_exact_output(self):
        status = self.make_authenticated(display_name="  表示 名 🎵  ")
        encoded = self.assert_round_trip(status)
        expected = (json.dumps(self.wire_fields(status), ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        self.assertEqual(encoded, expected)
        self.assertEqual(tuple(json.loads(encoded)), self.FIELD_NAMES)
        self.assertIn("表示 名 🎵".encode("utf-8"), encoded)
        self.assertFalse(encoded.startswith(b"\xef\xbb\xbf"))
        self.assertTrue(encoded.endswith(b"\n"))
        self.assertFalse(encoded.endswith(b"\n\n"))

    def test_all_error_codes_and_null(self):
        for code in (None, *AuthErrorCode):
            with self.subTest(code=code):
                status = self.make_status(error_code=code)
                encoded = self.assert_round_trip(status)
                self.assertEqual(json.loads(encoded)["error_code"], None if code is None else code.value)

    def test_status_state_matrix(self):
        # 独立した許容表で全状態と3つのbooleanの組合せを判定する。
        auth_allowed = {
            AuthState.UNINITIALIZED: {False},
            AuthState.UNAUTHENTICATED: {False},
            AuthState.UNVERIFIED: {False},
            AuthState.AUTHENTICATED: {True},
            AuthState.DEGRADED: {False, True},
            AuthState.REAUTHENTICATION_REQUIRED: {False},
            AuthState.BLOCKED: {False},
        }
        pending_allowed = {
            PersistenceState.NOT_APPLICABLE: {False},
            PersistenceState.SYNCED: {False},
            PersistenceState.PENDING: {True},
            PersistenceState.UNCERTAIN: {True},
            PersistenceState.FAILED: {False, True},
        }
        count = 0
        for state in AuthState:
            for operation in OperationState:
                for persistence in PersistenceState:
                    for ownership in OwnershipState:
                        for authenticated in (False, True):
                            for pending in (False, True):
                                for reauth in (False, True):
                                    with self.subTest(state=state, operation=operation,
                                                      persistence=persistence, ownership=ownership,
                                                      authenticated=authenticated, pending=pending, reauth=reauth):
                                        status = self.make_authenticated(
                                            state=state, operation_state=operation,
                                            persistence_state=persistence, ownership_state=ownership,
                                            authenticated=authenticated, persistence_pending=pending,
                                            reauthentication_required=reauth,
                                        )
                                        allowed = authenticated in auth_allowed[state] and pending in pending_allowed[persistence]
                                        if state is AuthState.REAUTHENTICATION_REQUIRED:
                                            allowed = allowed and reauth
                                        if authenticated:
                                            allowed = allowed and ownership is OwnershipState.OWNED and operation is not OperationState.STOPPED and not reauth
                                        if allowed:
                                            self.assert_round_trip(status)
                                        else:
                                            self.assert_consistency_rejected(status)
                                        count += 1
        self.assertEqual(count, 15400)

    def test_authenticated_required_information(self):
        for state in (AuthState.AUTHENTICATED, AuthState.DEGRADED):
            for field in ("user_id", "login", "generation", "validated_at", "expires_at"):
                with self.subTest(state=state, field=field):
                    self.assert_consistency_rejected(self.make_authenticated(state=state, **{field: None}))
            self.assert_round_trip(self.make_authenticated(state=state, display_name=None))

    def test_historical_information_and_numeric_boundaries(self):
        for status in (
            self.make_status(updated_at=0),
            self.make_status(generation=1, validated_at=MAX_SCHEMA_INTEGER, expires_at=0, updated_at=MAX_SCHEMA_INTEGER),
            self.make_status(state=AuthState.UNVERIFIED, user_id="old_user", generation=MAX_SCHEMA_INTEGER),
            self.make_authenticated(generation=MAX_SCHEMA_INTEGER, validated_at=MAX_SCHEMA_INTEGER, expires_at=0, updated_at=0),
            self.make_authenticated(generation=1, validated_at=0, expires_at=MAX_SCHEMA_INTEGER, updated_at=MAX_SCHEMA_INTEGER),
        ):
            with self.subTest(state=status.state, generation=status.generation):
                self.assert_round_trip(status)

    def test_pending_storage_can_report_existing_authentication(self):
        for persistence, pending in (
            (PersistenceState.PENDING, True),
            (PersistenceState.UNCERTAIN, True),
            (PersistenceState.FAILED, True),
            (PersistenceState.FAILED, False),
        ):
            with self.subTest(persistence=persistence, pending=pending):
                self.assert_round_trip(self.make_authenticated(
                    state=AuthState.DEGRADED, operation_state=OperationState.PERSISTING,
                    persistence_state=persistence, persistence_pending=pending,
                ))

    def test_missing_and_unknown_json_fields(self):
        base = self.wire_fields(self.make_status())
        for field in self.FIELD_NAMES:
            with self.subTest(missing=field):
                obj = dict(base)
                del obj[field]
                self.assert_rejected(decode_auth_status, json.dumps(obj).encode())
        for field in ("access_token", "refresh_token", "client_id", "client_secret", "device_code",
                      "user_code", "verification_uri", "authorization_url", "headers", "response", "exception", "traceback", "unknown_field"):
            with self.subTest(unknown=field):
                obj = dict(base, **{field: "AVB_R2_DUMMY_UNKNOWN_VALUE"})
                self.assert_rejected(decode_auth_status, json.dumps(obj).encode(), markers=("AVB_R2_DUMMY_UNKNOWN_VALUE",))

    def test_strict_json_field_values(self):
        cases = {
            "schema_version": (None, True, 0, -1, 1.0, "1"),
            "state": (None, True, 1, "AUTHENTICATED", "authenticated ", "unknown"),
            "operation_state": (None, {}, "unknown"),
            "persistence_state": (None, [], "unknown"),
            "ownership_state": (None, 0, "unknown"),
            "authenticated": (None, 0, 1, "false"),
            "user_id": (False, 12, "", " ", "a b", "a\n", "\ud800"),
            "login": (False, 12, "", " ", "a b", "\x7f", "\ud800"),
            "display_name": (False, 12, "", "  ", "a\n", "\ud800"),
            "generation": (True, 0, -1, 1.0, "1", MAX_SCHEMA_INTEGER + 1),
            "validated_at": (True, -1, 1.0, "1", MAX_SCHEMA_INTEGER + 1),
            "expires_at": (True, -1, 1.0, "1", MAX_SCHEMA_INTEGER + 1),
            "updated_at": (None, True, -1, 1.0, "1", MAX_SCHEMA_INTEGER + 1),
            "persistence_pending": (None, 0, 1, "false"),
            "reauthentication_required": (None, 0, 1, "false"),
            "error_code": (False, 1, "", "AVB_R2_DUMMY_ERROR_VALUE"),
        }
        for field, invalid in cases.items():
            for index, value in enumerate(invalid):
                with self.subTest(field=field, case=index):
                    obj = self.wire_fields(self.make_status())
                    obj[field] = value
                    self.assert_rejected(decode_auth_status, json.dumps(obj).encode(), markers=("AVB_R2_DUMMY_ERROR_VALUE",))

    def test_strict_model_fields_and_types(self):
        class IntSubclass(int):
            pass

        class StringSubclass(str):
            pass

        class StatusSubclass(AuthStatus):
            pass

        for invalid in (None, {}, self.wire_fields(self.make_status()), object.__new__(AuthStatus), object.__new__(StatusSubclass)):
            self.assert_rejected(encode_auth_status, invalid)
        base = self.make_status()
        cases = {
            "schema_version": (None, True, IntSubclass(1), 0, 1.0, "1"),
            "state": (None, "uninitialized", OperationState.IDLE),
            "operation_state": (None, "idle", AuthState.UNINITIALIZED),
            "persistence_state": (None, "not_applicable", OwnershipState.NOT_ACQUIRED),
            "ownership_state": (None, "not_acquired", PersistenceState.NOT_APPLICABLE),
            "authenticated": (None, 0, 1, "false"),
            "user_id": (False, StringSubclass("id"), "", "a b", "\ud800"),
            "login": (False, StringSubclass("name"), "", "a b", "\n"),
            "display_name": (False, StringSubclass("name"), "", "  ", "a\n", "\ud800"),
            "generation": (True, 0, -1, IntSubclass(1), MAX_SCHEMA_INTEGER + 1),
            "validated_at": (True, -1, 1.0, "1", MAX_SCHEMA_INTEGER + 1),
            "expires_at": (True, -1, 1.0, "1", MAX_SCHEMA_INTEGER + 1),
            "updated_at": (None, True, -1, 1.0, "1", MAX_SCHEMA_INTEGER + 1),
            "persistence_pending": (None, 0, 1, "false"),
            "reauthentication_required": (None, 0, 1, "false"),
            "error_code": (False, "network_error", AuthState.BLOCKED),
        }
        for field, invalid in cases.items():
            for index, value in enumerate(invalid):
                with self.subTest(field=field, case=index):
                    self.assert_rejected(encode_auth_status, replace(base, **{field: value}))
        for field, enum_type in self.ENUM_FIELDS.items():
            with self.subTest(unregistered_enum=field):
                fake = str.__new__(enum_type, next(iter(enum_type)).value)
                self.assert_rejected(encode_auth_status, replace(base, **{field: fake}))
        for missing in self.FIELD_NAMES:
            with self.subTest(missing=missing):
                obj = object.__new__(AuthStatus)
                for field in self.FIELD_NAMES:
                    if field != missing:
                        object.__setattr__(obj, field, getattr(base, field))
                self.assert_rejected(encode_auth_status, obj)

    def test_version_error_and_precedence(self):
        for version in (2, MAX_SCHEMA_INTEGER):
            with self.subTest(version=version):
                status = self.make_status(schema_version=version)
                self.assert_rejected(encode_auth_status, status, AuthSchemaUnsupportedError)
                self.assert_rejected(decode_auth_status, self.wire_bytes(status), AuthSchemaUnsupportedError)
                obj = self.wire_fields(status)
                obj.pop("state")
                self.assert_rejected(decode_auth_status, json.dumps(obj).encode(), AuthSchemaUnsupportedError)
                self.assert_rejected(encode_auth_status, replace(status, updated_at=-1), AuthSchemaUnsupportedError)
        obj = self.wire_fields(self.make_status(schema_version=2))
        obj[1] = None
        self.assert_rejected(_validate_auth_status_json_fields, obj)

    def test_json_and_model_field_paths_match_without_mutation(self):
        status = self.make_authenticated(display_name="  表示 名  ")
        obj = self.wire_fields(status)
        before = dict(obj)
        snapshot = tuple(getattr(status, field) for field in self.FIELD_NAMES)
        a = _validate_auth_status_json_fields(obj)
        b = _validate_auth_status_model_fields(status)
        self.assertEqual(a, b)
        self.assertEqual(tuple(a), self.FIELD_NAMES)
        self.assertEqual(tuple(b), self.FIELD_NAMES)
        self.assertIsNot(a, obj)
        self.assertIsNot(a, b)
        wire = self.wire_bytes(status)
        self.assert_round_trip(status)
        self.assertEqual(obj, before)
        self.assertEqual(self.wire_bytes(status), wire)
        self.assertEqual(tuple(getattr(status, field) for field in self.FIELD_NAMES), snapshot)
        reversed_obj = dict(reversed(tuple(obj.items())))
        self.assertEqual(decode_auth_status(json.dumps(reversed_obj).encode()), status)

    def test_field_validation_separate_from_consistency(self):
        status = self.make_authenticated(ownership_state=OwnershipState.BUSY, generation=None)
        obj = self.wire_fields(status)
        self.assertEqual(_validate_auth_status_model_fields(status), _validate_auth_status_json_fields(obj))
        before = dict(obj)
        self.assert_consistency_rejected(status)
        self.assertEqual(obj, before)
        self.assertIs(status.ownership_state, OwnershipState.BUSY)
        self.assertIsNone(status.generation)

    def test_malformed_json_and_invalid_input_type(self):
        valid = self.wire_bytes(self.make_status())
        for index, data in enumerate((None, "{}", bytearray(valid), b"", b"[]", b"null", b"{", b"\xff", b"\xef\xbb\xbf" + valid,
                                      b'{"schema_version":1,"schema_version":1}', b'{"schema_version":NaN}',
                                      b'{"a":' + b'[' * 17 + b'0' + b']' * 17 + b'}', valid + b"!")):
            with self.subTest(case=index):
                self.assert_rejected(decode_auth_status, data)

    def test_size_boundary_and_multibyte_limit(self):
        base = self.make_status(display_name="x")
        for char in ("x", "界"):
            with self.subTest(char=char):
                overhead = len(encode_auth_status(base)) - 1
                room = MAX_PRIVATE_FILE_BYTES - overhead
                width = len(char.encode("utf-8"))
                text = char * (room // width) + "x" * (room % width)
                status = replace(base, display_name=text)
                encoded = encode_auth_status(status)
                self.assertEqual(len(encoded), MAX_PRIVATE_FILE_BYTES)
                self.assertEqual(decode_auth_status(encoded), status)
                self.assert_rejected(encode_auth_status, replace(status, display_name=text + char))
                self.assert_rejected(decode_auth_status, encoded + b" ")

    def test_sensitive_values_not_in_errors_or_tracebacks(self):
        marker = "AVB_R2_DUMMY_SENSITIVE_MARKER"
        status = self.make_authenticated(display_name=marker, error_code="unknown_" + marker)
        self.assert_rejected(encode_auth_status, status, markers=(marker,))
        self.assert_rejected(decode_auth_status, self.wire_bytes(status), markers=(marker,))
        invalid = self.make_authenticated(display_name=marker, ownership_state=OwnershipState.BUSY)
        self.assert_rejected(encode_auth_status, invalid, markers=(marker,))
        self.assert_rejected(decode_auth_status, self.wire_bytes(invalid), markers=(marker,))
        obj = self.wire_fields(self.make_status())
        obj[marker] = marker
        self.assert_rejected(decode_auth_status, json.dumps(obj).encode(), markers=(marker,))
        self.assert_rejected(decode_auth_status, self.wire_bytes(self.make_status(display_name=marker)) + b"!", markers=(marker,))


if __name__ == "__main__":
    unittest.main()
