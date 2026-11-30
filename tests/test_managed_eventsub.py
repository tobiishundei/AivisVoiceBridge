"""
ManagedEventSubの単体テスト。

実際のTwitch接続は行わず、
起動、停止、異常終了、キャンセル、
通信リソースとイベントループの解放を検証する。
"""

import asyncio
import inspect
import threading
import traceback
import unittest

from unittest.mock import (
    AsyncMock,
    MagicMock,
    patch,
)

from twitchAPI.eventsub.websocket import EventSubWebsocket
from twitchAPI.type import AuthType

from twitch.managed_eventsub import (
    ManagedEventSub,
    ManagedEventSubError,
    ManagedEventSubStartupError,
    ManagedEventSubShutdownError,
    STARTUP_TIMEOUT_SECONDS,
    RESOURCE_CLOSE_TIMEOUT_SECONDS,
    THREAD_JOIN_TIMEOUT_SECONDS,
)

TEST_SENSITIVE_VALUE = "dummy-sensitive-value"


class TestInitialization(unittest.TestCase):

    def setUp(self):
        self.twitch = MagicMock()

        self.eventsub = ManagedEventSub(
            self.twitch
        )

    def test_eventsub_subclass(self):
        self.assertIsInstance(
            self.eventsub,
            EventSubWebsocket,
        )

    def test_initial_state(self):
        self.assertFalse(
            self.eventsub.cleanup_completed
        )

        self.assertFalse(
            self.eventsub._managed_start_attempted
        )

        self.assertFalse(
            self.eventsub._managed_worker_error
        )

        self.assertFalse(
            self.eventsub._managed_cleanup_error
        )

        self.assertFalse(
            self.eventsub._managed_shutdown_requested.is_set()
        )

        self.assertFalse(
            self.eventsub._managed_worker_finished.is_set()
        )

    def test_async_interface(self):
        self.assertTrue(
            inspect.iscoroutinefunction(
                ManagedEventSub.start
            )
        )

        self.assertTrue(
            inspect.iscoroutinefunction(
                ManagedEventSub.stop
            )
        )

    def test_timeout_configuration(self):
        self.assertEqual(
            STARTUP_TIMEOUT_SECONDS,
            30,
        )

        self.assertEqual(
            RESOURCE_CLOSE_TIMEOUT_SECONDS,
            10,
        )

        self.assertEqual(
            THREAD_JOIN_TIMEOUT_SECONDS,
            40,
        )

        self.assertEqual(
            THREAD_JOIN_TIMEOUT_SECONDS,
            RESOURCE_CLOSE_TIMEOUT_SECONDS * 3 + 10,
        )

        self.assertGreater(
            THREAD_JOIN_TIMEOUT_SECONDS,
            RESOURCE_CLOSE_TIMEOUT_SECONDS * 3,
        )

    def test_external_callback_loop_rejected(self):
        loop = asyncio.new_event_loop()

        try:
            with self.assertRaises(
                ManagedEventSubError
            ):
                ManagedEventSub(
                    self.twitch,
                    callback_loop=loop,
                )

        finally:
            loop.close()


class ManagedEventSubAsyncTestCase(
    unittest.IsolatedAsyncioTestCase
):

    async def asyncSetUp(self):
        self.twitch = MagicMock()

        self.twitch.has_required_auth.return_value = True

        self.eventsub = ManagedEventSub(
            self.twitch
        )

        self.eventsub._connect = AsyncMock()

        async def receive():
            self.eventsub._startup_complete = True

            await asyncio.Event().wait()

        async def reconnect_handler():
            await asyncio.Event().wait()

        self.eventsub._task_receive = AsyncMock(
            side_effect=receive
        )

        self.eventsub._task_reconnect_handler = AsyncMock(
            side_effect=reconnect_handler
        )

    async def asyncTearDown(self):
        thread = self.eventsub._socket_thread

        if (
            thread is not None
            and thread.is_alive()
        ):
            self.eventsub._request_shutdown()

            await asyncio.to_thread(
                thread.join,
                THREAD_JOIN_TIMEOUT_SECONDS,
            )

            self.assertFalse(
                thread.is_alive(),
                "EventSub worker did not terminate.",
            )

    def assert_worker_cleaned_up(self):
        self.assertTrue(
            self.eventsub.cleanup_completed
        )

        self.assertTrue(
            self.eventsub._managed_worker_finished.is_set()
        )

        self.assertFalse(
            self.eventsub._socket_thread.is_alive()
        )

        self.assertTrue(
            self.eventsub._socket_loop.is_closed()
        )

        self.assertFalse(
            self.eventsub._running
        )


