"""
EventSub WebSocketのライフサイクル管理。

twitchAPIのEventSubWebsocketを継承し、
起動、停止、イベントループ、非同期タスク、
通信リソース、Executor、ワーカースレッドを管理する。

twitchAPI 4.5.0の内部実装を前提とする。
"""

import asyncio
import logging
import threading

from twitchAPI.eventsub.websocket import EventSubWebsocket
from twitchAPI.type import AuthType, UnauthorizedException


logger = logging.getLogger(__name__)


STARTUP_TIMEOUT_SECONDS = 30
RESOURCE_CLOSE_TIMEOUT_SECONDS = 10

# 最大3つの通信リソースの解放時間と、
# その他の終了処理に必要な余裕を確保する。
THREAD_JOIN_TIMEOUT_SECONDS = (
    RESOURCE_CLOSE_TIMEOUT_SECONDS * 3 + 10
)

STATE_CHECK_INTERVAL_SECONDS = 0.05


class ManagedEventSubError(RuntimeError):
    """
    ManagedEventSubの操作に関する例外。
    """


class ManagedEventSubStartupError(ManagedEventSubError):
    """
    EventSubの起動に関する例外。
    """


class ManagedEventSubShutdownError(ManagedEventSubError):
    """
    EventSubの停止に関する例外。
    """


