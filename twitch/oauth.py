"""
Twitch Publicクライアント向けOAuth認証基盤。

Device Code Grant Flowによるユーザー認証、
トークン検証、更新、失効を担当する。

Client Secretは使用しない。
認証情報の保存、ログ出力、ブラウザ起動、
Web UIの制御は呼び出し元に委ねる。
"""

import asyncio
import time

from dataclasses import dataclass, field
from urllib.parse import urlsplit

from services.alert_service import ALERT_SCOPES

import aiohttp


AUTH_BASE_URL = "https://id.twitch.tv/oauth2"

# Read-only is the default; posting is an explicit additional permission.
TWITCH_SCOPES = (
    "user:read:chat",
)

MUSIC_WRITE_SCOPE = "user:write:chat"

DEVICE_GRANT_TYPE = (
    "urn:ietf:params:oauth:grant-type:device_code"
)

HTTP_TIMEOUT_SECONDS = 30


class TwitchOAuthError(RuntimeError):
    """
    Twitch OAuth関連エラーの基底クラス。
    """


class OAuthCommunicationError(TwitchOAuthError):
    """
    Twitchとの通信に失敗した。
    """


class OAuthResponseError(TwitchOAuthError):
    """
    Twitchから不正または予期しない応答を受信した。
    """


class OAuthAuthorizationDenied(TwitchOAuthError):
    """
    ユーザーが認証を拒否した。
    """


class OAuthDeviceCodeExpired(TwitchOAuthError):
    """
    Device Codeの有効期限が切れた。
    """


class OAuthInvalidToken(TwitchOAuthError):
    """
    トークンが無効または失効している。
    """


class OAuthMissingScope(TwitchOAuthError):
    """
    必要なスコープが不足している。
    """


class OAuthClientMismatch(TwitchOAuthError):
    """
    トークンのClient IDが一致しない。
    """


@dataclass(frozen=True, slots=True)
class DeviceAuthorization:
    """
    Device Code認証に必要な情報。
    """

    device_code: str = field(repr=False)
    user_code: str = field(repr=False)
    verification_uri: str = field(repr=False)
    expires_at: float
    interval: int


@dataclass(frozen=True, slots=True)
class OAuthTokens:
    """
    Twitch OAuthトークンの組。
    """

    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    expires_in: int


@dataclass(frozen=True, slots=True)
class TokenValidation:
    """
    Twitchトークンの検証結果。
    """

    client_id: str
    user_id: str
    login: str
    scopes: tuple[str, ...]
    expires_in: int


def _require_string(
    data: dict,
    key: str,
) -> str:
    """
    必須文字列を取得する。
    """

    value = data.get(key)

    if not isinstance(value, str) or not value.strip():
        raise OAuthResponseError(
            f"Twitch OAuth応答の必須項目が不正です: {key}"
        )

    return value


def _require_integer(
    data: dict,
    key: str,
    minimum: int = 0,
) -> int:
    """
    必須整数を取得する。
    """

    value = data.get(key)

    if (
        type(value) is not int
        or value < minimum
    ):
        raise OAuthResponseError(
            f"Twitch OAuth応答の整数項目が不正です: {key}"
        )

    return value


def _validate_verification_uri(
    uri: str,
) -> str:
    """
    Twitch Device Code認証URLの安全性を検証する。

    実証済みのTwitch公式認証ページのみを許可する。
    不正なURLを例外メッセージに含めない。
    """

    error_message = (
        "Twitch認証URLの形式または接続先が不正です。"
    )

    if (
        not isinstance(uri, str)
        or not uri
    ):
        raise OAuthResponseError(
            error_message
        )

    if any(
        character.isspace()
        or ord(character) < 32
        or ord(character) == 127
        or character == "\\"
        for character in uri
    ):
        raise OAuthResponseError(
            error_message
        )

    try:
        parsed = urlsplit(uri)

        valid = (
            parsed.scheme == "https"
            and parsed.hostname == "www.twitch.tv"
            and parsed.port in (None, 443)
            and parsed.netloc.lower() in (
                "www.twitch.tv",
                "www.twitch.tv:443",
            )
            and parsed.username is None
            and parsed.password is None
            and parsed.path == "/activate"
            and "#" not in uri
        )

    except ValueError:
        raise OAuthResponseError(
            error_message
        ) from None

    if not valid:
        raise OAuthResponseError(
            error_message
        )

    return uri


