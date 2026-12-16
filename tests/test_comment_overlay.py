"""OBS original-comment display and playback synchronization; synthetic only."""
import asyncio
import time
import unittest
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, Mock, patch
from models.chat_message import ChatMessage
from services.comment_overlay import CommentOverlay, MAX_COMMENTS, OverlaySettings
from twitch.handlers.chat_handler import ChatHandler


def event(body, chatter="42"):
    return Obj(event=Obj(chatter_user_id=chatter, chatter_user_name="Viewer",
                         message=Obj(text=body, fragments=[]), color="#33aaff",
                         badges=[], reply=None))


class OverlayTests(unittest.IsolatedAsyncioTestCase):
    async def test_original_and_skipped_visible_automatic_music_excluded(self):
        overlay = CommentOverlay()
        overlay.begin(True)
        queue = Obj(put=AsyncMock())
        dictionary = Obj(process=Mock(return_value="transformed"))
        policy = Obj(should_read=Mock(side_effect=[(True, "ok"), (False, "skip")]))
        handler = ChatHandler(Mock(), queue, dictionary, policy, overlay=overlay)
        handler.music_sender_id = "42"
        await handler.on_chat(event("🎵 Now Playing: Fixture"))
        await handler.on_chat(event("原文 <script>"))
        await handler.on_chat(event("省略対象"))
        snapshot = overlay.snapshot()
        self.assertEqual([r["text"] for r in snapshot["comments"]], ["原文 <script>", "省略対象"])
        self.assertEqual(queue.put.await_count, 1)
        message = queue.put.await_args.args[0]
        self.assertEqual(message.text, "transformed")
        self.assertEqual(message.display_text, "原文 <script>")
        self.assertIsNone(snapshot["active_id"])

    async def test_active_evicted_pinned_stop_and_no_inexact_highlight(self):
        overlay = CommentOverlay()
        overlay.begin(True)
        first = ChatMessage("u", "name", "first", color="bad")
        overlay.observe(first)
        for i in range(MAX_COMMENTS+2):
            overlay.observe(ChatMessage("u", "name", str(i)))
        overlay.playing(first)
        snapshot = overlay.snapshot()
        self.assertEqual(snapshot["active_id"], first.display_id)
        self.assertEqual(len(snapshot["comments"]), MAX_COMMENTS)
        self.assertEqual(snapshot["comments"][0]["text"], "first")
        self.assertEqual(snapshot["comments"][0]["color"], "#a5b4fc")
        overlay.finished(ChatMessage("u", "other", "other"))
        self.assertEqual(overlay.snapshot()["active_id"], first.display_id)
        overlay.finished(first)
        self.assertIsNone(overlay.snapshot()["active_id"])
        overlay.end()
        self.assertEqual(overlay.snapshot(), dict(running=False,synchronized=False,emphasis_ids=[],active_id=None,comments=[], settings=OverlaySettings().to_dict()))
        overlay.begin(False)
        overlay.observe(first)
        overlay.playing(first)
        self.assertIsNone(overlay.snapshot()["active_id"])
        self.assertEqual(len(overlay.snapshot()["comments"]),1)

    async def test_expiry_and_active_rescue(self):
        overlay = CommentOverlay()
        overlay.begin(True)
        msg = ChatMessage("a","name","old")
        with patch("services.comment_overlay.time.monotonic",return_value=0):
            overlay.observe(msg)
        with patch("services.comment_overlay.time.monotonic",return_value=121):
            self.assertFalse(overlay.snapshot()["comments"])
            overlay.playing(msg)
            self.assertEqual(overlay.snapshot()["comments"][0]["id"],msg.display_id)
            overlay.finished(msg)
            self.assertFalse(overlay.snapshot()["comments"])

    async def test_worker_only_highlights_on_audio_start_and_clears_on_exception(self):
        from speech.worker import SpeechWorker
        overlay = CommentOverlay()
        overlay.begin(True)
        msg = ChatMessage("u","name","text")
        overlay.observe(msg)
        synthesizing, synth_ready, audio_ready, playing, release = [asyncio.Event() for _ in range(5)]
        async def synth(*args):
            synthesizing.set()
            await synth_ready.wait()
            return b"wave"
        async def output(wav, *, on_started):
            audio_ready.set()
            await playing.wait()
            on_started()
            await release.wait()
            raise RuntimeError("test failure")
        worker = SpeechWorker(Mock(), Mock(), Obj(get_profile=Mock(return_value=Obj(
            name="default", backend="voicevox", speaker=8))), Obj(synthesize=synth),
            Obj(output=output, supports_playback_sync=True), overlay=overlay)
        task = asyncio.create_task(worker._handle_message(msg))
        try:
            await asyncio.wait_for(synthesizing.wait(),1)
            self.assertIsNone(overlay.snapshot()["active_id"])
            synth_ready.set()
            await asyncio.wait_for(audio_ready.wait(),1)
            self.assertIsNone(overlay.snapshot()["active_id"])
            playing.set()
            await asyncio.sleep(0)
            self.assertEqual(overlay.snapshot()["active_id"],msg.display_id)
            release.set()
            with self.assertRaises(RuntimeError):
                await task
            self.assertIsNone(overlay.snapshot()["active_id"])
        finally:
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)

    async def test_parent_receives_matching_start_only_once(self):
        from audio.persistent_output import PersistentAudioOutput
        import queue
        output = PersistentAudioOutput("fixture")
        output._started = True
        output._process = Mock(is_alive=Mock(return_value=True))
        output._command_queue = queue.Queue()
        output._event_queue = queue.Queue()
        for kind,item in [("started","wrong"),("started","item"),("started","item"),("completed","item")]:
            output._event_queue.put(dict(type=kind,id=item,when=time.monotonic()))
        started = Mock()
        with patch("audio.persistent_output.uuid.uuid4",return_value=Obj(hex="item")):
            await output.output(b"wave",on_started=started)
        started.assert_called_once()
        self.assertEqual(output._command_queue.get_nowait()["id"],"item")

    async def test_real_callback_uses_dac_times_and_no_announcement_for_invalid_wav(self):
        from audio.persistent_player import PersistentPlayer, SAMPLE_RATE
        from tests.test_persistent_audio import wav_bytes
        import numpy as np
        import queue
        player = PersistentPlayer(queue.Queue(),queue.Queue(),"fixture",Mock())
        player._handle_play_command(dict(id="ok",wav=wav_bytes([1000]*240)))
        buffer = np.zeros((480,2),dtype=np.float32)
        with patch("audio.persistent_player.time.monotonic",return_value=10):
            player._audio_callback(buffer,len(buffer),Obj(outputBufferDacTime=51.25,currentTime=51),None)
        player._send_completed_events()
        started,ended = player.event_queue.get_nowait(),player.event_queue.get_nowait()
        self.assertEqual((started["type"],ended["type"]),("started","completed"))
        self.assertAlmostEqual(started["when"],10.25)
        self.assertAlmostEqual(ended["when"],10.25+240/SAMPLE_RATE)
        player._handle_play_command(dict(id="bad",wav=b"invalid"))
        self.assertEqual(player.event_queue.get_nowait()["type"],"playback_error")
        self.assertTrue(player.playback_events.empty())


