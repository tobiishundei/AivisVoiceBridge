"""
Twitch Public OAuth認証情報の厳密なJSONスキーマ検証。

JSONの構造、型、値およびフィールド間の整合性を検証する。

ファイル操作、認証状態の遷移、トークンの有効性判定は
このモジュールでは行わない。
"""

import json
import math
import unicodedata

from enum import Enum
from typing import Any, TypeVar

from core.secure_storage import MAX_PRIVATE_FILE_BYTES

from twitch.auth_state import (
    AUTH_STATUS_SCHEMA_VERSION,
    AuthErrorCode,
    AuthState,
    AuthStatus,
    OperationState,
    OwnershipState,
    PersistenceState,
)
from twitch.oauth import TWITCH_SCOPES
from twitch.public_token_storage import (
    TOKEN_AUTH_METHOD,
    TOKEN_SCHEMA_VERSION,
    TOKEN_TYPE,
    DisconnectState,
    RefreshState,
    RejectionReason,
    StoredToken,
    ValidationState,
)


MAX_JSON_NESTING_DEPTH = 16
MAX_SCHEMA_INTEGER = (1 << 63) - 1
MIN_JSON_INTEGER = -(1 << 63)


# StoredTokenスキーマバージョン1の必須フィールド。
# nullableフィールドもキー自体の省略は許可しない。
# データモデルからの自動生成は行わない。
_STORED_TOKEN_FIELDS = frozenset(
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


_EnumT = TypeVar("_EnumT", bound=Enum)


class AuthSchemaError(RuntimeError):
    """
    認証情報のスキーマ検証に関する基底例外。
    """


class AuthSchemaInvalidError(AuthSchemaError):
    """
    認証情報の構造、型または値が不正である。
    """


class AuthSchemaUnsupportedError(AuthSchemaError):
    """
    未対応の認証情報スキーマバージョンである。
    """


def _reject_duplicate_keys(
    pairs: list[tuple[str, Any]],
) -> dict[str, Any]:
    """
    重複キーを含むJSONオブジェクトを拒否する。

    外部から与えられたキー名や値を
    例外メッセージに含めない。
    """

    result: dict[str, Any] = {}

    for key, value in pairs:
        if key in result:
            raise AuthSchemaInvalidError(
                "認証情報のJSONに重複キーがあります。"
            )

        result[key] = value

    return result


def _reject_json_constant(
    _value: str,
) -> Any:
    """
    JSON標準に含まれない数値定数を拒否する。

    NaN、Infinity、-Infinityを許可しない。
    """

    raise AuthSchemaInvalidError(
        "認証情報のJSONに不正な数値定数があります。"
    )


def _parse_json_integer(
    value: str,
) -> int:
    """
    JSON整数を符号付き64bit整数として変換する。

    巨大な整数文字列をint()へ渡す前に拒否し、
    Pythonの整数文字列変換制限に依存しない。
    """

    digits = (
        value[1:]
        if value.startswith("-")
        else value
    )

    if len(digits) > 19:
        raise AuthSchemaInvalidError(
            "認証情報のJSON整数が許容範囲を超えています。"
        )

    result = int(value)

    if not MIN_JSON_INTEGER <= result <= MAX_SCHEMA_INTEGER:
        raise AuthSchemaInvalidError(
            "認証情報のJSON整数が許容範囲を超えています。"
        )

    return result


def _parse_json_float(
    value: str,
) -> float:
    """
    JSONの浮動小数点数を変換する。

    指数表記によって無限大が生成される場合も拒否する。
    """

    result = float(value)

    if not math.isfinite(result):
        raise AuthSchemaInvalidError(
            "認証情報のJSONに有限でない数値があります。"
        )

    return result


def _validate_json_unicode(
    value: Any,
) -> None:
    """
    JSON内の不正なUnicodeサロゲートを拒否する。

    オブジェクトのキーと値、
    配列の全要素を検証する。
    """

    pending = [value]

    while pending:
        current = pending.pop()

        if isinstance(current, str):
            if any(
                0xD800 <= ord(character) <= 0xDFFF
                for character in current
            ):
                raise AuthSchemaInvalidError(
                    "認証情報のJSONに不正なUnicode文字があります。"
                )

        elif isinstance(current, dict):
            pending.extend(current.keys())
            pending.extend(current.values())

        elif isinstance(current, list):
            pending.extend(current)


def _validate_json_nesting(
    text: str,
) -> None:
    """
    JSONのネスト深度が上限を超えていないことを確認する。

    JSON文字列内の括弧はネストとして扱わない。
    エスケープされた引用符も考慮する。

    JSON構文そのものの検証はjson.loads()に委ねる。
    """

    depth = 0
    in_string = False
    escaped = False

    for character in text:
        if in_string:
            if escaped:
                escaped = False

            elif character == "\\":
                escaped = True

            elif character == '"':
                in_string = False

            continue

        if character == '"':
            in_string = True

        elif character in ("{", "["):
            depth += 1

            if depth > MAX_JSON_NESTING_DEPTH:
                raise AuthSchemaInvalidError(
                    "認証情報のJSONのネストが深すぎます。"
                )

        elif character in ("}", "]"):
            depth -= 1

            if depth < 0:
                raise AuthSchemaInvalidError(
                    "認証情報のJSON構造が不正です。"
                )


def _decode_json_object(
    data: bytes,
) -> dict[str, Any]:
    """
    UTF-8のJSONデータを厳密にデコードする。

    不正な文字コード、JSON構文、重複キー、
    非標準数値定数、有限でない数値、
    不正なUnicodeおよび過度に深いネストを拒否する。

    ルート要素はJSONオブジェクトのみを許可する。
    """

    if type(data) is not bytes:
        raise AuthSchemaInvalidError(
            "認証情報のJSONデータ形式が不正です。"
        )

    if not data:
        raise AuthSchemaInvalidError(
            "認証情報のJSONデータが空です。"
        )

    if len(data) > MAX_PRIVATE_FILE_BYTES:
        raise AuthSchemaInvalidError(
            "認証情報のJSONサイズが上限を超えています。"
        )

    if data.startswith(b"\xef\xbb\xbf"):
        raise AuthSchemaInvalidError(
            "認証情報のJSONにUTF-8 BOMは使用できません。"
        )

    try:
        text = data.decode(
            "utf-8",
            errors="strict",
        )

    except UnicodeDecodeError:
        pass

    else:
        _validate_json_nesting(text)

        try:
            result = json.loads(
                text,
                object_pairs_hook=_reject_duplicate_keys,
                parse_constant=_reject_json_constant,
                parse_float=_parse_json_float,
                parse_int=_parse_json_integer,
            )

        except (
            ValueError,
            RecursionError,
        ):
            pass

        else:
            if type(result) is not dict:
                raise AuthSchemaInvalidError(
                    "認証情報のJSONルート要素が不正です。"
                )

            _validate_json_unicode(result)

            return result

    raise AuthSchemaInvalidError(
        "認証情報のJSONをデコードできません。"
    )


def _consume_json_size_budget(
    remaining: int,
    amount: int,
) -> int:
    """
    JSON出力サイズの事前検証用予算を消費する。

    出力サイズの下限が上限を超えた時点で拒否する。
    """

    if amount > remaining:
        raise AuthSchemaInvalidError(
            "認証情報のJSONサイズが上限を超えています。"
        )

    return remaining - amount


def _validate_json_encode_value(
    value: Any,
    depth: int = 0,
    active: set[int] | None = None,
    remaining: int = MAX_PRIVATE_FILE_BYTES,
) -> int:
    """
    JSONエンコード前のデータを厳密に検証する。

    型、Unicode、数値、循環参照、
    ネスト深度および出力サイズの下限を検証する。

    検証後の残りサイズ予算を返す。
    """

    if active is None:
        active = set()

    value_type = type(value)

    if value_type is str:
        remaining = _consume_json_size_budget(
            remaining,
            len(value) + 2,
        )

        _validate_json_unicode(value)

        return remaining

    if value is None:
        return _consume_json_size_budget(
            remaining,
            4,
        )

    if value_type is bool:
        return _consume_json_size_budget(
            remaining,
            4 if value else 5,
        )

    if value_type is int:
        if not MIN_JSON_INTEGER <= value <= MAX_SCHEMA_INTEGER:
            raise AuthSchemaInvalidError(
                "認証情報のJSON整数が許容範囲を超えています。"
            )

        return _consume_json_size_budget(
            remaining,
            len(str(value)),
        )

    if value_type is float:
        if not math.isfinite(value):
            raise AuthSchemaInvalidError(
                "認証情報のJSONに有限でない数値があります。"
            )

        return _consume_json_size_budget(
            remaining,
            len(repr(value)),
        )

    if value_type not in (dict, list):
        raise AuthSchemaInvalidError(
            "認証情報のJSONに未対応のデータ型があります。"
        )

    depth += 1

    if depth > MAX_JSON_NESTING_DEPTH:
        raise AuthSchemaInvalidError(
            "認証情報のJSONのネストが深すぎます。"
        )

    object_id = id(value)

    if object_id in active:
        raise AuthSchemaInvalidError(
            "認証情報のJSONに循環参照があります。"
        )

    # オブジェクトまたは配列の開始・終了記号。
    remaining = _consume_json_size_budget(
        remaining,
        2,
    )

    # 要素間の区切り文字。
    remaining = _consume_json_size_budget(
        remaining,
        max(0, len(value) - 1),
    )

    active.add(object_id)

    try:
        if value_type is dict:
            for key, item in value.items():
                if type(key) is not str:
                    raise AuthSchemaInvalidError(
                        "認証情報のJSONキーの型が不正です。"
                    )

                # キーの文字数、引用符、コロン。
                remaining = _consume_json_size_budget(
                    remaining,
                    len(key) + 3,
                )

                _validate_json_unicode(key)

                remaining = _validate_json_encode_value(
                    item,
                    depth,
                    active,
                    remaining,
                )

        else:
            for item in value:
                remaining = _validate_json_encode_value(
                    item,
                    depth,
                    active,
                    remaining,
                )

    finally:
        active.remove(object_id)

    return remaining


def _encode_json_object(
    data: dict[str, Any],
) -> bytes:
    """
    JSONオブジェクトを厳密にエンコードする。

    UTF-8、2スペースのインデント、
    末尾改行1つの形式で出力する。

    事前検証と逐次エンコードによって、
    過度なリソース消費を抑制する。
    """

    if type(data) is not dict:
        raise AuthSchemaInvalidError(
            "認証情報のJSONルート要素が不正です。"
        )

    # 末尾改行1バイト分をあらかじめ確保する。
    _validate_json_encode_value(
        data,
        remaining=MAX_PRIVATE_FILE_BYTES - 1,
    )

    encoder = json.JSONEncoder(
        ensure_ascii=False,
        indent=2,
        allow_nan=False,
        check_circular=True,
        sort_keys=False,
    )

    result = bytearray()

    try:
        for chunk in encoder.iterencode(data):
            encoded = chunk.encode(
                "utf-8",
                errors="strict",
            )

            if (
                len(result) + len(encoded)
                > MAX_PRIVATE_FILE_BYTES - 1
            ):
                raise AuthSchemaInvalidError(
                    "認証情報のJSONサイズが上限を超えています。"
                )

            result.extend(encoded)

        result.extend(b"\n")

    except (
        TypeError,
        ValueError,
        OverflowError,
        RecursionError,
    ):
        pass

    else:
        return bytes(result)

    raise AuthSchemaInvalidError(
        "認証情報のJSONをエンコードできません。"
    )


def _require_string(
    value: Any,
    *,
    allow_whitespace: bool = False,
) -> str:
    """
    認証情報の文字列フィールドを厳密に検証する。

    空文字列、空白のみの文字列、制御文字、
    不正なUnicodeおよび不正な型を拒否する。

    allow_whitespaceがFalseの場合は、
    文字列内のすべての空白文字を拒否する。

    入力値の正規化や自動修正は行わない。
    """

    if type(value) is not str:
        raise AuthSchemaInvalidError(
            "認証情報の文字列フィールドの型が不正です。"
        )

    if not value or not value.strip():
        raise AuthSchemaInvalidError(
            "認証情報の文字列フィールドが空です。"
        )

    _validate_json_unicode(value)

    for character in value:
        if unicodedata.category(character) == "Cc":
            raise AuthSchemaInvalidError(
                "認証情報の文字列に制御文字があります。"
            )

        if (
            not allow_whitespace
            and character.isspace()
        ):
            raise AuthSchemaInvalidError(
                "認証情報の文字列に空白文字があります。"
            )

    return value


def _require_optional_string(
    value: Any,
    *,
    allow_whitespace: bool = False,
) -> str | None:
    """
    nullを許容する文字列フィールドを検証する。

    None以外の値には通常の文字列検証を適用する。
    """

    if value is None:
        return None

    return _require_string(
        value,
        allow_whitespace=allow_whitespace,
    )


def _require_integer(
    value: Any,
    *,
    minimum: int = 0,
) -> int:
    """
    認証情報の整数フィールドを厳密に検証する。

    boolean、浮動小数点数、文字列などからの
    暗黙的な型変換は行わない。

    指定された最小値以上、
    符号付き64bit整数の最大値以下を許容する。
    """

    if type(value) is not int:
        raise AuthSchemaInvalidError(
            "認証情報の整数フィールドの型が不正です。"
        )

    if value < minimum:
        raise AuthSchemaInvalidError(
            "認証情報の整数フィールドが最小値未満です。"
        )

    if value > MAX_SCHEMA_INTEGER:
        raise AuthSchemaInvalidError(
            "認証情報の整数フィールドが最大値を超えています。"
        )

    return value


def _require_optional_integer(
    value: Any,
    *,
    minimum: int = 0,
) -> int | None:
    """
    nullを許容する整数フィールドを検証する。

    None以外の値には通常の整数検証を適用する。
    """

    if value is None:
        return None

    return _require_integer(
        value,
        minimum=minimum,
    )


def _require_boolean(
    value: Any,
) -> bool:
    """
    認証情報のbooleanフィールドを厳密に検証する。

    TrueとFalseのみを許容する。
    整数や文字列からの暗黙的な変換は行わない。
    """

    if type(value) is not bool:
        raise AuthSchemaInvalidError(
            "認証情報のbooleanフィールドの型が不正です。"
        )

    return value


def _require_enum(
    value: Any,
    enum_type: type[_EnumT],
) -> _EnumT:
    """
    JSON文字列を指定されたEnumの値として検証する。

    定義済みの値との完全一致のみを許容する。
    大文字・小文字の変換や空白の除去は行わない。

    不正な入力値を例外メッセージに含めない。
    """

    value = _require_string(value)

    for member in enum_type:
        if (
            type(member.value) is str
            and member.value == value
        ):
            return member

    raise AuthSchemaInvalidError(
        "認証情報のEnumフィールドの値が不正です。"
    )


def _require_optional_enum(
    value: Any,
    enum_type: type[_EnumT],
) -> _EnumT | None:
    """
    nullを許容するEnumフィールドを検証する。

    None以外の値には通常のEnum検証を適用する。
    """

    if value is None:
        return None

    return _require_enum(
        value,
        enum_type,
    )


def _require_array(
    value: Any,
) -> list[Any]:
    """
    JSON配列の型を厳密に検証する。

    listのみを許容し、tupleや文字列などからの
    暗黙的な変換は行わない。

    配列の内容や順序は変更しない。
    """

    if type(value) is not list:
        raise AuthSchemaInvalidError(
            "認証情報の配列フィールドの型が不正です。"
        )

    return value


def _require_string_array(
    value: Any,
) -> tuple[str, ...]:
    """
    JSON文字列配列を厳密に検証する。

    各要素に通常の文字列検証を適用する。
    空配列、重複要素および未知の文字列を許容する。

    要素の順序を保持したtupleを返す。
    入力配列は変更しない。
    """

    items = _require_array(value)

    return tuple(
        _require_string(item)
        for item in items
    )


def _require_exact_fields(
    value: Any,
    expected_fields: frozenset[str],
) -> dict[str, Any]:
    """
    JSONオブジェクトのフィールド構成を検証する。

    必須フィールドの欠落および
    未知のフィールドの存在を拒否する。

    フィールドの順序は問わない。
    入力されたキー名を例外メッセージに含めない。
    """

    if type(value) is not dict:
        raise AuthSchemaInvalidError(
            "認証情報のオブジェクト形式が不正です。"
        )

    if any(
        type(key) is not str
        for key in value
    ):
        raise AuthSchemaInvalidError(
            "認証情報のフィールド名の型が不正です。"
        )

    actual_fields = value.keys()

    if expected_fields - actual_fields:
        raise AuthSchemaInvalidError(
            "認証情報に必須フィールドがありません。"
        )

    if actual_fields - expected_fields:
        raise AuthSchemaInvalidError(
            "認証情報に未知のフィールドがあります。"
        )

    return value


def _require_schema_version(
    value: Any,
    *,
    supported_version: int,
) -> int:
    """
    認証情報のスキーマバージョンを検証する。

    不正な型または範囲の値と、
    未対応のスキーマバージョンを区別する。
    """

    version = _require_integer(
        value,
        minimum=1,
    )

    if version != supported_version:
        raise AuthSchemaUnsupportedError(
            "認証情報のスキーマバージョンに対応していません。"
        )

    return version


def _require_stored_token_schema_version(
    value: Any,
) -> int:
    """
    StoredTokenのスキーマバージョンを検証する。

    現在対応している保存スキーマのみを許容する。
    """

    return _require_schema_version(
        value,
        supported_version=TOKEN_SCHEMA_VERSION,
    )


def _require_stored_token_auth_method(
    value: Any,
) -> str:
    """
    StoredTokenの認証方式を検証する。

    定義済みの認証方式との完全一致のみを許容する。
    入力値の正規化や暗黙的な型変換は行わない。
    """

    value = _require_string(value)

    if value != TOKEN_AUTH_METHOD:
        raise AuthSchemaInvalidError(
            "保存されたトークンの認証方式が不正です。"
        )

    return value


def _require_stored_token_type(
    value: Any,
) -> str:
    """
    StoredTokenのトークン種別を検証する。

    定義済みのトークン種別との完全一致のみを許容する。
    入力値の正規化や暗黙的な型変換は行わない。
    """

    value = _require_string(value)

    if value != TOKEN_TYPE:
        raise AuthSchemaInvalidError(
            "保存されたトークンの種別が不正です。"
        )

    return value


def _validate_stored_token_json_fields(
    data: Any,
) -> dict[str, Any]:
    """
    StoredTokenのJSONフィールドを厳密に検証する。

    JSONオブジェクトの基本構造を確認した後、
    スキーマバージョン、必須フィールド、
    各フィールドの型および値を検証する。

    JSON配列はtupleへ、Enumの文字列値は対応する
    Enumインスタンスへ変換する。

    フィールド間の整合性検証、認証状態の判定、
    StoredTokenインスタンスの生成は行わない。
    """

    if type(data) is not dict:
        raise AuthSchemaInvalidError(
            "認証情報のオブジェクト形式が不正です。"
        )

    if any(
        type(key) is not str
        for key in data
    ):
        raise AuthSchemaInvalidError(
            "認証情報のフィールド名の型が不正です。"
        )

    if "schema_version" not in data:
        raise AuthSchemaInvalidError(
            "認証情報に必須フィールドがありません。"
        )

    schema_version = _require_stored_token_schema_version(
        data["schema_version"]
    )

    data = _require_exact_fields(
        data,
        _STORED_TOKEN_FIELDS,
    )

    return {
        "schema_version": schema_version,
        "auth_method": _require_stored_token_auth_method(
            data["auth_method"]
        ),
        "client_id": _require_string(
            data["client_id"]
        ),
        "generation": _require_integer(
            data["generation"],
            minimum=1,
        ),
        "expected_user_id": _require_optional_string(
            data["expected_user_id"]
        ),
        "user_id": _require_optional_string(
            data["user_id"]
        ),
        "login": _require_optional_string(
            data["login"]
        ),
        "access_token": _require_string(
            data["access_token"]
        ),
        "refresh_token": _require_string(
            data["refresh_token"]
        ),
        "token_type": _require_stored_token_type(
            data["token_type"]
        ),
        "scopes": _require_string_array(
            data["scopes"]
        ),
        "issued_at": _require_integer(
            data["issued_at"]
        ),
        "expires_at": _require_integer(
            data["expires_at"]
        ),
        "validated_at": _require_optional_integer(
            data["validated_at"]
        ),
        "updated_at": _require_integer(
            data["updated_at"]
        ),
        "validation_state": _require_enum(
            data["validation_state"],
            ValidationState,
        ),
        "refresh_state": _require_enum(
            data["refresh_state"],
            RefreshState,
        ),
        "disconnect_state": _require_enum(
            data["disconnect_state"],
            DisconnectState,
        ),
        "rejection_reason": _require_optional_enum(
            data["rejection_reason"],
            RejectionReason,
        ),
    }


def _require_model_enum(
    value: Any,
    enum_type: type[_EnumT],
) -> _EnumT:
    """
    PythonモデルのEnumフィールドを厳密に検証する。

    指定されたEnum型との完全一致、および
    正式に定義されたEnumメンバーとの同一性を要求する。

    文字列や他のEnum型からの暗黙的な変換は行わない。
    """

    if type(value) is not enum_type:
        raise AuthSchemaInvalidError(
            "認証情報のモデルのEnumフィールドの型が不正です。"
        )

    if not any(
        value is member
        for member in enum_type
    ):
        raise AuthSchemaInvalidError(
            "認証情報のモデルのEnumフィールドの値が不正です。"
        )

    return value


def _require_model_optional_enum(
    value: Any,
    enum_type: type[_EnumT],
) -> _EnumT | None:
    """
    nullableなPythonモデルのEnumフィールドを検証する。
    """

    if value is None:
        return None

    return _require_model_enum(
        value,
        enum_type,
    )


def _validate_stored_token_model_fields(
    token: Any,
) -> dict[str, Any]:
    """
    StoredTokenモデルの全フィールドを厳密に検証する。

    StoredToken本体、各フィールドの型および値を
    検証し、検証済みの辞書を返す。

    JSON形式への変換、フィールド間の整合性検証、
    認証状態の判定は行わない。
    """

    if type(token) is not StoredToken:
        raise AuthSchemaInvalidError(
            "保存されたトークンのモデルの型が不正です。"
        )

    if not all(
        hasattr(token, field)
        for field in _STORED_TOKEN_FIELDS
    ):
        raise AuthSchemaInvalidError(
            "保存されたトークンのモデルに必須フィールドがありません。"
        )

    schema_version = _require_stored_token_schema_version(
        token.schema_version
    )

    if type(token.scopes) is not tuple:
        raise AuthSchemaInvalidError(
            "保存されたトークンのスコープの型が不正です。"
        )

    return {
        "schema_version": schema_version,
        "auth_method": _require_stored_token_auth_method(
            token.auth_method
        ),
        "client_id": _require_string(
            token.client_id
        ),
        "generation": _require_integer(
            token.generation,
            minimum=1,
        ),
        "expected_user_id": _require_optional_string(
            token.expected_user_id
        ),
        "user_id": _require_optional_string(
            token.user_id
        ),
        "login": _require_optional_string(
            token.login
        ),
        "access_token": _require_string(
            token.access_token
        ),
        "refresh_token": _require_string(
            token.refresh_token
        ),
        "token_type": _require_stored_token_type(
            token.token_type
        ),
        "scopes": tuple(
            _require_string(scope)
            for scope in token.scopes
        ),
        "issued_at": _require_integer(
            token.issued_at
        ),
        "expires_at": _require_integer(
            token.expires_at
        ),
        "validated_at": _require_optional_integer(
            token.validated_at
        ),
        "updated_at": _require_integer(
            token.updated_at
        ),
        "validation_state": _require_model_enum(
            token.validation_state,
            ValidationState,
        ),
        "refresh_state": _require_model_enum(
            token.refresh_state,
            RefreshState,
        ),
        "disconnect_state": _require_model_enum(
            token.disconnect_state,
            DisconnectState,
        ),
        "rejection_reason": _require_model_optional_enum(
            token.rejection_reason,
            RejectionReason,
        ),
    }


def _validate_stored_token_timestamps(
    data: dict[str, Any],
) -> None:
    """
    StoredTokenのタイムスタンプ間の整合性を検証する。

    基本フィールド検証済みの辞書を受け取り、
    expires_atがissued_atより後であることを要求する。

    現在時刻との比較や、validated_atおよび
    updated_atとの大小関係の検証は行わない。

    入力辞書の変更は行わない。
    """

    if data["expires_at"] <= data["issued_at"]:
        raise AuthSchemaInvalidError(
            "保存されたトークンの有効期限が発行時刻より後ではありません。"
        )


def _validate_stored_token_pending(
    data: dict[str, Any],
) -> None:
    """
    PENDING状態のStoredTokenの整合性を検証する。

    基本フィールド検証済みで、validation_stateが
    PENDINGである辞書を受け取る。

    未検証のトークンには、検証済みユーザー情報、
    検証済みスコープ、検証時刻および拒否理由が
    設定されていないことを要求する。

    expected_user_idは、初回認証とトークン更新の
    両方に対応するため、Noneまたは文字列を許容する。

    認証状態の遷移判定、タイムスタンプ間の検証、
    入力辞書の変更は行わない。
    """

    if data["user_id"] is not None:
        raise AuthSchemaInvalidError(
            "未検証のトークンにユーザーIDが設定されています。"
        )

    if data["login"] is not None:
        raise AuthSchemaInvalidError(
            "未検証のトークンにログイン名が設定されています。"
        )

    if data["scopes"]:
        raise AuthSchemaInvalidError(
            "未検証のトークンにスコープが設定されています。"
        )

    if data["validated_at"] is not None:
        raise AuthSchemaInvalidError(
            "未検証のトークンに検証時刻が設定されています。"
        )

    if data["rejection_reason"] is not None:
        raise AuthSchemaInvalidError(
            "未検証のトークンに拒否理由が設定されています。"
        )


def _validate_stored_token_verified(
    data: dict[str, Any],
) -> None:
    """
    StoredTokenのVERIFIED状態における整合性を検証する。

    基本フィールド検証済みの辞書を受け取り、
    検証済みトークンとして必要な情報が
    正しく保持されていることを確認する。

    必須スコープ以外の追加スコープ、
    スコープの順序および重複は制限しない。

    現在の認証の有効性、状態遷移の可否、
    タイムスタンプ間の整合性は判定しない。

    入力辞書の変更は行わない。
    """

    if data["expected_user_id"] is None:
        raise AuthSchemaInvalidError(
            "VERIFIED状態のトークンに期待ユーザーIDがありません。"
        )

    if data["user_id"] is None:
        raise AuthSchemaInvalidError(
            "VERIFIED状態のトークンにユーザーIDがありません。"
        )

    if data["login"] is None:
        raise AuthSchemaInvalidError(
            "VERIFIED状態のトークンにログイン名がありません。"
        )

    if data["expected_user_id"] != data["user_id"]:
        raise AuthSchemaInvalidError(
            "VERIFIED状態のトークンのユーザーIDが一致しません。"
        )

    if not all(
        scope in data["scopes"]
        for scope in TWITCH_SCOPES
    ):
        raise AuthSchemaInvalidError(
            "VERIFIED状態のトークンに必須スコープがありません。"
        )

    if data["validated_at"] is None:
        raise AuthSchemaInvalidError(
            "VERIFIED状態のトークンに検証時刻がありません。"
        )

    if data["rejection_reason"] is not None:
        raise AuthSchemaInvalidError(
            "VERIFIED状態のトークンに拒否理由が設定されています。"
        )


def _validate_stored_token_rejected(
    data: dict[str, Any],
) -> None:
    """
    StoredTokenのREJECTED状態における整合性を検証する。

    基本フィールド検証済みの辞書を受け取り、
    拒否されたトークンに拒否理由が
    設定されていることを要求する。

    拒否理由に応じたユーザー情報、スコープ、
    検証時刻などへの追加制約は設けない。

    現在の認証の有効性、状態遷移の可否、
    タイムスタンプ間の整合性は判定しない。

    入力辞書の変更は行わない。
    """

    if data["rejection_reason"] is None:
        raise AuthSchemaInvalidError(
            "REJECTED状態のトークンに拒否理由がありません。"
        )


def _validate_stored_token_consistency(
    data: dict[str, Any],
) -> None:
    """
    StoredTokenのフィールド間の整合性を検証する。

    基本フィールド検証済みの辞書を受け取り、
    最初にタイムスタンプ間の整合性を検証する。

    続いてvalidation_stateに対応する
    専用整合性検証関数を呼び出す。

    想定外の認証状態は拒否する。

    現在の認証の有効性、状態遷移の可否、
    トークンの利用可否は判定しない。

    入力辞書の変更は行わない。
    """

    _validate_stored_token_timestamps(data)

    validation_state = data["validation_state"]

    if validation_state is ValidationState.PENDING:
        _validate_stored_token_pending(data)

    elif validation_state is ValidationState.VERIFIED:
        _validate_stored_token_verified(data)

    elif validation_state is ValidationState.REJECTED:
        _validate_stored_token_rejected(data)

    else:
        raise AuthSchemaInvalidError(
            "保存されたトークンの認証状態が不正です。"
        )


def decode_stored_token(
    data: bytes,
) -> StoredToken:
    """
    保存用UTF-8 JSONを厳密に検証し、StoredTokenを生成する。

    ファイル操作、認証状態の遷移、現在の有効性の判定は行わない。
    """

    fields = _validate_stored_token_json_fields(
        _decode_json_object(data)
    )
    _validate_stored_token_consistency(fields)

    return StoredToken(**fields)


def encode_stored_token(
    token: StoredToken,
) -> bytes:
    """
    StoredTokenを厳密に検証し、保存用UTF-8 JSONへ変換する。

    入力の変更や認証情報のログ出力は行わない。
    返り値には保存に必要な機密情報が含まれる。
    """

    fields = _validate_stored_token_model_fields(token)
    _validate_stored_token_consistency(fields)

    fields["scopes"] = list(fields["scopes"])
    fields["validation_state"] = fields["validation_state"].value
    fields["refresh_state"] = fields["refresh_state"].value
    fields["disconnect_state"] = fields["disconnect_state"].value

    if fields["rejection_reason"] is not None:
        fields["rejection_reason"] = fields["rejection_reason"].value

    return _encode_json_object(fields)


# AuthStatusスキーマバージョン1の必須フィールド。
# nullableフィールドもキー自体の省略は許可しない。
_AUTH_STATUS_FIELDS = frozenset(
    {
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
    }
)


def _validate_auth_status_fields(
    data: dict[str, Any],
    *,
    model: bool,
) -> dict[str, Any]:
    """
    AuthStatusのJSON・モデル経路に共通するフィールド検証。

    Enumだけは経路ごとの厳密な型検証を使用する。
    入力の変更、フィールド間の整合性検証は行わない。
    """

    schema_version = _require_schema_version(
        data["schema_version"],
        supported_version=AUTH_STATUS_SCHEMA_VERSION,
    )
    data = _require_exact_fields(data, _AUTH_STATUS_FIELDS)
    require_enum = _require_model_enum if model else _require_enum
    require_optional_enum = (
        _require_model_optional_enum if model else _require_optional_enum
    )

    return {
        "schema_version": schema_version,
        "state": require_enum(data["state"], AuthState),
        "operation_state": require_enum(
            data["operation_state"], OperationState,
        ),
        "persistence_state": require_enum(
            data["persistence_state"], PersistenceState,
        ),
        "ownership_state": require_enum(
            data["ownership_state"], OwnershipState,
        ),
        "authenticated": _require_boolean(data["authenticated"]),
        "user_id": _require_optional_string(data["user_id"]),
        "login": _require_optional_string(data["login"]),
        "display_name": _require_optional_string(
            data["display_name"], allow_whitespace=True,
        ),
        "generation": _require_optional_integer(
            data["generation"], minimum=1,
        ),
        "validated_at": _require_optional_integer(data["validated_at"]),
        "expires_at": _require_optional_integer(data["expires_at"]),
        "updated_at": _require_integer(data["updated_at"]),
        "persistence_pending": _require_boolean(data["persistence_pending"]),
        "reauthentication_required": _require_boolean(
            data["reauthentication_required"],
        ),
        "error_code": require_optional_enum(data["error_code"], AuthErrorCode),
    }


def _validate_auth_status_json_fields(data: Any) -> dict[str, Any]:
    """
    AuthStatusのJSONオブジェクトを厳密に検証する。

    StoredTokenと同じ順序で基本構造、バージョン、必須キー、
    各フィールドを検証する。Enum文字列はEnumへ変換する。
    """

    if type(data) is not dict:
        raise AuthSchemaInvalidError(
            "認証情報のオブジェクト形式が不正です。"
        )

    if any(type(key) is not str for key in data):
        raise AuthSchemaInvalidError(
            "認証情報のフィールド名の型が不正です。"
        )

    if "schema_version" not in data:
        raise AuthSchemaInvalidError(
            "認証情報に必須フィールドがありません。"
        )

    return _validate_auth_status_fields(data, model=False)


def _validate_auth_status_model_fields(status: Any) -> dict[str, Any]:
    """
    AuthStatusモデル本体と全フィールドを厳密に検証する。

    サブクラスや未初期化モデル、欠落属性を拒否する。
    入力は変更せず、検証済みの新しい辞書を返す。
    """

    if type(status) is not AuthStatus:
        raise AuthSchemaInvalidError(
            "認証状態のモデルの型が不正です。"
        )

    if not all(hasattr(status, field) for field in _AUTH_STATUS_FIELDS):
        raise AuthSchemaInvalidError(
            "認証状態のモデルに必須フィールドがありません。"
        )

    data = {field: getattr(status, field) for field in _AUTH_STATUS_FIELDS}
    return _validate_auth_status_fields(data, model=True)


def _validate_auth_status_consistency(data: dict[str, Any]) -> None:
    """
    検証済みフィールドの通知状態としての整合性を確認する。

    保存待ちだけで認証可否を決定しない。
    時刻の比較、現在のトークンの有効性、プロセスの生存、
    利用中の世代の決定はTokenManagerなどの責務とする。
    """

    state = data["state"]
    authenticated = data["authenticated"]
    persistence = data["persistence_state"]
    pending = data["persistence_pending"]
    reauthentication = data["reauthentication_required"]

    if (
        (state is AuthState.AUTHENTICATED and not authenticated)
        or (
            authenticated
            and state is not AuthState.AUTHENTICATED
            and state is not AuthState.DEGRADED
        )
    ):
        raise AuthSchemaInvalidError(
            "認証状態と認証可否が一致しません。"
        )

    if authenticated:
        if data["ownership_state"] is not OwnershipState.OWNED:
            raise AuthSchemaInvalidError(
                "認証済みの状態で所有権が取得されていません。"
            )
        if any(
            data[field] is None
            for field in (
                "user_id", "login", "generation", "validated_at", "expires_at",
            )
        ):
            raise AuthSchemaInvalidError(
                "認証済みの状態に必要な情報がありません。"
            )

    if (
        (state is AuthState.REAUTHENTICATION_REQUIRED and not reauthentication)
        or (authenticated and reauthentication)
    ):
        raise AuthSchemaInvalidError(
            "認証状態と再認証の必要性が一致しません。"
        )

    if authenticated and data["operation_state"] is OperationState.STOPPED:
        raise AuthSchemaInvalidError(
            "停止済みの状態を認証済みとして通知できません。"
        )

    if (
        (
            persistence in (PersistenceState.NOT_APPLICABLE, PersistenceState.SYNCED)
            and pending
        )
        or (
            persistence in (PersistenceState.PENDING, PersistenceState.UNCERTAIN)
            and not pending
        )
    ):
        raise AuthSchemaInvalidError(
            "永続化状態と保存待ちの状態が一致しません。"
        )


def decode_auth_status(data: bytes) -> AuthStatus:
    """
    保存用UTF-8 JSONを厳密に検証し、AuthStatusを生成する。

    現在の認証可否の判定やファイル操作は行わない。
    """

    fields = _validate_auth_status_json_fields(_decode_json_object(data))
    _validate_auth_status_consistency(fields)
    return AuthStatus(**fields)


def encode_auth_status(status: AuthStatus) -> bytes:
    """
    AuthStatusを厳密に検証し、保存用UTF-8 JSONへ変換する。

    入力を変更せず、定義済みの通知フィールドだけを出力する。
    許可された文字列への機密情報の代入防止は呼び出し元の責務。
    """

    fields = _validate_auth_status_model_fields(status)
    _validate_auth_status_consistency(fields)

    for field in ("state", "operation_state", "persistence_state", "ownership_state"):
        fields[field] = fields[field].value
    if fields["error_code"] is not None:
        fields["error_code"] = fields["error_code"].value

    return _encode_json_object(fields)