class TestStartManagement(
    ManagedEventSubAsyncTestCase
):

    async def test_start_success(self):
        await self.eventsub.start()

        self.assertTrue(
            self.eventsub._running
        )

        self.assertTrue(
            self.eventsub._startup_complete
        )

        self.assertTrue(
            self.eventsub._socket_thread.is_alive()
        )

        self.twitch.has_required_auth.assert_called_once_with(
            AuthType.USER,
            [],
        )

        self.eventsub._connect.assert_awaited_once_with(
            is_startup=True
        )

        await self.eventsub.stop()

        self.assert_worker_cleaned_up()

    async def test_missing_authentication(self):
        self.twitch.has_required_auth.return_value = False

        with self.assertRaises(
            ManagedEventSubStartupError
        ):
            await self.eventsub.start()

        self.assertIsNone(
            self.eventsub._socket_thread
        )

    async def test_restart_blocked(self):
        await self.eventsub.start()

        await self.eventsub.stop()

        with self.assertRaises(
            ManagedEventSubStartupError
        ):
            await self.eventsub.start()

    async def test_thread_start_failure(self):
        with patch.object(
            threading.Thread,
            "start",
            side_effect=RuntimeError(
                TEST_SENSITIVE_VALUE
            ),
        ):
            with self.assertRaises(
                ManagedEventSubStartupError
            ) as raised:
                await self.eventsub.start()

        self.assertIsNone(
            self.eventsub._socket_thread
        )

        self.assertFalse(
            self.eventsub._running
        )

        self.assertFalse(
            self.eventsub._ready
        )

        self.assertFalse(
            self.eventsub._startup_complete
        )

        self.assertTrue(
            self.eventsub._closing
        )

        self.assertTrue(
            self.eventsub._managed_start_attempted
        )

        self.assertNotIn(
            TEST_SENSITIVE_VALUE,
            str(raised.exception),
        )

        self.assertTrue(
            raised.exception.__suppress_context__
        )

    async def test_connection_failure(self):
        self.eventsub._connect.side_effect = RuntimeError(
            "Dummy connection failure"
        )

        with self.assertLogs(
            "twitch.managed_eventsub",
            level="ERROR",
        ):
            with self.assertRaises(
                ManagedEventSubStartupError
            ):
                await self.eventsub.start()

        self.assertTrue(
            self.eventsub._managed_worker_error
        )

        self.assert_worker_cleaned_up()

    async def test_startup_timeout(self):
        entered = threading.Event()
        cancelled = threading.Event()

        async def blocked_connection(*args, **kwargs):
            entered.set()

            try:
                await asyncio.Event().wait()

            finally:
                cancelled.set()

        self.eventsub._connect.side_effect = (
            blocked_connection
        )

        with patch(
            "twitch.managed_eventsub.STARTUP_TIMEOUT_SECONDS",
            2.0,
        ):
            with self.assertRaises(
                ManagedEventSubStartupError
            ) as raised:
                await self.eventsub.start()

        self.assertIn(
            "タイムアウト",
            str(raised.exception),
        )

        self.assertTrue(
            entered.is_set()
        )

        self.assertTrue(
            cancelled.is_set()
        )

        self.assert_worker_cleaned_up()

    async def test_startup_cancelled(self):
        entered = threading.Event()
        cancelled = threading.Event()

        async def blocked_connection(*args, **kwargs):
            entered.set()

            try:
                await asyncio.Event().wait()

            finally:
                cancelled.set()

        self.eventsub._connect.side_effect = (
            blocked_connection
        )

        task = asyncio.create_task(
            self.eventsub.start()
        )

        try:
            self.assertTrue(
                await asyncio.to_thread(
                    entered.wait,
                    5,
                )
            )

        finally:
            task.cancel()

            with self.assertRaises(
                asyncio.CancelledError
            ):
                await task

        self.assertTrue(
            cancelled.is_set()
        )

        self.assert_worker_cleaned_up()