class ManagedEventSub(EventSubWebsocket):
    """
    ライフサイクル管理を補完したEventSub WebSocket。

    インスタンスは使い捨てとし、
    停止後の再起動には新しいインスタンスを使用する。
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        if self._callback_loop is not None:
            raise ManagedEventSubError(
                "外部コールバックループの指定には対応していません。"
            )

        self._managed_start_attempted = False
        self._managed_cleanup_completed = False
        self._managed_cleanup_error = False
        self._managed_worker_error = False

        self._managed_shutdown_requested = threading.Event()
        self._managed_worker_finished = threading.Event()

        self._managed_main_task = None
        self._managed_lock = threading.Lock()

    @property
    def cleanup_completed(self) -> bool:
        """
        リソースの終了処理が完了したかを返す。
        """

        return self._managed_cleanup_completed

    async def start(self) -> None:
        """
        EventSubを非同期で起動する。

        起動期限とワーカーの終了状態を監視する。
        同一インスタンスの再起動は禁止する。
        """

        if self._managed_start_attempted:
            raise ManagedEventSubStartupError(
                "EventSubインスタンスの再起動は禁止されています。"
            )

        self._managed_start_attempted = True

        if not self._twitch.has_required_auth(
            AuthType.USER,
            [],
        ):
            raise ManagedEventSubStartupError(
                "Twitchユーザー認証が必要です。"
            )

        self._startup_complete = False
        self._ready = False
        self._closing = False
        self._running = True

        self._active_subscriptions = {}

        try:
            self._socket_thread = threading.Thread(
                target=self._run_socket,
                name="AVB-EventSub",
                daemon=False,
            )

            self._socket_thread.start()

        except Exception:
            self._running = False
            self._ready = False
            self._startup_complete = False
            self._closing = True

            self._socket_thread = None

            raise ManagedEventSubStartupError(
                "EventSubワーカースレッドを起動できませんでした。"
            ) from None

        try:
            async with asyncio.timeout(
                STARTUP_TIMEOUT_SECONDS
            ):
                while True:
                    if self._managed_shutdown_requested.is_set():
                        raise ManagedEventSubStartupError(
                            "EventSubの起動が中止されました。"
                        )

                    if (
                        self._managed_worker_finished.is_set()
                        or not self._socket_thread.is_alive()
                    ):
                        raise ManagedEventSubStartupError(
                            "EventSubワーカーが起動中に終了しました。"
                        )

                    if self._startup_complete:
                        break

                    await asyncio.sleep(
                        STATE_CHECK_INTERVAL_SECONDS
                    )

        except TimeoutError:
            await self._abort_startup()

            raise ManagedEventSubStartupError(
                "EventSubの起動がタイムアウトしました。"
            ) from None

        except asyncio.CancelledError:
            await self._abort_startup()

            raise

        except Exception:
            await self._abort_startup()

            raise

        logger.debug(
            "EventSubの起動が完了しました。"
        )

    async def _abort_startup(self) -> None:
        """
        起動失敗時に停止を要求し、
        ワーカースレッドの終了を待つ。
        """

        self._request_shutdown()

        try:
            await self._join_worker()

        except ManagedEventSubShutdownError:
            logger.error(
                "EventSub起動失敗後の終了処理に失敗しました。"
            )

    def _request_shutdown(self) -> None:
        """
        EventSubワーカーに停止を要求する。

        ワーカーのメインタスクが存在する場合は、
        所有するイベントループ経由でキャンセルする。
        """

        with self._managed_lock:
            if self._managed_shutdown_requested.is_set():
                return

            self._managed_shutdown_requested.set()

            self._running = False
            self._ready = False
            self._startup_complete = False

            loop = self._socket_loop
            task = self._managed_main_task

            if (
                loop is not None
                and task is not None
                and not loop.is_closed()
            ):
                try:
                    loop.call_soon_threadsafe(
                        task.cancel
                    )

                except RuntimeError:
                    # 終了処理中にループが閉じた場合。
                    pass

    def _run_socket(self) -> None:
        """
        EventSub専用スレッドを実行する。

        イベントループの生成と解放は、
        同じワーカースレッド内で実行する。
        """

        try:
            loop = asyncio.new_event_loop()

            asyncio.set_event_loop(loop)

            with self._managed_lock:
                self._socket_loop = loop
                self._callback_loop = loop

                self._managed_main_task = (
                    loop.create_task(
                        self._socket_main()
                    )
                )

                if self._managed_shutdown_requested.is_set():
                    self._managed_main_task.cancel()

            loop.run_until_complete(
                self._managed_main_task
            )

        except asyncio.CancelledError:
            if not self._managed_shutdown_requested.is_set():
                self._managed_worker_error = True

                logger.error(
                    "EventSubワーカーが予期せずキャンセルされました。"
                )

        except Exception:
            self._managed_worker_error = True

            logger.error(
                "EventSubワーカースレッドでエラーが発生しました。"
            )

        finally:
            self._running = False
            self._ready = False
            self._startup_complete = False
            self._closing = True

            try:
                self._cleanup_socket_loop()

            except Exception:
                self._managed_cleanup_error = True

                logger.error(
                    "EventSubのリソース解放に失敗しました。"
                )

            finally:
                self._managed_worker_finished.set()

    async def _socket_main(self) -> None:
        """
        WebSocket接続と受信タスクを管理する。

        接続・受信・再接続処理そのものは
        twitchAPIの実装を利用する。

        通信タスクの予期しない終了を検出し、
        例外を安全に回収する。
        """

        await self._connect(
            is_startup=True
        )

        self._tasks = [
            asyncio.create_task(
                self._task_receive()
            ),
            asyncio.create_task(
                self._task_reconnect_handler()
            ),
        ]

        while not self._managed_shutdown_requested.is_set():
            for task in self._tasks:
                if not task.done():
                    continue

                if task.cancelled():
                    raise ManagedEventSubError(
                        "EventSubの通信タスクが予期せずキャンセルされました。"
                    )

                error = task.exception()

                if error is not None:
                    raise ManagedEventSubError(
                        "EventSubの通信タスクでエラーが発生しました。"
                    ) from None

                raise ManagedEventSubError(
                    "EventSubの通信タスクが予期せず終了しました。"
                )

            await asyncio.sleep(
                STATE_CHECK_INTERVAL_SECONDS
            )

    async def _cleanup_socket_resources(self) -> None:
        """
        通信タスクを停止し、
        WebSocketとHTTPセッションを解放する。

        実行中のタスクだけでなく、
        管理対象の終了済み通信タスクも回収する。
        """

        current_task = asyncio.current_task()

        tasks = set(
            asyncio.all_tasks()
        )

        managed_tasks = getattr(
            self,
            "_tasks",
            None,
        )

        if managed_tasks:
            tasks.update(
                managed_tasks
            )

        tasks.discard(
            current_task
        )

        for task in tasks:
            if not task.done():
                task.cancel()

        if tasks:
            await asyncio.gather(
                *tasks,
                return_exceptions=True,
            )

        connection = self._connection
        session = self._session

        reconnect = getattr(
            self,
            "_reconnect",
            None,
        )

        reconnect_connection = (
            getattr(
                reconnect,
                "connection",
                None,
            )
        )

        try:
            if (
                reconnect_connection is not None
                and reconnect_connection is not connection
                and not reconnect_connection.closed
            ):
                async with asyncio.timeout(
                    RESOURCE_CLOSE_TIMEOUT_SECONDS
                ):
                    await reconnect_connection.close()

        finally:
            try:
                if (
                    connection is not None
                    and not connection.closed
                ):
                    async with asyncio.timeout(
                        RESOURCE_CLOSE_TIMEOUT_SECONDS
                    ):
                        await connection.close()

            finally:
                if (
                    session is not None
                    and not session.closed
                ):
                    async with asyncio.timeout(
                        RESOURCE_CLOSE_TIMEOUT_SECONDS
                    ):
                        await session.close()

        self._connection = None
        self._session = None
        self._reconnect = None

        # SSLトランスポートの終了を待つ。
        await asyncio.sleep(0.25)

    def _cleanup_socket_loop(self) -> None:
        """
        EventSub専用イベントループを解放する。

        このメソッドはEventSub専用スレッドから実行する。
        """

        loop = self._socket_loop

        if loop is None:
            raise ManagedEventSubShutdownError(
                "EventSubイベントループが存在しません。"
            )

        if loop.is_closed():
            raise ManagedEventSubShutdownError(
                "EventSubイベントループは既に閉じています。"
            )

        try:
            try:
                loop.run_until_complete(
                    self._cleanup_socket_resources()
                )

            finally:
                try:
                    loop.run_until_complete(
                        loop.shutdown_asyncgens()
                    )

                finally:
                    loop.run_until_complete(
                        loop.shutdown_default_executor()
                    )

        finally:
            try:
                loop.close()

            finally:
                asyncio.set_event_loop(None)

        self._managed_cleanup_completed = True

        logger.debug(
            "EventSubのリソース解放が完了しました。"
        )

    async def _join_worker(self) -> None:
        """
        メインイベントループをブロックせずに、
        ワーカースレッドの終了を待つ。
        """

        thread = self._socket_thread

        if thread is None:
            raise ManagedEventSubShutdownError(
                "EventSubワーカースレッドが存在しません。"
            )

        await asyncio.to_thread(
            thread.join,
            THREAD_JOIN_TIMEOUT_SECONDS,
        )

        if thread.is_alive():
            raise ManagedEventSubShutdownError(
                "EventSubワーカースレッドが終了しませんでした。"
            )

        if self._managed_cleanup_error:
            raise ManagedEventSubShutdownError(
                "EventSubのリソース解放に失敗しました。"
            )

        if not self._managed_cleanup_completed:
            raise ManagedEventSubShutdownError(
                "EventSubの終了処理が完了していません。"
            )

    async def stop(self) -> None:
        """
        EventSubを非同期で停止する。

        親クラスのブロッキング停止処理は使用しない。
        """

        if self._socket_thread is None:
            raise ManagedEventSubShutdownError(
                "EventSubは起動されていません。"
            )

        self._request_shutdown()

        await self._join_worker()

        if self._managed_worker_error:
            raise ManagedEventSubShutdownError(
                "EventSubワーカースレッドでエラーが発生しました。"
            )

        logger.debug(
            "EventSubワーカースレッドの終了を確認しました。"
        )


class ChatEventSub(ManagedEventSub):
    """自分のチャンネルを一つだけ購読する。SDKの通信状態はソケット側で扱う。"""

    def __init__(self, twitch, *, owner_loop, can_subscribe):
        super().__init__(twitch)
        # The SDK can log raw reconnect URLs and response details.
        self.logger = logging.Logger("AVB.EventSub")
        self.logger.addHandler(logging.NullHandler())
        self.logger.propagate = False
        self._owner_loop = owner_loop
        self._can_subscribe = can_subscribe
        self._chat = None
        self._alert_args = None
        self._alert_subscriptions = {}
        self._alert_states = {}
        self._registering = False
        self._unauthorized = threading.Event()
        self._revoked = threading.Event()
        self._failed = threading.Event()

    @property
    def problem(self) -> str | None:
        if self._revoked.is_set():
            return "revoked"
        if self._unauthorized.is_set():
            return "unauthorized"
        if self._failed.is_set() or self._managed_worker_finished.is_set():
            return "disconnected"
        return None

    async def listen_chat(self, user_id, callback):
        """購読の登録・再登録は同じスレッドで行う。"""
        loop = self._socket_loop
        if loop is None or loop.is_closed() or self._chat is not None:
            raise ManagedEventSubError("EventSubの購読を開始できません。")

        async def register():
            if self._registering or self._chat is not None:
                raise ManagedEventSubError("購読が重複しています。")
            self._registering = True
            try:
                args = (user_id, user_id, callback)
                sub = await self.listen_channel_chat_message(*args)
                if sub:
                    self._chat = args
                return sub
            finally:
                self._registering = False

        task = register()
        try:
            pending = asyncio.run_coroutine_threadsafe(task, loop)
        except RuntimeError:
            task.close()
            raise ManagedEventSubError("EventSubは停止しました。") from None
        async with asyncio.timeout(30):
            return await asyncio.wrap_future(pending)

    def alert_states(self):
        with self._managed_lock:
            return dict(self._alert_states)

    def _set_alert_state(self, kind, state):
        with self._managed_lock:
            self._alert_states[kind] = state

    async def _register_alerts(self):
        if self._alert_args is None:
            return
        user_id, callbacks = self._alert_args
        methods = {
            "follow": lambda cb: self.listen_channel_follow_v2(user_id, user_id, cb),
            "subscription": lambda cb: self.listen_channel_subscribe(user_id, cb),
            "resubscription": lambda cb: self.listen_channel_subscription_message(user_id, cb),
            "gift": lambda cb: self.listen_channel_subscription_gift(user_id, cb),
            "raid": lambda cb: self.listen_channel_raid(cb, to_broadcaster_user_id=user_id),
            "bits": lambda cb: self.listen_channel_cheer(user_id, cb),
        }
        self._alert_subscriptions.clear()
        for kind, callback in callbacks.items():
            self._set_alert_state(kind, "connecting")
            try:
                async with asyncio.timeout(6):
                    sub = await methods[kind](callback)
                if not sub:
                    raise ManagedEventSubError("追加購読失敗")
                self._alert_subscriptions[sub] = kind
                self._set_alert_state(kind, "receiving")
            except Exception:
                self._set_alert_state(kind, "unavailable")

    async def listen_alerts(self, user_id, callbacks):
        loop = self._socket_loop
        if loop is None or loop.is_closed() or self._alert_args is not None:
            raise ManagedEventSubError("配信イベントの購読を開始できません。")

        async def register():
            if self._registering:
                raise ManagedEventSubError("購読が重複しています。")
            self._registering = True
            self._alert_args = (user_id, dict(callbacks))
            try:
                await self._register_alerts()
            finally:
                self._registering = False

        task = register()
        try:
            pending = asyncio.run_coroutine_threadsafe(task, loop)
        except RuntimeError:
            task.close()
            raise ManagedEventSubError("EventSubは停止しました。") from None
        async with asyncio.timeout(40):
            await asyncio.wrap_future(pending)

    async def _build_request_header(self):
        # The SDK's transport runs on the socket loop. Check and fetch the
        # currently applied credential on the TokenManager's owner loop only.
        async def build():
            if not self._can_subscribe():
                raise ManagedEventSubError("購読できる認証状態ではありません。")
            return await super(ChatEventSub, self)._build_request_header()

        task = build()
        try:
            pending = asyncio.run_coroutine_threadsafe(task, self._owner_loop)
        except RuntimeError:
            task.close()
            raise ManagedEventSubError("アプリケーションは停止しました。") from None
        return await asyncio.wrap_future(pending)

    async def _api_post_request(self, *args, **kwargs):
        # 4.5.0's _subscribe discards HTTP status on EventSubSubscriptionError.
        try:
            response = await super()._api_post_request(*args, **kwargs)
        except UnauthorizedException:
            self._unauthorized.set()
            raise
        if response.status == 401:
            self._unauthorized.set()
        return response

    async def _resubscribe(self):
        # A fresh session needs one subscription. The SDK normally swallows
        # these errors, leaving a live socket with no usable subscription.
        if self._managed_shutdown_requested.is_set() or self.problem:
            return
        if self._registering:
            self._failed.set()
            return
        if self._chat is None:
            return
        self._registering = True
        self._active_subscriptions.clear()
        self._callbacks.clear()
        try:
            async with asyncio.timeout(30):
                if not await self.listen_channel_chat_message(*self._chat):
                    self._failed.set()
                    return
            await self._register_alerts()
        except UnauthorizedException:
            self._unauthorized.set()
        except Exception:
            self._failed.set()
        finally:
            self._registering = False

    async def _handle_revocation(self, data):
        subscription = data.get("payload", {}).get("subscription", {})
        sub_id = subscription.get("id")
        kind = self._alert_subscriptions.pop(sub_id, None)
        if kind is not None:
            self._set_alert_state(kind, "revoked")
            if self._alert_args is not None:
                self._alert_args[1].pop(kind, None)
        elif sub_id in self._active_subscriptions:
            self._revoked.set()
        await super()._handle_revocation(data)
