"""Offline tests for live-notification payloads, settings, priority and auth."""
import io
import unittest
import wave
from types import SimpleNamespace as Obj
from unittest.mock import Mock, AsyncMock, patch

from models.chat_message import ChatMessage
from services.alert_service import AlertService, AlertSettings, ALERT_SCOPES, notification_chime
from services.comment_overlay import CommentOverlay
from speech.queue import SpeechQueue
from speech.worker import SpeechWorker
from twitch.oauth import TwitchOAuthClient, TWITCH_SCOPES, MUSIC_WRITE_SCOPE


def event(key, **fields):
    return Obj(metadata=Obj(message_id=key), event=Obj(**fields))


class AlertTests(unittest.IsolatedAsyncioTestCase):
    async def test_synthetic_and_real_events_dedup_and_anonymous(self):
        overlay = CommentOverlay()
        overlay.begin(True)
        queue = SpeechQueue()
        service = AlertService(AlertSettings(enabled=True), queue, overlay, Mock())
        self.assertTrue(await service.receive("follow", event("f", broadcaster_user_id="12", user_name="test"), "12"))
        self.assertFalse(await service.receive("follow", event("f", broadcaster_user_id="12", user_name="test"), "12"))
        self.assertFalse(await service.receive("follow", event("other", broadcaster_user_id="99", user_name="outside"), "12"))
        self.assertFalse(await service.receive("subscription", event("s", broadcaster_user_id="12", user_name="gifted", is_gift=True), "12"))
        self.assertTrue(await service.receive("gift", event("g", broadcaster_user_id="12", user_name="secret", is_anonymous=True, total=3), "12"))
        self.assertTrue(await service.receive("raid", event("r", to_broadcaster_user_id="12", from_broadcaster_user_name="raid", viewers=18), "12"))
        self.assertTrue(await service.receive("bits", event("b", broadcaster_user_id="12", is_anonymous=True, user_name=None, bits=100, message="untrusted text"), "12"))
        self.assertTrue(await service.receive("resubscription", event("m", broadcaster_user_id="12", user_name="member", cumulative_months=3), "12"))
        self.assertTrue(await service.test("subscription"))
        rows = overlay.alert_history()
        self.assertEqual([row["event"] for row in rows],["follow","gift","raid","bits","subscription","subscription"])
        self.assertEqual(rows[1]["name"],"匿名の視聴者")
        self.assertIn("3 件",rows[1]["text"])
        self.assertIn("18 人",rows[2]["text"])
        self.assertIn("100 Bits",rows[3]["text"])
        self.assertIn("3 か月",rows[4]["text"])
        self.assertNotIn("untrusted text",str(rows))
        self.assertTrue(rows[-1]["test"])
        self.assertEqual(queue.size(),6)
        self.assertEqual(len(overlay.snapshot()["emphasis_ids"]),6)
        overlay.end()
        self.assertFalse(overlay.snapshot()["comments"])
        self.assertEqual(len(overlay.alert_history()),6)
        overlay.begin(True)
        self.assertFalse(overlay.alert_history())

    async def test_display_audio_settings_and_bounded_history(self):
        overlay = CommentOverlay()
        overlay.begin(True)
        queue = SpeechQueue()
        service = AlertService(AlertSettings(enabled=False,display=False,chime=False,speech=False),queue,overlay,Mock())
        self.assertFalse(await service.receive("follow",event("f",broadcaster_user_id="12",user_name="test"),"12"))
        for _ in range(35):
            await service.test("raid")
        self.assertEqual(len(overlay.alert_history()),30)
        self.assertEqual(overlay.snapshot()["comments"],[])
        self.assertTrue(queue.empty())

    async def test_notification_priority_and_chime_only(self):
        queue = SpeechQueue()
        await queue.put(ChatMessage("a","a","ordinary"))
        service = AlertService(AlertSettings(chime=True,speech=False),queue,None,Mock())
        await service.test("follow")
        message = await queue.get()
        self.assertTrue(message.notification)
        self.assertFalse(message.notification_speech)
        self.assertEqual((await queue.get()).text,"ordinary")
        tts, audio = Mock(synthesize=AsyncMock()), Mock(output=AsyncMock())
        worker = SpeechWorker(queue,Mock(),Mock(),tts,audio)
        await worker._handle_message(message)
        tts.synthesize.assert_not_awaited()
        audio.output.assert_awaited_once_with(notification_chime())
        with wave.open(io.BytesIO(notification_chime())) as sound:
            self.assertEqual((sound.getnchannels(),sound.getsampwidth(),sound.getframerate()),(1,2,24000))
            self.assertGreater(sound.getnframes(),0)

    async def test_explicit_optional_scope_modes(self):
        for music, alerts in [(False,False),(True,False),(False,True),(True,True)]:
            oauth = TwitchOAuthClient("testclient12345", Mock(), music_posting=music, alert_notifications=alerts)
            self.assertEqual(oauth.requested_scopes, TWITCH_SCOPES + ((MUSIC_WRITE_SCOPE,) if music else ()) + (ALERT_SCOPES if alerts else ()))

    async def test_save_permission_and_auth_actions(self):
        from webui import app as web
        from webui.public_control import PublicControl
        control = PublicControl()
        base = "http://127.0.0.1:17564"
        h = {"X-AVB-CSRF":web.CONTROL_CSRF,"Origin":base}
        cfg = {"music":{"enabled":True},"alerts":{"future":"keep"}}
        with patch.object(web,"control",control),patch.object(web,"load_config",return_value=cfg),patch.object(web,"save_config") as save,patch.object(web,"render_index",return_value="ok"),web.app.test_client() as client:
            self.assertEqual(client.post("/save-alert-settings",base_url=base,data={"enabled":"on"}).status_code,403)
            self.assertEqual(client.post("/save-alert-settings",base_url=base,headers={"Origin":base},data={"alert_csrf":web.CONTROL_CSRF,"enabled":"on","chime":"on"}).status_code,200)
            save.assert_called_once_with({"music":{"enabled":True},"alerts":{"future":"keep","enabled":True,"display":False,"chime":True,"speech":False}})
            with patch.object(control,"launch") as launch:
                for action in ["authorize_alerts","authorize_all"]:
                    self.assertEqual(client.post("/api/public/action",base_url=base,headers=h,json={"action":action}).status_code,400)
                    self.assertEqual(client.post("/api/public/action",base_url=base,headers=h,json={"action":action,"confirm":True}).status_code,202)
                self.assertEqual(launch.call_count,2)