class TestStopManagement(
    ManagedEventSubAsyncTestCase
):

    async def test_stop_success(self):
        await self.eventsub.start()

        await self.eventsub.stop()

        self.assert_worker_cleaned_up()

        self.assertTrue(
            self.eventsub._managed_shutdown_requested.is_set()
        )

    async def test_stop_before_start(self):
        with self.assertRaises(
            ManagedEventSubShutdownError
        ):
            await self.eventsub.stop()

    async def test_stop_during_startup(self):
        entered = threading.Event()
        cancelled = threading.Event()

        session = MagicMock()

        session.closed = False
        session.close = AsyncMock()

        async def blocked_connection(*args, **kwargs):
            self.eventsub._session = session

            entered.set()

            try:
                await asyncio.Event().wait()

            finally:
                cancelled.set()

        self.eventsub._connect.side_effect = (
            blocked_connection
        )

        startup_task = asyncio.create_task(
            self.eventsub.start()
        )

        try:
            self.assertTrue(
                await asyncio.to_thread(
                    entered.wait,
                    5,
                )
            )

            self.assertFalse(
                self.eventsub._startup_complete
            )

            self.assertFalse(
                startup_task.done()
            )

            await self.eventsub.stop()

            with self.assertRaises(
                ManagedEventSubStartupError
            ):
                await startup_task

        finally:
            if not startup_task.done():
                startup_task.cancel()

            await asyncio.gather(
                startup_task,
                return_exceptions=True,
            )

        self.assertTrue(
            cancelled.is_set()
        )

        session.close.assert_awaited_once()

        self.assertIsNone(
            self.eventsub._session
        )

        self.assertTrue(
            self.eventsub._managed_shutdown_requested.is_set()
        )

        self.assertFalse(
            self.eventsub._managed_worker_error
        )

        self.assertFalse(
            self.eventsub._managed_cleanup_error
        )

        self.assert_worker_cleaned_up()

    async def test_repeated_stop(self):
        await self.eventsub.start()

        await self.eventsub.stop()

        await self.eventsub.stop()

        self.assert_worker_cleaned_up()

    async def test_worker_join_timeout(self):
        thread = MagicMock(
            spec=threading.Thread
        )

        thread.is_alive.return_value = True

        self.eventsub._socket_thread = thread

        try:
            with self.assertRaises(
                ManagedEventSubShutdownError
            ):
                await self.eventsub.stop()

            thread.join.assert_called_once_with(
                THREAD_JOIN_TIMEOUT_SECONDS
            )

        finally:
            self.eventsub._socket_thread = None

    async def test_worker_error_detected(self):
        await self.eventsub.start()

        self.eventsub._managed_worker_error = True

        with self.assertRaises(
            ManagedEventSubShutdownError
        ):
            await self.eventsub.stop()

        self.assert_worker_cleaned_up()

    async def test_cleanup_error_detected(self):
        await self.eventsub.start()

        self.eventsub._managed_cleanup_error = True

        with self.assertRaises(
            ManagedEventSubShutdownError
        ):
            await self.eventsub.stop()

        self.assertFalse(
            self.eventsub._socket_thread.is_alive()
        )


