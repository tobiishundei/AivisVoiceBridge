"""Offline Public OAuth → EventSub → speech integration. No account or device needed."""

import asyncio
import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import time
import threading
from types import SimpleNamespace as Obj
import unittest
from unittest.mock import AsyncMock, Mock, patch

from twitchAPI.eventsub.websocket import EventSubWebsocket

import main
from core import application, config
from twitch import public_chat
from twitch.managed_eventsub import ManagedEventSubError
from twitch.oauth import (
    DeviceAuthorization, OAuthInvalidToken, OAuthTokens, TokenValidation, TWITCH_SCOPES,
)
from twitch.twitch_client import TwitchAuthenticationError, TwitchClient
from webui import app as web
from webui.public_control import PublicControl
from core.runtime_lock import RuntimeLease, RuntimeBusy, runtime_busy


EXAMPLE = Path(__file__).resolve().parents[1] / "settings/config.json.example"
CLIENT = "testclient12345"


def event(key="one", message="こんにちは"):
    return Obj(event=Obj(
        message_id=key, chatter_user_id="98", chatter_user_name="test",
        message=Obj(text=message, fragments=[]), color="", badges=[], reply=None,
    ))


class PublicChatTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(contextlib.chdir(self.root))
        self.enterContext(patch.object(config, "__file__", str(self.root / "core/config.py")))
        self.enterContext(patch.object(public_chat, "_ROOT", self.root))
        self.enterContext(patch.dict(os.environ, {"AVB_TWITCH_PUBLIC_CLIENT_ID": CLIENT}))
        data = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        self.assertTrue(set(data).isdisjoint(
            ("client_id", "client_secret", "token_file", "channel", "scopes", "redirect_uri")))
        self.original = {**data, "client_id": "legacy-client", "client_secret": "legacy-secret",
                         "token_file": "tokens/user_token.json", "channel": "legacy",
                         "scopes": ["CHAT_READ","CHAT_EDIT","USER_READ_CHAT","USER_BOT"],
                         "redirect_uri": "http://localhost:17563"}
        data["speech"]["cooldown"] = 0
        self.path = self.root / "settings/config.json"
        self.path.parent.mkdir(mode=0o700)
        self.path.write_text(json.dumps(data), encoding="utf-8")
        self.path.chmod(0o600)
        self.config = config.load_public_config()

        self.log = Mock()
        self.tts = AsyncMock()
        self.tts.synthesize.return_value = b"test-wave"
        self.audio = AsyncMock()
        self.enterContext(patch.object(application, "setup_logger", return_value=self.log))
        self.enterContext(patch.object(application, "create_tts_engine_manager", return_value=self.tts))
        self.enterContext(patch.object(application, "create_audio_output", return_value=self.audio))
        self.validation = TokenValidation(CLIENT, "12", "test", TWITCH_SCOPES, 7200)
        self.oauth = Obj(
            client_id=CLIENT,
            request_device_code=AsyncMock(return_value=DeviceAuthorization(
                "test-private", "USER-CODE", "https://www.twitch.tv/activate",
                time.monotonic() + 300, 1)),
            wait_for_authorization=AsyncMock(return_value=OAuthTokens("test-a", "test-r", 7200)),
            validate_token=AsyncMock(return_value=self.validation),
            refresh_token=AsyncMock(return_value=OAuthTokens("test-b", "test-s", 7200)),
        )
        self.api = Mock(apply_access_token=AsyncMock(), close=AsyncMock())
        self.api.has_required_auth.return_value = True
        self.enterContext(patch.object(public_chat, "TwitchOAuthClient", return_value=self.oauth))
        self.enterContext(patch.object(public_chat, "PublicTwitch", AsyncMock(return_value=self.api)))
        self.terminal = Mock()
        self.terminal.isatty.return_value = True
        self.tty = self.enterContext(patch.object(public_chat, "open", create=True))
        self.tty.return_value.__enter__.return_value = self.terminal
        self.subs = []
        self.responses = []
        self.owner = None

        async def receive(socket):
            socket._startup_complete = True
            await asyncio.Event().wait()

        async def idle(socket):
            await asyncio.Event().wait()

        async def header(socket):
            self.owner = asyncio.get_running_loop()
            return {}

        async def post(socket, *args, **kwargs):
            await socket._build_request_header()
            return Obj(status=self.responses.pop(0) if self.responses else 202)

        async def listen(socket, channel, user, callback):
            self.subs.append((socket, channel, user, callback, asyncio.get_running_loop()))
            result = await socket._api_post_request(None, "unused")
            if result.status == 401:
                raise RuntimeError("test-private")
            socket._active_subscriptions["sub"] = {}
            return "sub"

        for name, fn in (("_connect", AsyncMock()), ("_task_receive", receive),
                         ("_task_reconnect_handler", idle), ("_api_post_request", post),
                         ("_build_request_header", header), ("listen_channel_chat_message", listen),
                         ("_handle_revocation", AsyncMock())):
            self.enterContext(patch.object(EventSubWebsocket, name, fn))

    def app(self, login=True):
        app = application.Application(self.config, login=login)
        self.addAsyncCleanup(app.stop)
        return app

    async def test_eventsub_alerts_actual_callbacks_reconnect_and_isolation(self):
        from services.alert_service import AlertSettings, ALERT_SCOPES
        from services.comment_overlay import CommentOverlay
        self.config.alerts = AlertSettings(enabled=True, chime=False, speech=False)
        self.oauth.validate_token.return_value = TokenValidation(CLIENT,"12","test",TWITCH_SCOPES + ALERT_SCOPES,7200)
        calls = {}
        async def follow(socket, broadcaster, moderator, callback):
            self.assertEqual((broadcaster,moderator),("12","12"))
            calls["follow"] = callback
            socket._active_subscriptions["follow-id"] = {}
            return "follow-id"
        async def raid(socket, callback, *, to_broadcaster_user_id):
            self.assertEqual(to_broadcaster_user_id,"12")
            calls["raid"] = callback
            socket._active_subscriptions["raid-id"] = {}
            return "raid-id"
        async def denied(*args,**kwargs):
            raise RuntimeError("fixture restricted account")
        with patch.object(EventSubWebsocket,"listen_channel_follow_v2",follow), \
             patch.object(EventSubWebsocket,"listen_channel_raid",raid), \
             patch.object(EventSubWebsocket,"listen_channel_subscribe",denied), \
             patch.object(EventSubWebsocket,"listen_channel_subscription_message",denied), \
             patch.object(EventSubWebsocket,"listen_channel_subscription_gift",denied), \
             patch.object(EventSubWebsocket,"listen_channel_cheer",denied):
            overlay = CommentOverlay()
            app = application.Application(self.config, login=True, overlay=overlay)
            self.addAsyncCleanup(app.stop)
            await app.start()
            socket = app.client._socket
            worker = self.subs[0][-1]
            states = app.client.alert_status()
            self.assertEqual(states["follow"],"receiving")
            self.assertEqual(states["raid"],"receiving")
            self.assertEqual(states["subscription"],"unavailable")
            try:
                fixture = Obj(metadata=Obj(message_id="notification-id"),event=Obj(broadcaster_user_id="12",user_name="Fixture"))
                # The socket callback schedules ingress on the owner loop;
                # its completion alone is not a dispatch-completion barrier.
                # Explicitly consume and dispatch each delivered queue item,
                # independently of the background maintenance scheduler.
                for _ in range(2):
                    await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(calls["follow"](fixture),worker))
                    item = await asyncio.wait_for(app.client._inbox.get(),3)
                    try:
                        self.assertEqual(item,(socket,fixture,"follow"))
                        await app.client._dispatch(*item)
                    finally:
                        app.client._inbox.task_done()
                    self.assertEqual(len(overlay.alert_history()),1)
                await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(socket._resubscribe(),worker))
                self.assertEqual(app.client.alert_status()["follow"],"receiving")
                await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(
                    socket._handle_revocation({"payload":{"subscription":{"id":"follow-id"}}}),worker))
                self.assertEqual(app.client.alert_status()["follow"],"revoked")
                self.assertEqual(app.client.alert_status()["raid"],"receiving")
                self.assertTrue(app.client.connection_snapshot())
                await app.client._dispatch(socket,event("chat","通常コメント"))
                await asyncio.wait_for(app.queue._queue.join(),3)
                self.assertIn("通常コメント",str(self.tts.synthesize.await_args))
            finally:
                await app.stop()

    async def test_music_posting_scope_gate_response_and_speech_filter(self):
        from twitch.oauth import MUSIC_WRITE_SCOPE
        from music.music_monitor import MUSIC_PREFIX
        self.config.music_enabled = True
        self.config.music_player = "mpv"
        self.oauth.validate_token.return_value = TokenValidation(
            CLIENT, "12", "test", TWITCH_SCOPES + (MUSIC_WRITE_SCOPE,), 7200)
        app = self.app()
        with patch("music.music_service.get_playing_music", return_value=None):
            await app.start()
            self.assertIsNotNone(app.music)
            self.assertTrue(app.client.music_permission())
            self.assertTrue(app.client.music_posting_available())
            self.api.get_user_auth_token.return_value = "test-a"
            response = Obj(status=200, json=AsyncMock(return_value={"data": [{"is_sent": True}]}))
            request = Mock()
            request.__aenter__ = AsyncMock(return_value=response)
            request.__aexit__ = AsyncMock(return_value=False)
            msg = MUSIC_PREFIX + "Fixture"
            with patch.object(app.client._session, "post", return_value=request) as post:
                self.assertTrue(await app.client.send_music_message(msg))
                self.assertEqual(post.call_args.kwargs["json"],
                    {"broadcaster_id": "12", "sender_id": "12", "message": msg})
                self.assertFalse(post.call_args.kwargs["allow_redirects"])
                response.json.return_value = {"data": [{"is_sent": False}]}
                self.assertFalse(await app.client.send_music_message(msg))
                self.assertFalse(await app.client.send_music_message("ordinary"))
                app.client._music_enabled = False
                self.assertFalse(await app.client.send_music_message(msg))
                self.assertEqual(post.call_count, 2)
            with patch.object(app.queue, "put", new_callable=AsyncMock) as queue:
                own = event("music", msg)
                own.event.chatter_user_id = "12"
                await app.client._dispatch(app.client._socket, own)
                queue.assert_not_awaited()
                ordinary = event("ordinary", "こんにちは")
                ordinary.event.chatter_user_id = "12"
                await app.client._dispatch(app.client._socket, ordinary)
                await app.client._dispatch(app.client._socket, event("other", msg))
                self.assertEqual(queue.await_count, 2)
            await app.stop()

    async def test_obs_music_integration_with_read_only_credentials(self):
        from services.comment_overlay import CommentOverlay
        self.config.music_obs_enabled = True
        self.config.music_player = "mpv"
        overlay = CommentOverlay()
        app = application.Application(self.config,login=True,overlay=overlay)
        self.addAsyncCleanup(app.stop)
        def music(title):
            return dict(player="mpv",artist="Artist",album="Album",title=title)
        with patch("music.music_service.get_playing_music",side_effect=[music("A"),music("B")]), \
             patch.object(app.music,"_monitor_loop",new_callable=AsyncMock):
            await app.start()
            self.assertFalse(app.client.music_permission())
            self.assertFalse(app.music.posting_enabled)
            self.assertIs(app.music.overlay,overlay)
            with patch.object(app.client,"send_music_message",new_callable=AsyncMock) as send:
                await app.music._poll()
                await app.music._poll()
                send.assert_not_awaited()
            self.assertEqual(overlay.snapshot()["comments"][0]["title"],"B")
            await app.stop()
            self.assertFalse(overlay.snapshot()["comments"])

    async def test_read_only_permission_and_explicit_music_authorize_route(self):
        app = self.app()
        await app.start()
        self.assertFalse(app.client.music_permission())
        self.assertFalse(app.client.music_posting_available())
        await app.stop()
        from webui import app as web
        headers = {"X-AVB-CSRF": web.CONTROL_CSRF, "Origin": "http://localhost"}
        with patch.object(web.control, "launch") as launch, web.app.test_client() as client:
            self.assertEqual(client.post("/api/public/action", headers=headers,
                json={"action": "authorize_music"}).status_code, 400)
            launch.assert_not_called()
            self.assertEqual(client.post("/api/public/action", headers=headers,
                json={"action": "authorize_music", "confirm": True}).status_code, 202)
            launch.assert_called_once_with("authorize_music")

    async def test_modes_and_no_legacy_fallback(self):
        with patch("sys.argv", ["main.py"]):
            self.assertTrue(main.parse_args().twitch_public)
        with patch("sys.argv", ["main.py", "--twitch-legacy"]):
            self.assertFalse(main.parse_args().twitch_public)
        with patch("sys.argv", ["main.py", "--twitch-login"]):
            self.assertTrue(main.parse_args().twitch_login)
        with patch("sys.argv", ["main.py", "--twitch-public", "--twitch-login"]):
            self.assertTrue(main.parse_args().twitch_login)
        for args in (["--twitch-login", "--twitch-legacy"], ["--audio-test", "--twitch-public"],
                     ["--twitch-legacy", "--twitch-public"], ["--audio-test", "--twitch-login"],
                     ["--twitch-public", "--twitch-log"]):
            with patch("sys.argv", ["main.py", *args]), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    main.parse_args()
        with patch.object(config, "protect_private_file") as protect:
            self.assertEqual(config.load_public_config().client_secret, "")
            protect.assert_not_called()
        self.path.chmod(0o644)
        with self.assertRaises(config.TwitchConfigurationError):
            config.load_public_config()
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o644)
        app = self.app(login=False)
        with self.assertRaisesRegex(TwitchAuthenticationError, "--twitch-login"):
            await app.start()
        self.tty.assert_not_called()
        self.oauth.request_device_code.assert_not_awaited()
        self.audio.start.assert_not_awaited()
        self.assertIsNone(app.music)
        self.assertEqual(self.subs, [])
        legacy = application.Application(config._make_config(self.original))
        self.assertIsInstance(legacy.client, TwitchClient)
        self.assertIsNone(legacy.music)

    async def test_release_default_and_audio_without_twitch_settings(self):
        # A release Client ID is sufficient; no environment variables or old
        # credential fields are needed. Audio testing is independent even of it.
        with patch.dict(os.environ, clear=False):
            os.environ.pop("AVB_TWITCH_PUBLIC_CLIENT_ID", None)
            with patch.object(config, "PUBLIC_CLIENT_ID", CLIENT),                  patch.object(main, "RuntimeLease", side_effect=lambda: RuntimeLease(self.root)),                  patch.object(main, "run_application", new_callable=AsyncMock) as run,                  patch("sys.argv", ["main.py"]):
                await main.async_main()
                run.assert_awaited_once()
                cfg = run.await_args.args[0]
                self.assertEqual(cfg.public_client_id, CLIENT)
                self.assertEqual(cfg.token_file, "")
            with patch.object(config, "PUBLIC_CLIENT_ID", ""),                  patch.object(main, "RuntimeLease", side_effect=lambda: RuntimeLease(self.root)),                  patch.object(main, "run_audio_test", new_callable=AsyncMock) as run,                  patch.object(config, "protect_private_file") as protect,                  patch("sys.argv", ["main.py", "--audio-test"]):
                await main.async_main()
                run.assert_awaited_once()
                cfg = run.await_args.args[0]
                self.assertIsNone(cfg.public_client_id)
                self.assertEqual(cfg.client_secret, "")
                protect.assert_not_called()
            with self.assertRaisesRegex(config.TwitchConfigurationError, "旧認証方式"):
                config.load_config()
        self.oauth.validate_token.assert_not_awaited()
        self.oauth.request_device_code.assert_not_awaited()

    async def test_login_speech_restart_and_shutdown(self):
        app = self.app()
        output = asyncio.Event()
        self.audio.output.side_effect = lambda wav: output.set()
        raw = io.StringIO()
        with contextlib.redirect_stdout(raw), contextlib.redirect_stderr(raw):
            await app.start()
        self.assertIn("USER-CODE", str(self.terminal.write.call_args_list))
        self.assertNotIn("test-private", str(self.terminal.write.call_args_list))
        self.assertNotIn("USER-CODE", raw.getvalue() + str(self.log.mock_calls))
        self.assertIsNone(app.music)
        socket, channel, user, callback, worker = self.subs[0]
        self.assertEqual((channel, user), ("12", "12"))
        self.assertIs(self.owner, asyncio.get_running_loop())
        self.assertIsNot(worker, self.owner)
        app.dictionary.dictionary["こんにちは"] = "おはよう"
        task = asyncio.create_task(app.wait())
        try:
            for item in (event(), event(), event("two", "あ" * (app.policy.max_length + 1))):
                await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(callback(item), worker))
            await asyncio.wait_for(output.wait(), 3)
            await asyncio.wait_for(app.client._inbox.join(), 3)
            await asyncio.wait_for(app.queue._queue.join(), 3)
            self.tts.synthesize.assert_awaited_once()
            self.assertEqual(self.tts.synthesize.await_args.args[0], "おはよう")
            self.audio.output.assert_awaited_once_with(b"test-wave")
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await app.stop()
        self.assertTrue(socket.cleanup_completed)
        self.audio.stop.assert_awaited_once()
        self.api.close.assert_awaited_once()
        restored = self.app(login=False)
        await restored.start()
        self.oauth.request_device_code.assert_awaited_once()
        self.assertEqual(self.api.apply_access_token.await_count, 2)
        self.assertEqual(restored.client._manager.chat_identity(), ("12", 1))
        self.assertFalse((self.root / "tokens/user_token.json").exists())

    async def test_runtime_401_rotation_and_reconnect(self):
        app = self.app()
        await app.start()
        old, _, _, callback, worker = self.subs[-1]
        self.responses.append(401)
        self.oauth.validate_token.side_effect = [OAuthInvalidToken(), self.validation]
        await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(old._resubscribe(), worker))
        self.assertEqual(old.problem, "unauthorized")
        await app.client._repair(old.problem)
        self.assertTrue(old.cleanup_completed)
        self.assertEqual(len(self.subs), 3)
        self.assertIsNot(old, self.subs[-1][0])
        self.oauth.refresh_token.assert_awaited_once_with("test-r")
        self.api.apply_access_token.assert_awaited_with("test-b")
        self.assertEqual(app.client._manager.chat_identity(), ("12", 2))
        await callback(event())
        await asyncio.sleep(0)
        self.assertTrue(app.client._inbox.empty())
        with self.assertRaises(TwitchAuthenticationError):
            await app.client._repair("unauthorized")
        self.oauth.refresh_token.assert_awaited_once()

    async def test_repeated_401_valid_token_never_rotates(self):
        app = self.app()
        self.responses.extend([401, 401])
        with self.assertRaises(TwitchAuthenticationError) as caught:
            await app.start()
        self.assertNotIn("test-private", str(caught.exception) + str(self.log.mock_calls))
        self.assertEqual(len(self.subs), 2)
        self.oauth.refresh_token.assert_not_awaited()
        await app.stop()
        self.assertTrue(all(s[0].cleanup_completed for s in self.subs))
        self.audio.stop.assert_awaited_once()

    async def test_revocation_stops_without_reauthorizing(self):
        app = self.app()
        await app.start()
        socket, _, _, _, worker = self.subs[-1]
        data = {"payload": {"subscription": {"id": "sub"}}}
        await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(
            socket._handle_revocation(data), worker))
        with self.assertRaisesRegex(TwitchAuthenticationError, "購読"):
            await asyncio.wait_for(app.wait(), 3)
        self.assertTrue(socket.cleanup_completed)
        self.assertEqual(len(self.subs), 1)
        self.oauth.refresh_token.assert_not_awaited()
        self.oauth.request_device_code.assert_awaited_once()

    async def test_lock_loss_blocks_dispatch_and_subscription(self):
        app = self.app()
        await app.start()
        socket, _, _, _, worker = self.subs[-1]
        (self.root / "tokens/public/token.lock").unlink()
        self.assertIsNone(app.client._manager.chat_identity())
        await app.client._dispatch(socket, event())
        self.assertTrue(app.queue.empty())
        with self.assertRaises(ManagedEventSubError):
            await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(
                socket._build_request_header(), worker))
        self.oauth.refresh_token.assert_not_awaited()

    async def test_no_terminal_prevents_device_request_and_audio(self):
        self.terminal.isatty.return_value = False
        app = self.app()
        with self.assertRaisesRegex(TwitchAuthenticationError, "対話端末"):
            await app.start()
        self.oauth.request_device_code.assert_not_awaited()
        self.audio.start.assert_not_awaited()
        await app.stop()
        self.assertIsNone(app.client._root_fd)
        self.assertIsNone(app.client._session)

    async def test_interrupted_persistence_blocks_audio_and_retries_only_save(self):
        from core.secure_storage import SecureStorageUnsafeError
        from twitch.public_token_storage import PublicTokenStorage

        app = self.app()
        with patch.object(PublicTokenStorage, "save_stored_token",
                          side_effect=SecureStorageUnsafeError("test-private")):
            with self.assertRaises(TwitchAuthenticationError):
                await app.start()
        self.assertIsNone(app.client._manager.chat_identity())
        self.audio.start.assert_not_awaited()
        self.api.apply_access_token.assert_not_awaited()
        with patch.object(app.client, "_confirm_save", AsyncMock()) as review:
            await asyncio.wait_for(app.stop(), 2)
            review.assert_awaited_once()
        self.oauth.request_device_code.assert_awaited_once()
        self.oauth.wait_for_authorization.assert_awaited_once()
        self.oauth.validate_token.assert_not_awaited()
        self.oauth.refresh_token.assert_not_awaited()
        self.api.apply_access_token.assert_not_awaited()
        self.assertIsNone(app.client._manager)


