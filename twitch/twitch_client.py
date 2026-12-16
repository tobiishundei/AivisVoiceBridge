"""
Twitch API / EventSub WebSocket との接続を管理する。

認証、ログインユーザー取得、チャットイベント購読を行い、
受信したチャットメッセージは ChatHandler へ渡す。
"""

from pathlib import Path

from twitchAPI.eventsub.websocket import EventSubWebsocket
from twitchAPI.helper import first
from twitchAPI.twitch import Twitch
from twitchAPI.type import AuthScope
from music.music_monitor import MUSIC_PREFIX, MAX_MESSAGE_LENGTH

from core.config import (
    Config,
    validate_twitch_credentials,
)
from twitch.handlers.chat_handler import ChatHandler
from twitch.token_storage import SecureTokenStorage

import json
from datetime import datetime, timezone


TOKEN_DIR = Path("tokens")
AUTH_STATUS_PATH = TOKEN_DIR / "auth_status.json"


class TwitchAuthenticationError(RuntimeError):
    """
    Twitch認証に失敗した場合の安全な例外。
    """
    pass


def create_twitch_client(config, logger, queue, dictionary, policy, *, login=False, overlay=None, alerts=None):
    """Choose explicitly. A Public OAuth error must never enter legacy OAuth."""
    if config.public_client_id is not None:
        from twitch.public_chat import PublicChatClient

        return PublicChatClient(
            config.public_client_id, logger,
            ChatHandler(logger, queue, dictionary, policy, overlay=overlay), login=login,
            music_enabled=config.music_enabled, alerts=alerts,
        )
    if login:
        raise TwitchAuthenticationError("--twitch-login には --twitch-public が必要です。")
    return TwitchClient(config, logger, queue, dictionary, policy, overlay=overlay)


class TwitchClient:
    """
    Twitch接続とチャット購読を管理するクライアント。
    """

    def __init__(
        self,
        config: Config,
        logger,
        queue,
        dictionary,
        policy,
        *, overlay=None,
    ):
        self.config = config
        self.logger = logger

        self.twitch = None
        self.eventsub = None
        self.user = None

        self.chat_handler = ChatHandler(
            logger,
            queue,
            dictionary,
            policy,
            overlay=overlay,
        )

    async def start(self):
        """
        Twitchへ接続し、チャットメッセージ購読を開始する。
        """

        validate_twitch_credentials(self.config)

        self.logger.info(
            "Connecting to Twitch..."
        )

        TOKEN_DIR.mkdir(
            exist_ok=True
        )

        await self._connect_twitch()
        await self._authenticate_user()
        await self._load_current_user()
        await self._start_eventsub()
        await self._subscribe_chat_messages()

    async def stop(self):
        """
        EventSub WebSocket と Twitch クライアントを停止する。
        """

        if self.eventsub is not None:
            await self.eventsub.stop()
            self.eventsub = None

        if self.twitch is not None:
            await self.twitch.close()
            self.twitch = None

    async def _connect_twitch(self):
        """
        Twitch API クライアントを作成する。

        認証情報を含む可能性がある例外は、
        安全なエラーメッセージに置き換える。
        """

        try:
            self.twitch = await Twitch(
                self.config.client_id,
                self.config.client_secret,
            )

        except Exception as error:
            raise TwitchAuthenticationError(
                "Twitch APIへの接続またはアプリ認証に失敗しました。"
                " settings/config.json のclient_idとclient_secret、"
                " およびネットワーク接続を確認してください。"
                f" ({type(error).__name__})"
            ) from None

    async def _authenticate_user(self):
        """
        ユーザー認証を行い、トークンを安全に保存・再利用する。

        トークンなどの機密情報を含む可能性がある例外は、
        安全なエラーメッセージに置き換える。
        """

        try:
            storage = SecureTokenStorage(
                self.twitch,
                self.config.scopes,
                storage_path=Path(
                    self.config.token_file
                ),
                logger=self.logger,
            )

            await storage.bind()

        except Exception as error:
            raise TwitchAuthenticationError(
                "Twitchユーザー認証に失敗しました。"
                " Twitch認証設定、トークンファイルの権限、"
                " およびネットワーク接続を確認してください。"
                f" ({type(error).__name__})"
            ) from None

    async def _start_eventsub(self):
        """
        EventSub WebSocket を開始する。
        """

        self.eventsub = EventSubWebsocket(
            self.twitch
        )

        self.eventsub.start()

        self.logger.info(
            "EventSub WebSocket started."
        )

    async def _subscribe_chat_messages(self):
        """
        チャットメッセージイベントを購読する。
        """

        subscription_id = (
            await self.eventsub.listen_channel_chat_message(
                self.user.id,
                self.user.id,
                self.chat_handler.on_chat,
            )
        )

        self.logger.info(
            f"Chat subscription registered ({subscription_id})"
        )

    def _save_auth_status(self):
        """
        認証済みTwitchユーザーの公開情報を保存する。

        アクセストークンや更新トークンなどの
        秘密情報は保存しない。
        """
        if self.user is None:
            return

        TOKEN_DIR.mkdir(
            parents=True,
            exist_ok=True,
        )

        status = {
            "authenticated": True,
            "user_id": str(self.user.id),
            "login": str(self.user.login),
            "display_name": str(
                self.user.display_name
            ),
            "checked_at": datetime.now(
                timezone.utc
            ).isoformat(),
        }

        temporary_path = (
            AUTH_STATUS_PATH.with_suffix(
                ".json.tmp"
            )
        )

        with temporary_path.open(
            "w",
            encoding="utf-8",
        ) as file:
            json.dump(
                status,
                file,
                ensure_ascii=False,
                indent=2,
            )

            file.write("\n")

        temporary_path.replace(
            AUTH_STATUS_PATH
        )

    async def _load_current_user(self):
        """
        認証済みユーザー情報を取得する。
        """

        self.user = await first(
            self.twitch.get_users()
        )

        self.logger.info(
            "Connected!"
        )

        self.logger.info(
            f"Logged in as : {self.user.display_name}"
        )

        self.logger.info(
            f"User ID      : {self.user.id}"
        )

        self.chat_handler.music_sender_id = str(self.user.id)
        self._save_auth_status()

    def music_posting_available(self):
        return (self.config.music_enabled and self.twitch is not None and self.user is not None
                and AuthScope.USER_WRITE_CHAT in self.config.scopes)

    async def send_music_message(self, message):
        if (not self.music_posting_available() or not isinstance(message, str)
                or not message.startswith(MUSIC_PREFIX) or len(message) > MAX_MESSAGE_LENGTH):
            return False
        try:
            return await self.send_chat_message(message)
        except Exception:
            return False

    async def send_chat_message(self, message: str):
        """
        Twitchチャットへメッセージを送信する。
        """

        if self.twitch is None or self.user is None:
            raise RuntimeError(
                "Twitch client is not connected."
            )

        result = await self.twitch.send_chat_message(
            broadcaster_id=self.user.id,
            sender_id=self.user.id,
            message=message,
        )

        return getattr(result, "is_sent", False) is True