class TestResourceCleanup(
    ManagedEventSubAsyncTestCase
):

    async def test_pending_tasks_cancelled(self):
        receive_cancelled = threading.Event()
        reconnect_cancelled = threading.Event()

        async def receive():
            self.eventsub._startup_complete = True

            try:
                await asyncio.Event().wait()

            finally:
                receive_cancelled.set()

        async def reconnect_handler():
            try:
                await asyncio.Event().wait()

            finally:
                reconnect_cancelled.set()

        self.eventsub._task_receive.side_effect = (
            receive
        )

        self.eventsub._task_reconnect_handler.side_effect = (
            reconnect_handler
        )

        await self.eventsub.start()

        await self.eventsub.stop()

        self.assertTrue(
            receive_cancelled.is_set()
        )

        self.assertTrue(
            reconnect_cancelled.is_set()
        )

        self.assert_worker_cleaned_up()

    async def test_websocket_and_session_closed(self):
        connection = MagicMock()
        session = MagicMock()

        connection.closed = False
        session.closed = False

        connection.close = AsyncMock()
        session.close = AsyncMock()

        self.eventsub._connection = connection
        self.eventsub._session = session

        await self.eventsub.start()

        await self.eventsub.stop()

        connection.close.assert_awaited_once()
        session.close.assert_awaited_once()

        self.assertIsNone(
            self.eventsub._connection
        )

        self.assertIsNone(
            self.eventsub._session
        )

        self.assert_worker_cleaned_up()

    async def test_reconnect_socket_closed(self):
        connection = MagicMock()
        reconnect_connection = MagicMock()

        connection.closed = False
        reconnect_connection.closed = False

        connection.close = AsyncMock()
        reconnect_connection.close = AsyncMock()

        reconnect = MagicMock()

        reconnect.connection = reconnect_connection

        self.eventsub._connection = connection
        self.eventsub._reconnect = reconnect

        await self.eventsub.start()

        await self.eventsub.stop()

        reconnect_connection.close.assert_awaited_once()
        connection.close.assert_awaited_once()

        self.assertIsNone(
            self.eventsub._reconnect
        )

        self.assert_worker_cleaned_up()

    async def test_session_closed_after_startup_failure(self):
        session = MagicMock()

        session.closed = False
        session.close = AsyncMock()

        async def failed_connection(*args, **kwargs):
            self.eventsub._session = session

            raise RuntimeError(
                "Dummy connection failure"
            )

        self.eventsub._connect.side_effect = (
            failed_connection
        )

        with self.assertLogs(
            "twitch.managed_eventsub",
            level="ERROR",
        ):
            with self.assertRaises(
                ManagedEventSubStartupError
            ):
                await self.eventsub.start()

        session.close.assert_awaited_once()

        self.assert_worker_cleaned_up()

    async def test_resource_close_timeout(self):
        connection = MagicMock()
        session = MagicMock()

        connection.closed = False
        session.closed = False

        entered = threading.Event()
        cancelled = threading.Event()

        async def blocked_close():
            entered.set()

            try:
                await asyncio.Event().wait()

            finally:
                cancelled.set()

        connection.close = AsyncMock(
            side_effect=blocked_close
        )

        session.close = AsyncMock()

        self.eventsub._connection = connection
        self.eventsub._session = session

        await self.eventsub.start()

        with patch(
            "twitch.managed_eventsub.RESOURCE_CLOSE_TIMEOUT_SECONDS",
            1.0,
        ):
            with self.assertLogs(
                "twitch.managed_eventsub",
                level="ERROR",
            ):
                with self.assertRaises(
                    ManagedEventSubShutdownError
                ):
                    await self.eventsub.stop()

        self.assertTrue(
            entered.is_set()
        )

        self.assertTrue(
            cancelled.is_set()
        )

        connection.close.assert_awaited_once()
        session.close.assert_awaited_once()

        self.assertTrue(
            self.eventsub._managed_cleanup_error
        )

        self.assertFalse(
            self.eventsub.cleanup_completed
        )

        self.assertTrue(
            self.eventsub._managed_worker_finished.is_set()
        )

        self.assertTrue(
            self.eventsub._socket_loop.is_closed()
        )

        self.assertFalse(
            self.eventsub._socket_thread.is_alive()
        )

    async def test_executor_shutdown(self):
        executor_threads = []

        async def connect(*args, **kwargs):
            thread = await asyncio.to_thread(
                threading.current_thread
            )

            executor_threads.append(thread)

        self.eventsub._connect.side_effect = connect

        await self.eventsub.start()

        self.assertEqual(
            len(executor_threads),
            1,
        )

        self.assertTrue(
            executor_threads[0].is_alive()
        )

        await self.eventsub.stop()

        self.assertFalse(
            executor_threads[0].is_alive()
        )

        self.assert_worker_cleaned_up()

    async def test_async_generator_shutdown(self):
        finalized = threading.Event()
        generators = []

        async def generator():
            try:
                yield "test"

            finally:
                finalized.set()

        async def connect(*args, **kwargs):
            instance = generator()

            generators.append(instance)

            await anext(instance)

        self.eventsub._connect.side_effect = connect

        await self.eventsub.start()

        self.assertFalse(
            finalized.is_set()
        )

        await self.eventsub.stop()

        self.assertTrue(
            finalized.is_set()
        )

        self.assert_worker_cleaned_up()