def _parse_tokens(
    data: dict,
) -> OAuthTokens:
    """
    OAuthトークン応答を検証する。
    """

    token_type = _require_string(
        data,
        "token_type",
    )

    if token_type.lower() != "bearer":
        raise OAuthResponseError(
            "未対応のOAuthトークン形式です。"
        )

    return OAuthTokens(
        access_token=_require_string(
            data,
            "access_token",
        ),
        refresh_token=_require_string(
            data,
            "refresh_token",
        ),
        expires_in=_require_integer(
            data,
            "expires_in",
            minimum=1,
        ),
    )


class TwitchOAuthClient:
    """
    Twitch PublicクライアントのOAuth通信を管理する。
    """

    def __init__(
        self,
        client_id: str,
        session: aiohttp.ClientSession,
        *, music_posting: bool = False, alert_notifications: bool = False,
    ):
        if (
            not isinstance(client_id, str)
            or not client_id.strip()
        ):
            raise ValueError(
                "Twitch Client IDが設定されていません。"
            )

        self.client_id = client_id.strip()
        self.session = session
        self.requested_scopes = (TWITCH_SCOPES + ((MUSIC_WRITE_SCOPE,) if music_posting is True else ())
                                 + (ALERT_SCOPES if alert_notifications is True else ()))

        self.timeout = aiohttp.ClientTimeout(
            total=HTTP_TIMEOUT_SECONDS,
        )

    async def _request(
        self,
        method: str,
        endpoint: str,
        *,
        data: dict | None = None,
        headers: dict | None = None,
        expect_json: bool = True,
    ) -> tuple[int, dict]:
        """
        Twitch OAuthエンドポイントへリクエストする。

        認証情報や応答本文を例外メッセージに含めない。
        リダイレクトは許可しない。
        """

        url = f"{AUTH_BASE_URL}/{endpoint}"

        try:
            async with self.session.request(
                method,
                url,
                data=data,
                headers=headers,
                timeout=self.timeout,
                allow_redirects=False,
            ) as response:
                status = response.status

                if not expect_json:
                    return status, {}

                try:
                    result = await response.json()

                except (
                    ValueError,
                    UnicodeError,
                    aiohttp.ContentTypeError,
                ):
                    raise OAuthResponseError(
                        "Twitch OAuth応答を解析できません。"
                        f" HTTP {status}"
                    ) from None

                if not isinstance(result, dict):
                    raise OAuthResponseError(
                        "Twitch OAuth応答の形式が不正です。"
                    )

                return status, result

        except (
            aiohttp.ClientError,
            asyncio.TimeoutError,
        ):
            raise OAuthCommunicationError(
                "Twitch OAuthサーバーとの通信に失敗しました。"
            ) from None

    async def request_device_code(
        self,
    ) -> DeviceAuthorization:
        """
        Device Code認証を開始する。
        """

        status, result = await self._request(
            "POST",
            "device",
            data={
                "client_id": self.client_id,
                "scopes": " ".join(self.requested_scopes),
            },
        )

        if status != 200:
            raise OAuthResponseError(
                "Device Codeの取得に失敗しました。"
                f" HTTP {status}"
            )

        expires_in = _require_integer(
            result,
            "expires_in",
            minimum=1,
        )

        verification_uri = _validate_verification_uri(
            _require_string(
                result,
                "verification_uri",
            )
        )

        return DeviceAuthorization(
            device_code=_require_string(
                result,
                "device_code",
            ),
            user_code=_require_string(
                result,
                "user_code",
            ),
            verification_uri=verification_uri,
            expires_at=time.monotonic() + expires_in,
            interval=_require_integer(
                result,
                "interval",
                minimum=1,
            ),
        )

    async def wait_for_authorization(
        self,
        authorization: DeviceAuthorization,
    ) -> OAuthTokens:
        """
        ユーザーの認証完了を待機する。

        Twitchが指定したポーリング間隔と
        Device Codeの有効期限を遵守する。

        HTTP通信中も残り有効時間を超えないようにする。
        """

        interval = authorization.interval

        while True:
            remaining = (
                authorization.expires_at
                - time.monotonic()
            )

            if remaining <= 0:
                raise OAuthDeviceCodeExpired(
                    "Twitch認証の有効期限が切れました。"
                )

            await asyncio.sleep(
                min(interval, remaining)
            )

            remaining = (
                authorization.expires_at
                - time.monotonic()
            )

            if remaining <= 0:
                raise OAuthDeviceCodeExpired(
                    "Twitch認証の有効期限が切れました。"
                )

            try:
                async with asyncio.timeout(remaining):
                    status, result = await self._request(
                        "POST",
                        "token",
                        data={
                            "client_id": self.client_id,
                            "scopes": " ".join(self.requested_scopes),
                            "device_code": authorization.device_code,
                            "grant_type": DEVICE_GRANT_TYPE,
                        },
                    )

            except TimeoutError:
                raise OAuthDeviceCodeExpired(
                    "Twitch認証の有効期限が切れました。"
                ) from None

            if status == 200:
                return _parse_tokens(result)

            error = result.get(
                "message",
                result.get("error", ""),
            )

            if status == 400:
                if error == "authorization_pending":
                    continue

                if error == "slow_down":
                    interval += 5
                    continue

                if error == "access_denied":
                    raise OAuthAuthorizationDenied(
                        "Twitch認証が拒否されました。"
                    )

                if error in (
                    "expired_token",
                    "invalid_device_code",
                ):
                    raise OAuthDeviceCodeExpired(
                        "Twitch認証コードが無効または期限切れです。"
                    )

            raise OAuthResponseError(
                "Twitch認証に失敗しました。"
                f" HTTP {status}"
            )

    async def validate_token(
        self,
        access_token: str,
    ) -> TokenValidation:
        """
        Access Tokenの有効性を検証する。

        Client ID、ユーザー情報、
        必要なスコープを確認する。
        """

        status, result = await self._request(
            "GET",
            "validate",
            headers={
                "Authorization": f"OAuth {access_token}",
            },
        )

        if status == 401:
            raise OAuthInvalidToken(
                "Twitch Access Tokenが無効です。"
            )

        if status != 200:
            raise OAuthResponseError(
                "Twitchトークンの検証に失敗しました。"
                f" HTTP {status}"
            )

        client_id = _require_string(
            result,
            "client_id",
        )

        if client_id != self.client_id:
            raise OAuthClientMismatch(
                "TwitchトークンのClient IDが一致しません。"
            )

        scopes = result.get("scopes")

        if (
            not isinstance(scopes, list)
            or not all(
                isinstance(scope, str)
                for scope in scopes
            )
        ):
            raise OAuthResponseError(
                "Twitchトークンのスコープ情報が不正です。"
            )

        if not set(TWITCH_SCOPES).issubset(scopes):
            raise OAuthMissingScope(
                "Twitch認証に必要な権限が不足しています。"
            )

        return TokenValidation(
            client_id=client_id,
            user_id=_require_string(
                result,
                "user_id",
            ),
            login=_require_string(
                result,
                "login",
            ),
            scopes=tuple(scopes),
            expires_in=_require_integer(
                result,
                "expires_in",
            ),
        )

    async def refresh_token(
        self,
        refresh_token: str,
    ) -> OAuthTokens:
        """
        Client Secretを使用せずトークンを更新する。

        Refresh Tokenのローテーションを考慮し、
        このメソッド内では自動再試行を行わない。
        """

        status, result = await self._request(
            "POST",
            "token",
            data={
                "client_id": self.client_id,
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
            },
        )

        if status in (400, 401):
            error = result.get(
                "message",
                result.get("error", ""),
            )

            if error in (
                "invalid_grant",
                "Invalid refresh token",
                "invalid refresh token",
            ):
                raise OAuthInvalidToken(
                    "Twitch Refresh Tokenが無効です。"
                )

        if status != 200:
            raise OAuthResponseError(
                "Twitchトークンの更新に失敗しました。"
                f" HTTP {status}"
            )

        return _parse_tokens(result)

    async def revoke_token(
        self,
        access_token: str,
    ) -> None:
        """
        Twitch Access Tokenを失効させる。
        """

        status, _ = await self._request(
            "POST",
            "revoke",
            data={
                "client_id": self.client_id,
                "token": access_token,
            },
            expect_json=False,
        )

        if status != 200:
            raise OAuthResponseError(
                "Twitchトークンの失効処理に失敗しました。"
                f" HTTP {status}"
            )
