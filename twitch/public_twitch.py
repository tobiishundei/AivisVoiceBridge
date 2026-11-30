"""
Public OAuthクライアント用のtwitchAPIアダプター。

OAuth認証とトークン更新は外部の管理層に委譲し、
twitchAPI内部での自動更新を禁止する。
"""

import asyncio

import aiohttp

from twitchAPI.twitch import Twitch
from twitchAPI.type import (
    AuthScope,
    InvalidTokenException,
    MissingScopeException,
)

from twitch.oauth import TWITCH_SCOPES


PUBLIC_AUTH_SCOPES = tuple(
    AuthScope(scope)
    for scope in TWITCH_SCOPES
)


class PublicTwitchError(RuntimeError):
    """
    PublicTwitchの操作に関する例外。
    """


class PublicTwitchAuthenticationError(PublicTwitchError):
    """
    Twitch Access Tokenの認証に関する例外。
    """


class PublicTwitchScopeError(PublicTwitchError):
    """
    Twitch認証スコープの不足に関する例外。
    """


class PublicTwitchCommunicationError(PublicTwitchError):
    """
    Twitch認証時の通信に関する例外。
    """


class PublicTwitch(Twitch):
    """
    Public OAuthクライアント向けのTwitch API。

    Client Secretを使用せず、
    外部で管理されたUser Access Tokenを利用する。
    """

    def __init__(
        self,
        client_id: str,
    ):
        if (
            not isinstance(client_id, str)
            or not client_id.strip()
        ):
            raise ValueError(
                "Twitch Client IDが設定されていません。"
            )

        self._public_initializing = True

        try:
            super().__init__(
                client_id.strip(),
                authenticate_app=False,
            )

        finally:
            self._public_initializing = False

        self.auto_refresh_auth = False

    @property
    def auto_refresh_auth(self) -> bool:
        """
        twitchAPI内部の自動更新は常に無効とする。
        """

        return False

    @auto_refresh_auth.setter
    def auto_refresh_auth(
        self,
        enabled: bool,
    ) -> None:
        """
        自動更新の有効化を禁止する。

        継承元の初期化時に行われるTrueの代入は、
        互換性維持のため無視する。
        """

        if enabled is False:
            return

        if (
            enabled is True
            and self._public_initializing
        ):
            return

        raise PublicTwitchError(
            "twitchAPI内部の自動更新は有効化できません。"
        )

    async def apply_access_token(
        self,
        access_token: str,
    ) -> None:
        """
        外部で取得・管理されたAccess Tokenを適用する。

        Refresh TokenはtwitchAPIに渡さない。
        """

        await self.set_user_authentication(
            access_token,
            list(PUBLIC_AUTH_SCOPES),
            refresh_token=None,
            validate=True,
        )

    async def set_user_authentication(
        self,
        token: str,
        scope: list[AuthScope],
        refresh_token: str | None = None,
        validate: bool = True,
    ) -> None:
        """
        外部管理されたAccess Tokenのみを受け付ける。

        Refresh Tokenの受け取り、
        トークン検証の省略、
        認証スコープの変更を禁止する。
        """

        if (
            not isinstance(token, str)
            or not token.strip()
        ):
            raise PublicTwitchError(
                "Twitch Access Tokenが設定されていません。"
            )

        if refresh_token is not None:
            raise PublicTwitchError(
                "PublicTwitchにRefresh Tokenは渡せません。"
            )

        if validate is not True:
            raise PublicTwitchError(
                "Twitchトークンの検証は省略できません。"
            )

        if (
            not isinstance(scope, list)
            or len(scope) != len(PUBLIC_AUTH_SCOPES)
            or not all(
                isinstance(item, AuthScope)
                and item in PUBLIC_AUTH_SCOPES
                for item in scope
            )
            or not all(
                item in scope
                for item in PUBLIC_AUTH_SCOPES
            )
        ):
            raise PublicTwitchScopeError(
                "PublicTwitchの認証スコープが不正です。"
            )

        try:
            await super().set_user_authentication(
                token,
                list(PUBLIC_AUTH_SCOPES),
                refresh_token=None,
                validate=True,
            )

        except asyncio.CancelledError:
            raise

        except InvalidTokenException:
            raise PublicTwitchAuthenticationError(
                "Twitch Access Tokenの認証に失敗しました。"
            ) from None

        except MissingScopeException:
            raise PublicTwitchScopeError(
                "Twitch認証に必要な権限が不足しています。"
            ) from None

        except (
            aiohttp.ClientError,
            asyncio.TimeoutError,
        ):
            raise PublicTwitchCommunicationError(
                "Twitch認証時の通信に失敗しました。"
            ) from None

        except Exception:
            raise PublicTwitchError(
                "Twitch Access Tokenの適用に失敗しました。"
            ) from None

    async def get_refreshed_user_auth_token(
        self,
    ) -> str:
        """
        EventSubなどに現在のAccess Tokenを返す。

        twitchAPI内部での検証・自動更新は実行しない。
        """

        access_token = self.get_user_auth_token()

        if not access_token:
            raise PublicTwitchError(
                "Twitch Access Tokenが設定されていません。"
            )

        return access_token

    async def refresh_used_token(
        self,
    ) -> None:
        """
        twitchAPI内部からのトークン更新を禁止する。

        トークン更新は外部の管理層のみが実行する。
        """

        raise PublicTwitchError(
            "twitchAPI内部でのトークン更新は禁止されています。"
        )
