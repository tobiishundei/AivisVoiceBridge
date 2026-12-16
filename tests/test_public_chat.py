"""Offline Public OAuth → EventSub → speech integration. No account or device needed."""

import asyncio
import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import time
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
        self.original = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        data = self.original.copy()
        for key in ("client_id", "client_secret", "token_file", "channel", "scopes", "redirect_uri"):
            del data[key]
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
        self.music = self.enterContext(patch.object(application, "MusicService"))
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

    async def test_modes_and_no_legacy_fallback(self):
        with patch("sys.argv", ["main.py"]):
            self.assertFalse(main.parse_args().twitch_public)
        with patch("sys.argv", ["main.py", "--twitch-public", "--twitch-login"]):
            self.assertTrue(main.parse_args().twitch_login)
        for args in (["--twitch-login"], ["--audio-test", "--twitch-public"],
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
        self.music.assert_not_called()
        self.assertEqual(self.subs, [])
        legacy = application.Application(config._make_config(self.original))
        self.assertIsInstance(legacy.client, TwitchClient)
        self.music.assert_called_once()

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
        self.music.assert_not_called()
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