class TestThreadStartupProtection(
    ManagedEventSubAsyncTestCase
):
    """
    スレッドの生成・起動失敗時の状態管理を検証する。
    """

    async def test_thread_creation_failure(self):
        with patch(
            "twitch.managed_eventsub.threading.Thread",
            side_effect=RuntimeError(
                TEST_SENSITIVE_VALUE
            ),
        ):
            with self.assertRaises(
                ManagedEventSubStartupError
            ) as raised:
                await self.eventsub.start()

        self.assertIsNone(
            self.eventsub._socket_thread
        )

        self.assertFalse(
            self.eventsub._running
        )

        self.assertFalse(
            self.eventsub._ready
        )

        self.assertFalse(
            self.eventsub._startup_complete
        )

        self.assertTrue(
            self.eventsub._closing
        )

        self.assertTrue(
            self.eventsub._managed_start_attempted
        )

        self.assertNotIn(
            TEST_SENSITIVE_VALUE,
            str(raised.exception),
        )

    async def test_stop_after_thread_start_failure(self):
        with patch.object(
            threading.Thread,
            "start",
            side_effect=RuntimeError(
                TEST_SENSITIVE_VALUE
            ),
        ):
            with self.assertRaises(
                ManagedEventSubStartupError
            ):
                await self.eventsub.start()

        with self.assertRaises(
            ManagedEventSubShutdownError
        ) as raised:
            await self.eventsub.stop()

        self.assertIs(
            type(raised.exception),
            ManagedEventSubShutdownError,
        )

        self.assertIsNone(
            self.eventsub._socket_thread
        )

    async def test_restart_after_thread_start_failure(self):
        with patch.object(
            threading.Thread,
            "start",
            side_effect=RuntimeError(
                TEST_SENSITIVE_VALUE
            ),
        ):
            with self.assertRaises(
                ManagedEventSubStartupError
            ):
                await self.eventsub.start()

        with self.assertRaises(
            ManagedEventSubStartupError
        ):
            await self.eventsub.start()

        self.assertIsNone(
            self.eventsub._socket_thread
        )

        self.assertFalse(
            self.eventsub._running
        )


class TestCommunicationTaskFailure(
    ManagedEventSubAsyncTestCase
):
    """
    通信タスクの予期しない終了と、
    例外の安全な回収を検証する。
    """

    async def assert_task_failure(
        self,
        mode,
        expected_message,
    ):
        async def failed_receive():
            if mode == "exception":
                raise RuntimeError(
                    TEST_SENSITIVE_VALUE
                )

            if mode == "cancelled":
                raise asyncio.CancelledError()

            return

        self.eventsub._task_receive = AsyncMock(
            side_effect=failed_receive
        )

        try:
            with self.assertRaises(
                ManagedEventSubError
            ) as raised:
                await self.eventsub._socket_main()

            error = raised.exception

            self.assertIs(
                type(error),
                ManagedEventSubError,
            )

            self.assertEqual(
                str(error),
                expected_message,
            )

            formatted = "".join(
                traceback.format_exception(error)
            )

            self.assertNotIn(
                TEST_SENSITIVE_VALUE,
                str(error),
            )

            self.assertNotIn(
                TEST_SENSITIVE_VALUE,
                repr(error),
            )

            self.assertNotIn(
                TEST_SENSITIVE_VALUE,
                formatted,
            )

        finally:
            await self.eventsub._cleanup_socket_resources()

        self.assertTrue(
            all(
                task.done()
                for task in self.eventsub._tasks
            )
        )

    async def test_communication_task_exception(self):
        await self.assert_task_failure(
            "exception",
            "EventSubの通信タスクでエラーが発生しました。",
        )

    async def test_communication_task_cancelled(self):
        await self.assert_task_failure(
            "cancelled",
            "EventSubの通信タスクが予期せずキャンセルされました。",
        )

    async def test_communication_task_normal_exit(self):
        await self.assert_task_failure(
            "normal",
            "EventSubの通信タスクが予期せず終了しました。",
        )


class TestCompletedTaskCollection(
    ManagedEventSubAsyncTestCase
):
    """
    終了済み通信タスクが終了処理の対象に
    含まれることを検証する。
    """

    async def test_completed_task_exception_collected(self):
        async def failed_task():
            raise RuntimeError(
                TEST_SENSITIVE_VALUE
            )

        task = asyncio.create_task(
            failed_task()
        )

        completed = asyncio.Event()

        task.add_done_callback(
            lambda _: completed.set()
        )

        await asyncio.wait_for(
            completed.wait(),
            timeout=5,
        )

        self.assertTrue(
            task.done()
        )

        self.assertNotIn(
            task,
            asyncio.all_tasks(),
        )

        self.eventsub._tasks = [task]

        original_gather = asyncio.gather

        with patch(
            "twitch.managed_eventsub.asyncio.gather",
            wraps=original_gather,
        ) as gather:
            await self.eventsub._cleanup_socket_resources()

            gather.assert_called_once()

            self.assertIn(
                task,
                gather.call_args.args,
            )

            self.assertIs(
                gather.call_args.kwargs[
                    "return_exceptions"
                ],
                True,
            )

if __name__ == "__main__":
    unittest.main()