class OverlayAPITests(unittest.TestCase):
    def test_local_read_only_separate_token_and_privacy_headers(self):
        from webui import app as web
        from webui.public_control import PublicControl
        control = PublicControl()
        control.overlay.begin(True)
        control.overlay.observe(ChatMessage("private-user-id","Name","<script>alert(1)</script>"))
        base = "http://127.0.0.1:17564"
        with patch.object(web,"control",control),web.app.test_client() as client:
            page=client.get("/obs/comments",base_url=base)
            self.assertEqual(page.status_code,200)
            self.assertIn("default-src 'none'",page.headers["Content-Security-Policy"])
            self.assertEqual(page.headers["Cache-Control"],"no-store")
            html=page.get_data(as_text=True)
            self.assertIn(web.OVERLAY_CSRF,html)
            self.assertNotIn(web.CONTROL_CSRF,html)
            self.assertNotIn("alert(1)",html)
            h={"X-AVB-Overlay":web.OVERLAY_CSRF}
            self.assertEqual(client.get("/api/obs/comments",base_url=base).status_code,403)
            self.assertEqual(client.get("/api/obs/comments",base_url="http://external.invalid",headers=h).status_code,403)
            self.assertEqual(client.get("/api/obs/comments",base_url=base,headers={**h,"Origin":"http://external.invalid"}).status_code,403)
            data=client.get("/api/obs/comments",base_url=base,headers=h).json
            self.assertEqual(data["comments"][0]["text"],"<script>alert(1)</script>")
            self.assertNotIn("private-user-id",str(data))
            self.assertEqual(client.post("/api/public/action",base_url=base,
                headers={**h,"Origin":base},json={"action":"start"}).status_code,403)
            control.overlay.end()
            self.assertFalse(client.get("/api/obs/comments",base_url=base,headers=h).json["comments"])


    def test_save_settings_requires_control_and_preserves_config(self):
        from webui import app as web
        from webui.public_control import PublicControl
        control = PublicControl()
        settings = OverlaySettings(max_comments=1, duration=0, font_size=30, opacity=0,
                                   theme="light", highlight="pink")
        base = "http://127.0.0.1:17564"
        data = settings.to_dict()
        config = {"other": "fixture", "obs_overlay": {"future": True}}
        with patch.object(web,"control",control), patch.object(web,"load_config",return_value=config), \
             patch.object(web,"save_config") as save, patch.object(web,"render_index",return_value="result") as render, \
             web.app.test_client() as client:
            self.assertEqual(client.post("/save-obs-settings",base_url=base,data=data).status_code,403)
            self.assertEqual(client.post("/save-obs-settings",base_url=base,
                headers={"Origin":"http://external.invalid"},
                data={**data,"obs_csrf":web.CONTROL_CSRF}).status_code,403)
            client.post("/save-obs-settings",base_url=base,headers={"Origin":base},
                        data={**data,"font_size":41,"obs_csrf":web.CONTROL_CSRF})
            save.assert_not_called()
            self.assertFalse(render.call_args.kwargs["save_result"]["success"])
            response = client.post("/save-obs-settings",base_url=base,headers={"Origin":base},
                        data={**data,"obs_csrf":web.CONTROL_CSRF})
            self.assertEqual(response.status_code,200)
            self.assertTrue(render.call_args.kwargs["save_result"]["success"])
            save.assert_called_once_with({"other":"fixture","obs_overlay":{"future":True,**data}})
            self.assertEqual(control.overlay.snapshot()["settings"],data)

    def test_clear_requires_control_confirmation(self):
        from webui import app as web
        from webui.public_control import PublicControl
        control = PublicControl()
        control.overlay.begin(True)
        msg = ChatMessage("u","name","pending")
        control.overlay.observe(msg)
        base = "http://127.0.0.1:17564"
        with patch.object(web,"control",control), web.app.test_client() as client:
            self.assertEqual(client.post("/api/obs/clear",base_url=base,
                headers={"X-AVB-Overlay":web.OVERLAY_CSRF},json={"confirm":True}).status_code,403)
            h={"X-AVB-CSRF":web.CONTROL_CSRF,"Origin":base}
            self.assertEqual(client.post("/api/obs/clear",base_url=base,headers=h,json={}).status_code,400)
            self.assertTrue(control.overlay.snapshot()["comments"])
            self.assertEqual(client.post("/api/obs/clear",base_url=base,headers=h,json={"confirm":True}).status_code,200)
            control.overlay.playing(msg)
            self.assertFalse(control.overlay.snapshot()["comments"])
            self.assertTrue(control.overlay.snapshot()["running"])
            fresh = ChatMessage("u","name","fresh")
            control.overlay.observe(fresh)
            control.overlay.playing(fresh)
            self.assertEqual(control.overlay.snapshot()["active_id"],fresh.display_id)


