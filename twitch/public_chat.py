"""Public OAuth chat; optional text-only music sending, serialized with maintenance."""

import asyncio
from collections import OrderedDict
import os
from pathlib import Path
import re

import aiohttp
from twitchAPI.type import UnauthorizedException

from twitch.auth_state import (
    AuthErrorCode, AuthState, OperationState, OwnershipState, PersistenceState,
)
from twitch.managed_eventsub import ChatEventSub, ManagedEventSubShutdownError
from services.alert_service import ALERT_SCOPES, EVENT_SCOPES
from twitch.oauth import TwitchOAuthClient
from music.music_monitor import MUSIC_PREFIX, MAX_MESSAGE_LENGTH
from twitch.public_twitch import PublicTwitch
from twitch.token_manager import TokenManager
from twitch.twitch_client import TwitchAuthenticationError


_LOGIN_HINT = "Web UIのTwitch認証欄、または端末で --twitch-login を指定して認証してください。"
_ROOT = Path(__file__).resolve().parents[1]


def _prompt(terminal, prompt):
    # Never send a code through stdout/stderr, a logger or an activation query.
    if (not terminal.isatty() or prompt.verification_uri != "https://www.twitch.tv/activate"
            or not re.fullmatch(r"[A-Za-z0-9-]{1,64}", prompt.user_code)
            or prompt.expires_in <= 0):
        raise TwitchAuthenticationError("認証案内を表示できません。")
    print("利用するTwitchアカウントを確認し、次のページでコードを入力してください。",
          prompt.verification_uri, f"コード {prompt.user_code}（残り約{prompt.expires_in}秒）",
          "このコードを配信画面やチャットに表示しないでください。",
          sep="\n", file=terminal, flush=True)


def _explain(status):
    code = status.error_code
    if code is AuthErrorCode.LOCK_BUSY:
        return "別のプロセスがTwitch認証を使用中です。"
    if code is AuthErrorCode.CLIENT_MISMATCH:
        return "保存済みの認証と現在のPublicアプリが異なります。正しいアプリ設定を確認してください。アプリを切り替える場合はWeb UIからこのPCの認証を解除して、新たに認証してください。"
    if code is AuthErrorCode.USER_MISMATCH:
        return "以前と同じTwitchアカウントを使用してください。" + _LOGIN_HINT
    if status.persistence_pending or status.state is AuthState.BLOCKED:
        return "認証情報の保存先、権限、ロック状態を確認してください。"
    if status.state is AuthState.UNAUTHENTICATED or status.reauthentication_required:
        return _LOGIN_HINT
    if code in (AuthErrorCode.AUTHORIZATION_DENIED, AuthErrorCode.AUTHORIZATION_EXPIRED):
        return "認証が拒否されたか、期限が切れました。" + _LOGIN_HINT
    if code is AuthErrorCode.NETWORK_ERROR:
        return "Twitchに接続できません。ネットワークを確認してください。"
    return "Twitchの認証を確認できませんでした。"


