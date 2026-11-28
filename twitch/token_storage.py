"""
Twitchユーザー認証トークンの安全な保存と再利用を行う。

新規認証時とトークン更新時の両方で、
機密ファイル用の共通保存処理を使用する。
"""

import json

from pathlib import Path

from twitchAPI.oauth import UserAuthenticator
from twitchAPI.type import (
    AuthScope,
    InvalidRefreshTokenException,
    InvalidTokenException,
    MissingScopeException,
    UnauthorizedException,
)

from core.secure_storage import (
    protect_private_file,
    write_private_json,
)


class SecureTokenStorage:
    """
    Twitchユーザー認証トークンを管理する。
    """

    def __init__(
        self,
        twitch,
        scopes: list[AuthScope],
        storage_path: Path,
        logger,
    ):
        self.twitch = twitch
        self.scopes = scopes
        self.storage_path = Path(storage_path)
        self.logger = logger

    def _load_tokens(
        self,
    ) -> tuple[str, str] | None:
        """
        既存トークンを保護して読み込む。

        トークンが存在しない場合や、
        JSON形式が不正な場合はNoneを返す。
        """

        if not protect_private_file(
            self.storage_path
        ):
            return None

        try:
            with self.storage_path.open(
                "r",
                encoding="utf-8",
            ) as file:
                credentials = json.load(file)

        except (
            json.JSONDecodeError,
            UnicodeDecodeError,
        ):
            self.logger.info(
                "Stored Twitch token format is invalid."
            )

            return None

        if not isinstance(credentials, dict):
            return None

        token = credentials.get("token")
        refresh_token = credentials.get("refresh")

        if (
            not isinstance(token, str)
            or not token.strip()
            or not isinstance(refresh_token, str)
            or not refresh_token.strip()
        ):
            return None

        return token, refresh_token

    async def _save_tokens(
        self,
        token: str,
        refresh_token: str,
    ) -> None:
        """
        トークンを安全に保存する。

        新規認証時と自動更新時に共通して使用する。
        """

        write_private_json(
            self.storage_path,
            {
                "token": token,
                "refresh": refresh_token,
            },
            ensure_ascii=True,
            indent=None,
            trailing_newline=False,
        )

        self.logger.info(
            "Twitch user token securely stored."
        )

    async def bind(self) -> None:
        """
        保存済みトークンを再利用する。

        再利用できない場合はブラウザ認証を行う。
        """

        self.storage_path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        self.twitch.user_auth_refresh_callback = (
            self._save_tokens
        )

        credentials = self._load_tokens()

        if credentials is not None:
            token, refresh_token = credentials

            try:
                await self.twitch.set_user_authentication(
                    token,
                    self.scopes,
                    refresh_token,
                )

            except (
                InvalidRefreshTokenException,
                InvalidTokenException,
                MissingScopeException,
                UnauthorizedException,
            ):
                self.logger.info(
                    "Stored Twitch token is invalid. "
                    "User authentication is required."
                )

            else:
                return

        authenticator = UserAuthenticator(
            self.twitch,
            self.scopes,
            force_verify=True,
            host="127.0.0.1",
            auth_base_url=self.twitch.auth_base_url,
        )

        try:
            token, refresh_token = (
                await authenticator.authenticate()
            )

        finally:
            authenticator.stop()

        await self._save_tokens(
            token,
            refresh_token,
        )

        await self.twitch.set_user_authentication(
            token,
            self.scopes,
            refresh_token,
        )