class OverlaySettingsTests(unittest.TestCase):
    def test_config_compatibility_and_bounds(self):
        import json
        from pathlib import Path
        from core.config import _make_config
        cfg = json.loads((Path(__file__).resolve().parents[1]/"settings/config.json.example").read_text())
        cfg.pop("obs_overlay",None)
        self.assertEqual(_make_config(cfg,include_legacy=False).obs_overlay,OverlaySettings())
        cfg["obs_overlay"] = {"max_comments":True,"duration":-1,"font_size":35,"theme":"invalid"}
        self.assertEqual(_make_config(cfg,include_legacy=False).obs_overlay,OverlaySettings(font_size=35))
        with self.assertRaises(ValueError):
            OverlaySettings.from_mapping(cfg["obs_overlay"],strict=True)
        cfg["obs_overlay"] = OverlaySettings(duration=0,max_comments=1,opacity=0,theme="light").to_dict()
        self.assertEqual(_make_config(cfg,include_legacy=False).obs_overlay.to_dict(),cfg["obs_overlay"])

    def test_live_settings_active_priority_and_no_time_limit(self):
        overlay = CommentOverlay()
        overlay.begin(True)
        overlay.configure(OverlaySettings(max_comments=1,duration=0))
        first = ChatMessage("u","name","first")
        with patch("services.comment_overlay.time.monotonic",return_value=0):
            overlay.observe(first)
            for i in range(15):
                overlay.observe(ChatMessage("u","name",str(i)))
        with patch("services.comment_overlay.time.monotonic",return_value=601):
            overlay.playing(first)
            self.assertEqual([r["text"] for r in overlay.snapshot()["comments"]],["first"])
            overlay.finished(first)
            self.assertEqual([r["text"] for r in overlay.snapshot()["comments"]],["14"])
            overlay.configure(OverlaySettings(max_comments=12,duration=600))
            self.assertFalse(overlay.snapshot()["comments"])
        overlay.end()
        overlay.begin(True)
        self.assertEqual(overlay.snapshot()["settings"]["max_comments"],12)