class PublicChatClient:
    """One manager, one active socket, one owner loop."""

    def __init__(self, client_id, logger, chat_handler, *, login=False, authorize_music=False, music_enabled=False, authorize_alerts=False, alerts=None):
        self._client_id = client_id
        self._logger = logger
        self._handler = chat_handler
        self._login = login
        self._authorize_music = authorize_music is True
        self._music_enabled = music_enabled is True
        self._authorize_alerts = authorize_alerts is True
        self._alerts = alerts
        self._api_operation = asyncio.Lock()
        self._root_fd = None
        self._session = None
        self._api = None
        self._manager = None
        self._user_id = None
        self._socket = None
        self._inbox = asyncio.Queue(maxsize=256)
        self._seen = OrderedDict()
        self._next_reconnect = 0.0
        self._stopping = False
        self.save_retry_prompt = None

    def _check_identity(self):
        identity = self._manager.chat_identity()
        if identity is None:
            status = self._manager.get_status()
            code = status.error_code
            self._logger.warning("Twitch認証を停止します（%s）",
                                 code.value if code else status.state.value)
            raise TwitchAuthenticationError(_explain(status))
        if self._user_id is not None and identity[0] != self._user_id:
            raise TwitchAuthenticationError("認証ユーザーが変更されました。")
        return identity

    async def _recover_access(self, status):
        # Only an explicitly invalid access token is a refresh candidate.
        # TokenManager enforces account, ownership, generation and durable markers.
        if (status.error_code is AuthErrorCode.ACCESS_TOKEN_INVALID
                and status.state is AuthState.DEGRADED
                and status.ownership_state is OwnershipState.OWNED
                and not status.reauthentication_required and not status.persistence_pending):
            await self._manager.refresh()
        return self._check_identity()

    async def _start_manager(self, *, local_only=False):
        if self._stopping or self._root_fd is not None:
            raise TwitchAuthenticationError("認証クライアントは再利用できません。")
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW
        self._root_fd = os.open(_ROOT, flags)
        oauth = None
        if not local_only:
            self._session = aiohttp.ClientSession(trust_env=False)
            async with asyncio.timeout(45):
                self._api = await PublicTwitch(self._client_id)
            oauth = TwitchOAuthClient(self._client_id, self._session, music_posting=self._authorize_music,
                                      alert_notifications=self._authorize_alerts)

        async def apply_access_token(token):
            if local_only:
                raise TwitchAuthenticationError("ローカル解除中は通信できません。")
            async with asyncio.timeout(45):
                await self._api.apply_access_token(token)

        self._manager = TokenManager(
            self._root_fd, oauth=oauth, apply_access_token=apply_access_token,
        )
        if local_only:
            return await self._manager.start_for_local_disconnect()
        return await self._manager.start()

    async def disconnect_saved_local(self):
        status = await self._start_manager(local_only=True)
        if status.ownership_state is not OwnershipState.OWNED or status.state is AuthState.BLOCKED:
            raise TwitchAuthenticationError(_explain(status))
        status = await self._manager.disconnect_local(confirm=True)
        if (status.state is not AuthState.UNAUTHENTICATED or status.persistence_pending
                or status.error_code not in (None, AuthErrorCode.STATUS_WRITE_FAILED)):
            raise TwitchAuthenticationError(_explain(status))

    def connection_snapshot(self):
        """Only called by the owner loop. Do not disclose credentials."""
        if self._manager is None:
            return False
        return (self._socket is not None and not self._socket.problem
                and self._manager.chat_identity() is not None and not self._stopping)

    async def prepare(self, *, on_prompt=None):
        try:
            status = await self._start_manager()
            if self._login:
                if (status.ownership_state is not OwnershipState.OWNED
                        or status.state is AuthState.BLOCKED or status.persistence_pending
                        or status.error_code is AuthErrorCode.CLIENT_MISMATCH):
                    raise TwitchAuthenticationError(_explain(status))
                if on_prompt is not None:
                    await self._manager.authorize(on_prompt)
                else:
                    try:
                        with open("/dev/tty", "w", encoding="utf-8") as terminal:
                            if not terminal.isatty():
                                raise OSError
                            await self._manager.authorize(lambda p: _prompt(terminal, p))
                    except OSError:
                        raise TwitchAuthenticationError("初回認証には対話端末が必要です。") from None
                identity = self._check_identity()
            else:
                identity = await self._recover_access(status)
            # The OAuth validation already returned the authenticated ID.
            self._user_id = identity[0]
            if self._handler is not None:
                self._handler.music_sender_id = self._user_id
            if self._authorize_music and not self._manager.can_write_chat():
                raise TwitchAuthenticationError("読み取り認証は確認できましたが、楽曲投稿権限がありません。投稿権限付きで再認証してください。")
            if self._authorize_alerts and not all(self._manager.has_chat_scope(s) for s in ALERT_SCOPES):
                raise TwitchAuthenticationError("読み取り認証は確認できましたが、配信イベントの権限が不足しています。")
        except TwitchAuthenticationError:
            raise
        except Exception:
            raise TwitchAuthenticationError("Twitch認証を開始できませんでした。") from None

    def alert_status(self):
        if self._alerts is None or not self._alerts.settings.enabled:
            return {kind: "disabled" for kind in EVENT_SCOPES}
        socket = self._socket
        subscribed = socket.alert_states() if socket is not None else {}
        result = {}
        for kind, scope in EVENT_SCOPES.items():
            if not self._manager or not self._manager.has_chat_scope(scope):
                result[kind] = "permission"
            elif socket is None or socket.problem:
                result[kind] = "connecting"
            else:
                result[kind] = subscribed.get(kind, "connecting")
        return result

    def music_posting_available(self):
        return bool(self._music_enabled and self.music_permission() and self.connection_snapshot())

    def music_permission(self):
        return bool(self._manager is not None and not self._stopping
                    and self._manager.can_write_chat())

    async def send_music_message(self, message):
        # Direct Helix request: the SDK adapter intentionally retains only
        # read scope and never refreshes. Use its current access token only
        # after the manager validates the optional write grant.
        if (not isinstance(message, str) or not message.startswith(MUSIC_PREFIX)
                or len(message) > MAX_MESSAGE_LENGTH):
            return False
        async with self._api_operation:
            if not self.music_posting_available():
                return False
            identity = self._manager.chat_identity()
            if identity is None or identity[0] != self._user_id:
                return False
            token = self._api.get_user_auth_token()
            if not isinstance(token, str) or not token:
                return False
            try:
                async with self._session.post(
                    "https://api.twitch.tv/helix/chat/messages",
                    headers={"Authorization": f"Bearer {token}", "Client-Id": self._client_id},
                    json={"broadcaster_id": self._user_id, "sender_id": self._user_id,
                          "message": message},
                    timeout=aiohttp.ClientTimeout(total=10), allow_redirects=False,
                ) as response:
                    if response.status != 200:
                        return False
                    result = await response.json()
                    data = result.get("data") if isinstance(result, dict) else None
                    return (isinstance(data, list) and len(data) == 1
                            and isinstance(data[0], dict) and data[0].get("is_sent") is True)
            except (aiohttp.ClientError, TimeoutError, ValueError, UnicodeError):
                # No retry: a timeout may mean the post already reached Twitch.
                return False

    def _accepts(self, socket):
        if self._stopping or socket is not self._socket or socket.problem:
            return False
        identity = self._manager.chat_identity()
        return identity is not None and identity[0] == self._user_id

    def _offer(self, socket, data, kind=None):
        # Invoked on the owner loop only, including during maintenance.
        if self._stopping or socket is not self._socket or socket.problem:
            return
        if self._inbox.full():
            self._logger.warning("受信待ち上限のためコメントをスキップしました。")
            return
        self._inbox.put_nowait((socket, data, kind))

    async def _dispatch(self, socket, data, kind=None):
        if not self._accepts(socket):
            return
        if kind is not None:
            try:
                if (self._alerts is not None and kind in EVENT_SCOPES
                        and self._manager.has_chat_scope(EVENT_SCOPES[kind])
                        and socket.alert_states().get(kind) == "receiving"):
                    await self._alerts.receive(kind, data, self._user_id)
            except Exception:
                self._logger.warning("受信した配信イベントを処理できませんでした。")
            return
        try:
            message_id = data.event.message_id
            if not isinstance(message_id, str) or not message_id or message_id in self._seen:
                return
            self._seen[message_id] = None
            if len(self._seen) > 1024:
                self._seen.popitem(last=False)
            await self._handler.on_chat(data)
        except Exception:
            self._logger.warning("受信したコメントを処理できませんでした。")

    async def _close_socket(self):
        socket, self._socket = self._socket, None
        if socket is None:
            return
        try:
            await socket.stop()
        except ManagedEventSubShutdownError:
            if not socket.cleanup_completed:
                raise TwitchAuthenticationError("EventSubを完全に停止できません。") from None
            self._logger.warning("EventSubの異常終了後にリソースを解放しました。")

    async def _open_socket(self):
        loop = asyncio.get_running_loop()
        self._check_identity()
        socket = ChatEventSub(self._api, owner_loop=loop,
                              can_subscribe=lambda: self._accepts(socket))

        async def on_chat(data):
            # Never call the manager or touch asyncio.Queue on AVB-EventSub.
            try:
                loop.call_soon_threadsafe(self._offer, socket, data)
            except RuntimeError:
                return  # owner loop already closed

        try:
            await socket.start()
        except Exception:
            raise TwitchAuthenticationError("EventSubに接続できません。") from None
        self._socket = socket
        try:
            subscription = await socket.listen_chat(self._user_id, on_chat)
            if not subscription or socket.problem:
                return socket.problem or "disconnected"
        except UnauthorizedException:
            return "unauthorized"
        except Exception:
            return socket.problem or "disconnected"
        self._check_identity()
        self._logger.info("Twitchコメントの受信を開始しました。")
        if self._alerts is not None and self._alerts.settings.enabled:
            def make_callback(kind):
                async def on_alert(data):
                    try:
                        loop.call_soon_threadsafe(self._offer, socket, data, kind)
                    except RuntimeError:
                        pass
                return on_alert
            callbacks = {kind: make_callback(kind) for kind, scope in EVENT_SCOPES.items()
                         if self._manager.has_chat_scope(scope)}
            if callbacks:
                try:
                    await socket.listen_alerts(self._user_id, callbacks)
                except Exception:
                    self._logger.warning("配信イベント購読を確認できません。コメント受信は継続します。")
            if socket.problem:
                return socket.problem
        return None

    async def _repair(self, problem):
        # Never allow simultaneous sockets or a retry loop on rejected credentials.
        await self._close_socket()
        if problem == "revoked":
            raise TwitchAuthenticationError("Twitchの購読が解除されました。" + _LOGIN_HINT)
        now = asyncio.get_running_loop().time()
        if now < self._next_reconnect:
            raise TwitchAuthenticationError("Twitchの再接続に繰り返し失敗しました。")
        self._next_reconnect = now + 60
        if problem == "unauthorized":
            status = await self._manager.validate()
            if status.error_code not in (None, AuthErrorCode.STATUS_WRITE_FAILED,
                                         AuthErrorCode.ACCESS_TOKEN_INVALID):
                raise TwitchAuthenticationError(_explain(status))
            await self._recover_access(status)
        else:
            await asyncio.sleep(1)
        if await self._open_socket():
            raise TwitchAuthenticationError("チャットの再購読に失敗しました。")

    async def start(self):
        if self._socket is not None or self._stopping or self._user_id is None:
            raise TwitchAuthenticationError("Twitchの起動状態が不正です。")
        problem = await self._open_socket()
        if problem:
            await self._repair(problem)

    async def run(self):
        """Drive maintenance and recovery serially, even under continuous traffic."""
        loop = asyncio.get_running_loop()
        due = loop.time()
        while not self._stopping:
            if self._socket.problem:
                async with self._api_operation:
                    await self._repair(self._socket.problem)
            if loop.time() >= due:
                async with self._api_operation:
                    before = self._manager.get_status().generation
                    status = await self._manager.maintain()
                    if status.generation == before:
                        await self._recover_access(status)
                    else:
                        # A rotation already took place. Never refresh twice in one step.
                        self._check_identity()
                due = loop.time() + 1.0
                continue
            try:
                async with asyncio.timeout_at(due):
                    item = await self._inbox.get()
            except TimeoutError:
                continue
            try:
                await self._dispatch(*item)
            finally:
                self._inbox.task_done()

    async def _confirm_save(self):
        """Unsafe or invalid storage needs manual review. Never read redirected input."""
        self._logger.error(
            "認証情報を保持して停止を保留しています。保存先と権限を確認してください。"
            "修正後、端末で RETRY-SAVE と入力すると保存のみ再試行します。"
        )
        if self.save_retry_prompt is not None:
            await self.save_retry_prompt()
            return
        await self.confirm_save_terminal()

    async def confirm_save_terminal(self):
        loop = asyncio.get_running_loop()
        try:
            with open("/dev/tty", "r", encoding="utf-8", errors="replace") as tty:
                if not tty.isatty():
                    raise OSError
                while True:
                    ready = asyncio.Event()
                    loop.add_reader(tty.fileno(), ready.set)
                    try:
                        await ready.wait()
                    finally:
                        loop.remove_reader(tty.fileno())
                    answer = tty.readline()
                    if not answer:
                        raise OSError
                    if answer.strip() == "RETRY-SAVE":
                        return
        except OSError:
            self._logger.error("対話端末を開けません。認証情報を保持して待機します。")
            await asyncio.Event().wait()

    async def _stop_manager(self):
        status = await self._manager.stop()
        delay = 5
        while status.operation_state is not OperationState.STOPPED:
            # The manager explicitly deferred shutdown to retain a rotated pair.
            # While owned, retry only a pending save, never OAuth or a refresh.
            if not status.persistence_pending:
                raise TwitchAuthenticationError("認証の停止が未完了です。")
            if status.ownership_state is not OwnershipState.OWNED:
                self._logger.error(
                    "認証ロックを失いました。保存・通信を中止して未保存の認証情報を保留します。"
                    "強制終了すると未保存の情報が失われます。"
                )
                await asyncio.Event().wait()
            elif (status.persistence_state is PersistenceState.FAILED
                  or status.state is AuthState.BLOCKED):
                await self._confirm_save()
            else:
                self._logger.error("認証情報の保存待ちです。空き容量と権限を確認してください。")
                await asyncio.sleep(delay)
                delay = min(60, delay * 2)
            await self._manager.retry_persistence()
            status = await self._manager.stop()
        if status.persistence_pending or status.error_code is AuthErrorCode.SHUTDOWN_INCOMPLETE:
            raise TwitchAuthenticationError("認証の停止が未完了です。保存状態を確認してください。")

    async def stop(self):
        self._stopping = True
        try:
            await self._close_socket()
        finally:
            try:
                if self._manager is not None:
                    await self._stop_manager()
                    self._manager = None
            finally:
                try:
                    if self._api is not None:
                        async with asyncio.timeout(30):
                            await self._api.close()
                        self._api = None
                finally:
                    try:
                        if self._session is not None:
                            await self._session.close()
                            self._session = None
                    finally:
                        if self._root_fd is not None:
                            fd, self._root_fd = self._root_fd, None
                            os.close(fd)