class WebControlTests(unittest.IsolatedAsyncioTestCase):
    setUp = PublicChatTests.setUp
    async def _until(self, predicate):
        async with asyncio.timeout(5):
            while not predicate():
                await asyncio.sleep(0.02)

    def _controller(self):
        control = PublicControl(self.root)
        self.addCleanup(control.shutdown)
        return control

    async def test_web_combined_alert_auth_and_local_test_audio(self):
        from services.alert_service import ALERT_SCOPES
        from twitch.oauth import MUSIC_WRITE_SCOPE
        from services.alert_service import notification_chime
        control = self._controller()
        self.enterContext(patch.object(web,"control",control))
        self.oauth.validate_token.return_value = TokenValidation(CLIENT,"12","test",TWITCH_SCOPES + (MUSIC_WRITE_SCOPE,) + ALERT_SCOPES,7200)
        base = "http://127.0.0.1:17564"
        headers = {"Origin":base,"X-AVB-CSRF":web.CONTROL_CSRF}
        http = web.app.test_client()
        def state():
            return http.get("/api/public/status",base_url=base,headers=headers).json
        def action(name,**extra):
            return http.post("/api/public/action",base_url=base,headers=headers,json={"action":name,**extra})
        self.assertEqual(action("authorize_all",confirm=True).status_code,202)
        await self._until(lambda: state()["phase"]=="idle")
        self.assertTrue(state()["saved"])
        self.assertIn("配信イベント",state()["message"])
        self.assertEqual(action("start").status_code,202)
        await self._until(lambda: state()["receiving"])
        self.assertTrue(state()["music_permission"])
        self.assertEqual(http.post("/api/obs/test-alert",base_url=base,headers=headers,json={"event":"raid"}).status_code,200)
        await self._until(lambda: self.audio.output.await_count==2)
        self.assertEqual(self.audio.output.await_args_list[0].args[0],notification_chime())
        self.assertIn("テスト通知",self.tts.synthesize.await_args.args[0])
        self.assertTrue(state()["alert_history"][0]["test"])
        self.assertEqual(action("stop").status_code,202)
        await self._until(lambda: state()["phase"]=="idle")
        self.assertEqual(len(state()["alert_history"]),1)
        self.assertEqual(http.post("/api/obs/test-alert",base_url=base,headers=headers,json={"event":"raid"}).status_code,409)

    async def test_web_auth_start_stop_and_local_disconnect(self):
        control = self._controller()
        self.enterContext(patch.object(web, "control", control))
        self.enterContext(patch.object(web, "CONFIG_PATH", self.path))
        self.enterContext(patch.object(web, "CONFIG_BACKUP_PATH", self.root/"settings/config.json.backup"))
        self.enterContext(patch.object(web, "DICTIONARIES_ROOT", self.root/"dictionaries"))
        http = web.app.test_client()
        origin = "http://127.0.0.1:17564"
        headers = {"Origin": origin, "X-AVB-CSRF": web.CONTROL_CSRF}
        def state():
            response = http.get("/api/public/status", base_url=origin, headers=headers)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            return response.json
        def act(action, **args):
            return http.post("/api/public/action", base_url=origin,
                             headers=headers, json={"action": action, **args})
        page=http.get("/", base_url=origin)
        self.assertEqual(page.status_code, 200)
        self.assertIn('public-authorize',page.text)
        self.assertNotIn("旧認証方式の設定（互換用）", page.text)
        self.assertNotIn('test-private',page.text)
        self.assertFalse(state()["saved"])
        self.assertEqual(http.get("/api/public/status",base_url=origin).status_code,403)
        self.assertEqual(http.post("/api/public/action",base_url=origin,
                                   headers={**headers,"Origin":"https://invalid.example"},
                                   json={"action":"authorize"}).status_code,403)
        self.assertEqual(http.get("/",base_url="http://invalid.example").status_code,403)
        with RuntimeLease(self.root):
            self.assertTrue(state()["external"])
            self.assertEqual(act("authorize").status_code,409)
        gate = threading.Event()
        async def grant(*args):
            while not gate.is_set():
                await asyncio.sleep(0.02)
            return OAuthTokens("test-a","test-r",7200)
        self.oauth.wait_for_authorization.side_effect=grant
        self.assertEqual(act("authorize").status_code,202)
        await self._until(lambda: state()["code"] == "USER-CODE")
        self.assertNotIn("test-private",json.dumps(state()))
        self.assertEqual(act("start").status_code,409)
        with self.assertRaises(RuntimeBusy):
            RuntimeLease(self.root)
        gate.set()
        await self._until(lambda: state()["phase"]=="idle")
        self.assertTrue(state()["saved"])
        self.assertEqual(state()["login"],"test")
        self.assertFalse(state()["receiving"])
        self.assertIsNone(state()["code"])
        self.tty.assert_not_called()
        self.audio.start.assert_not_awaited()
        legacy=self.root/"tokens/user_token.json"
        legacy.write_bytes(b"legacy-placeholder")
        legacy.chmod(0o640)
        before=legacy.stat()
        for index in range(2):
            self.assertEqual(act("start").status_code,202)
            await self._until(lambda: state()["receiving"])
            self.assertEqual(state()["login_live"],"test")
            socket, channel, user, callback, loop = self.subs[-1]
            self.assertEqual((channel,user),("12","12"))
            await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(callback(event(str(index))),loop))
            await self._until(lambda: self.audio.output.await_count==index+1)
            self.assertEqual(act("stop").status_code,202)
            await self._until(lambda: state()["phase"]=="idle")
            self.assertFalse(state()["external"])
            self.assertFalse(state()["receiving"])
            self.assertTrue(socket.cleanup_completed)
        self.oauth.request_device_code.assert_awaited_once()
        self.assertFalse(runtime_busy(self.root))
        self.assertEqual(act("disconnect").status_code,400)
        validate_calls=self.oauth.validate_token.await_count
        self.assertEqual(act("disconnect",confirm=True).status_code,202)
        await self._until(lambda: state()["phase"]=="idle")
        self.assertFalse(state()["saved"],state()["message"])
        self.assertIn("解除",state()["message"])
        self.assertEqual(self.oauth.validate_token.await_count,validate_calls)
        self.assertEqual(legacy.read_bytes(),b"legacy-placeholder")
        self.assertEqual(legacy.stat().st_mode,before.st_mode)
        self.assertFalse((self.root/"tokens/public/user_token.json").exists())
        self.assertEqual(self.tts.synthesize.await_count,2)

    async def test_web_cancel_and_retry(self):
        control=self._controller()
        async def wait(*args):
            await asyncio.Event().wait()
        self.oauth.wait_for_authorization.side_effect=wait
        control.launch("authorize")
        await self._until(lambda: control.state()["code"] is not None)
        self.assertTrue(control.stop())
        self.assertFalse(control.stop())
        await self._until(lambda: control.state()["phase"]=="idle")
        self.assertIsNone(control.state()["code"])
        self.assertFalse(control.state()["saved"])
        self.oauth.wait_for_authorization.side_effect=None
        control.launch("authorize")
        await self._until(lambda: control.state()["phase"]=="idle")
        self.assertTrue(control.state()["saved"])


    async def test_web_pending_save_keeps_owner_until_explicit_retry(self):
        from core.secure_storage import SecureStorageUnsafeError
        from twitch.public_token_storage import PublicTokenStorage
        control = self._controller()
        with patch.object(PublicTokenStorage, "save_stored_token",
                          side_effect=SecureStorageUnsafeError("synthetic")):
            control.launch("authorize")
            await self._until(lambda: control.state()["phase"]=="save_pending")
            with self.assertRaises(RuntimeBusy):
                RuntimeLease(self.root)
            self.assertFalse(control.stop())
            self.assertIsNone(control.state()["code"])
        self.assertTrue(control.retry_save())
        await self._until(lambda: control.state()["phase"]=="idle")
        self.assertTrue(control.state()["saved"])
        self.assertFalse(runtime_busy(self.root))
        self.oauth.request_device_code.assert_awaited_once()
        self.oauth.refresh_token.assert_not_awaited()
        self.assertFalse(control.retry_save())

    async def test_web_permission_repair_requires_confirmation_and_preserves_legacy(self):
        import stat
        from webui import app as web
        control = self._controller()
        self.enterContext(patch.object(web, "control", control))
        http = web.app.test_client()
        origin = "http://127.0.0.1:17564"
        headers = {"Origin": origin, "X-AVB-CSRF": web.CONTROL_CSRF}
        def state():
            return http.get("/api/public/status", base_url=origin, headers=headers).json
        def act(**args):
            return http.post("/api/public/action", base_url=origin, headers=headers,
                             json={"action": "repair_permissions", **args})
        tokens = self.root/"tokens"
        self.assertFalse(tokens.exists())
        self.assertFalse(state()["storage_error"])
        self.assertIsNone(state()["repair_mode"])
        tokens.mkdir()
        tokens.chmod(0o775)
        legacy = tokens/"user_token.json"
        legacy.write_bytes(b"legacy-placeholder")
        legacy.chmod(0o640)
        before = legacy.stat()
        self.assertEqual(state()["repair_mode"], 0o775)
        self.assertIn("0775", state()["storage_message"])
        self.assertEqual(stat.S_IMODE(tokens.stat().st_mode), 0o775)
        self.assertEqual(act(expected_mode=0o775).status_code, 400)
        self.assertEqual(act(confirm=True, expected_mode=0o770).status_code, 409)
        with RuntimeLease(self.root):
            self.assertEqual(act(confirm=True, expected_mode=0o775).status_code, 409)
        self.assertEqual(stat.S_IMODE(tokens.stat().st_mode), 0o775)
        self.assertEqual(act(confirm=True, expected_mode=0o775).status_code, 202)
        self.assertEqual(stat.S_IMODE(tokens.stat().st_mode), 0o755)
        self.assertFalse(state()["storage_error"])
        self.assertIsNone(state()["repair_mode"])
        self.assertIn("0755", state()["message"])
        self.assertFalse((tokens/"public").exists())
        self.assertEqual(legacy.read_bytes(), b"legacy-placeholder")
        self.assertEqual((legacy.stat().st_ino, legacy.stat().st_mode, legacy.stat().st_mtime_ns),
                         (before.st_ino, before.st_mode, before.st_mtime_ns))
        self.oauth.request_device_code.assert_not_awaited()
        self.oauth.validate_token.assert_not_awaited()
        self.assertEqual(act(confirm=True, expected_mode=0o775).status_code, 409)

    async def test_web_permission_repair_rejects_links_and_unsafe_modes(self):
        import stat
        from webui.public_control import ControlError
        c = self._controller()
        tokens = self.root/"tokens"
        tokens.mkdir(mode=0o700)
        tokens.chmod(0o777)
        self.assertTrue(c.state()["storage_error"])
        self.assertIsNone(c.state()["repair_mode"])
        with self.assertRaises(ControlError):
            c.repair_permissions(0o775)
        self.assertEqual(stat.S_IMODE(tokens.stat().st_mode), 0o777)
        tokens.chmod(0o770)
        self.assertEqual(c.state()["repair_mode"], 0o770)
        c.repair_permissions(0o770)
        self.assertEqual(stat.S_IMODE(tokens.stat().st_mode), 0o750)
        public = tokens/"public"
        public.mkdir()
        public.chmod(0o755)
        self.assertTrue(c.state()["storage_error"])
        self.assertIsNone(c.state()["repair_mode"])
        self.assertIn("tokens/public", c.state()["storage_message"])
        with self.assertRaises(ControlError):
            c.repair_permissions(0o770)
        public.rmdir()
        destination = self.root/"original-tokens"
        tokens.rename(destination)
        destination.chmod(0o775)
        tokens.symlink_to(destination, target_is_directory=True)
        self.assertTrue(c.state()["storage_error"])
        self.assertIsNone(c.state()["repair_mode"])
        with self.assertRaises(ControlError):
            c.repair_permissions(0o775)
        self.assertEqual(stat.S_IMODE(destination.stat().st_mode), 0o775)

    async def test_quiet_access_logging_is_limited_to_successful_polling(self):
        from webui.app import QuietPollingRequestHandler
        from werkzeug.serving import WSGIRequestHandler
        handler = QuietPollingRequestHandler.__new__(QuietPollingRequestHandler)
        with patch.object(WSGIRequestHandler, "log_request") as parent:
            handler.command = "GET"
            handler.path = "/api/public/status"
            handler.log_request(200, "-")
            parent.assert_not_called()
            handler.log_request(403, "-")
            parent.assert_called_once_with(403, "-")
            parent.reset_mock()
            handler.log_request(500, "-")
            parent.assert_called_once_with(500, "-")
            parent.reset_mock()
            handler.command = "POST"
            handler.path = "/api/public/action"
            handler.log_request(202, "-")
            parent.assert_called_once_with(202, "-")
            parent.reset_mock()
            handler.command = "GET"
            handler.path = "/"
            handler.log_request(200, "-")
            parent.assert_called_once_with(200, "-")
            parent.reset_mock()
            del handler.path
            handler.log_request(400, "-")
            parent.assert_called_once_with(400, "-")