class AlertPresentationTests(unittest.TestCase):
    def test_timed_emphasis_without_affecting_actual_playback(self):
        overlay = CommentOverlay()
        overlay.begin(True)
        with patch("services.comment_overlay.time.monotonic",return_value=10):
            music = overlay.observe_music({"title":"Fixture"})
            alert = overlay.test_alert("raid")
            msg = ChatMessage("u","name","hello")
            overlay.observe(msg)
            overlay.playing(msg)
            self.assertEqual(overlay.snapshot()["emphasis_ids"],[music,alert])
        with patch("services.comment_overlay.time.monotonic",return_value=14):
            self.assertEqual(overlay.snapshot()["emphasis_ids"],[alert])
            self.assertEqual(overlay.snapshot()["active_id"],msg.display_id)
        with patch("services.comment_overlay.time.monotonic",return_value=16):
            data = overlay.snapshot()
            self.assertEqual(data["emphasis_ids"],[])
            self.assertEqual(data["active_id"],msg.display_id)
            self.assertEqual(len(data["comments"]),3)
            self.assertTrue(data["comments"][1]["test"])
            overlay.finished(msg)
            self.assertIsNone(overlay.snapshot()["active_id"])
        overlay.end()
        self.assertIsNone(overlay.test_alert("follow"))
        self.assertEqual(overlay.snapshot()["emphasis_ids"],[])

    def test_width_bounds_and_old_config(self):
        settings = OverlaySettings.from_mapping({"theme":"light"})
        self.assertEqual((settings.width_mode,settings.normal_width,settings.expanded_width),("full",300,350))
        data = {**settings.to_dict(),"normal_width":400,"expanded_width":350}
        with self.assertRaises(ValueError):
            OverlaySettings.from_mapping(data,strict=True)
        self.assertEqual(OverlaySettings.from_mapping(data).expanded_width,400)

    def test_test_alert_api_requires_control_and_running(self):
        from webui import app as web
        from webui.public_control import PublicControl
        control = PublicControl()
        base = "http://127.0.0.1:17564"
        h = {"X-AVB-CSRF":web.CONTROL_CSRF,"Origin":base}
        with patch.object(web,"control",control),web.app.test_client() as client:
            def post(body,headers=h):
                return client.post("/api/obs/test-alert",base_url=base,headers=headers,json=body)
            self.assertEqual(post({"event":"follow"},{}).status_code,403)
            self.assertEqual(post({"event":"follow"},{**h,"Origin":"http://external.invalid"}).status_code,403)
            self.assertEqual(post({"event":[]}).status_code,400)
            self.assertEqual(post({"event":"follow"}).status_code,409)
            control.overlay.begin(True)
            with patch.object(control,"test_alert",side_effect=control.overlay.test_alert):
                for event in ("follow","subscription","gift","raid","bits"):
                    self.assertEqual(post({"event":event}).status_code,200)
            data = control.overlay.snapshot()
            self.assertEqual(len(data["comments"]),5)
            self.assertTrue(all(r["test"] and r["kind"]=="alert" for r in data["comments"]))
            self.assertIsNone(data["active_id"])
            self.assertEqual(len(data["emphasis_ids"]),5)
