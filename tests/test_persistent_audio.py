"""GUI-independent persistent audio and lightweight Web UI meter tests."""
import io
import json
import multiprocessing
import os
import queue
import sys
import unittest
import wave
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from audio.persistent_output import PersistentAudioOutput
from audio.persistent_player import APP_ID, BLOCK_SIZE, CHANNELS, SAMPLE_RATE, PersistentPlayer


def wav_bytes(samples, rate=48000, channels=1):
    out = io.BytesIO()
    with wave.open(out, "wb") as f:
        f.setnchannels(channels)
        f.setsampwidth(2)
        f.setframerate(rate)
        f.writeframes(np.asarray(samples, dtype="<i2").tobytes())
    return out.getvalue()


class PlayerTests(unittest.TestCase):
    def setUp(self):
        self.commands = queue.Queue()
        self.events = queue.Queue()
        self.level = multiprocessing.get_context("spawn").Value("d", 0.0)
        self.player = PersistentPlayer(self.commands, self.events, "AivisVoiceBridge", self.level)

    def test_silence_and_no_gui(self):
        buf = np.ones((BLOCK_SIZE, CHANNELS), dtype=np.float32)
        self.player._audio_callback(buf, BLOCK_SIZE, {}, None)
        self.assertFalse(buf.any())
        self.player._publish_level()
        self.assertEqual(self.level.value, 0.0)
        self.assertNotIn("tkinter", sys.modules)

    def test_preserve_wav_conversion_and_playback(self):
        wav = wav_bytes([8192] * 600, 24000)
        self.player._handle_play_command({"id": "one", "wav": wav})
        buf = np.zeros((1024, 2), dtype=np.float32)
        self.player._audio_callback(buf, len(buf), {}, None)
        np.testing.assert_allclose(buf, 0.25)
        self.player._publish_level()
        self.assertEqual(self.level.value, 1.0)
        self.player._audio_callback(buf, len(buf), {}, None)
        np.testing.assert_allclose(buf[:176], 0.25)
        self.assertFalse(buf[176:].any())
        self.player._send_completed_events()
        start, end = self.events.get_nowait(), self.events.get_nowait()
        self.assertEqual((start["type"], start["id"]), ("started", "one"))
        self.assertEqual((end["type"], end["id"]), ("completed", "one"))
        self.assertLessEqual(start["when"], end["when"])
        self.player._audio_callback(buf, len(buf), {}, None)
        self.player._publish_level()
        self.assertEqual(self.level.value, 0.0)

    def test_invalid_wav_is_item_error(self):
        self.player._handle_play_command({"id": "bad", "wav": b"not WAV"})
        self.assertEqual(self.events.get_nowait()["type"], "playback_error")
        self.assertTrue(self.player.playback_queue.empty())

    def test_metadata_and_headless_stop(self):
        fake_stream = Mock()
        fake_stream.active = True
        seen = {}
        def stream_factory(**kwargs):
            seen.update(kwargs)
            for k in ("PIPEWIRE_ALSA", "PIPEWIRE_PROPS"):
                data = json.loads(os.environ[k])
                self.assertEqual(data["application.name"], "AivisVoiceBridge")
                self.assertEqual(data["application.id"], APP_ID)
                self.assertEqual(data["node.name"], "AivisVoiceBridge")
            return fake_stream
        fake = SimpleNamespace(OutputStream=stream_factory, query_devices=lambda **kw: {"name": "default"})
        self.commands.put({"type": "stop"})
        with patch.dict(os.environ), patch.dict(sys.modules, {"sounddevice": fake}):
            self.player.run()
        self.assertEqual(self.events.get_nowait(), {"type": "ready", "device": "default"})
        self.assertTrue(self.events.empty())
        self.assertEqual(seen["samplerate"], SAMPLE_RATE)
        fake_stream.start.assert_called_once()
        fake_stream.stop.assert_called_once()
        fake_stream.close.assert_called_once()
        self.assertIsNone(self.player.stream)

    def test_inactive_stream_closes_and_reports_error(self):
        fake_stream = Mock()
        fake_stream.active = False
        fake = SimpleNamespace(OutputStream=lambda **kw: fake_stream, query_devices=lambda **kw: {"name": "default"})
        with patch.dict(os.environ), patch.dict(sys.modules, {"sounddevice": fake}):
            self.player.run()
        self.assertEqual(self.events.get_nowait()["type"], "ready")
        self.assertEqual(self.events.get_nowait()["type"], "error")
        fake_stream.close.assert_called_once()

    def test_parent_level_unavailable_and_clamped(self):
        output = PersistentAudioOutput("AivisVoiceBridge")
        self.assertIsNone(output.level_snapshot())
        output._process = Mock()
        output._process.is_alive.return_value = True
        output._started = True
        output._level = self.level
        self.level.value = 0.35
        self.assertAlmostEqual(output.level_snapshot(), 0.35)
        self.level.value = 2.0
        self.assertEqual(output.level_snapshot(), 1.0)
        self.level.value = float("nan")
        self.assertIsNone(output.level_snapshot())
        output._process.is_alive.return_value = False
        self.assertIsNone(output.level_snapshot())


class MeterApiTests(unittest.TestCase):
    def test_meter_endpoint_and_status_boundary(self):
        from webui import app as web
        from webui.public_control import PublicControl
        control = PublicControl()
        http = web.app.test_client()
        base = "http://127.0.0.1:17564"
        h = {"Origin": base, "X-AVB-CSRF": web.CONTROL_CSRF}
        output = Mock()
        output.level_snapshot.return_value = 0.4
        with patch.object(web, "control", control):
            self.assertEqual(http.get("/api/audio/level", base_url=base).status_code, 403)
            self.assertEqual(http.get("/api/audio/level", base_url="http://invalid.example", headers=h).status_code, 403)
            self.assertEqual(http.get("/api/audio/level", base_url=base, headers=h).json,
                             {"available": False, "level": 0.0})
            control._phase, control._audio_backend = "running", output
            self.assertEqual(http.get("/api/audio/level", base_url=base, headers=h).json,
                             {"available": True, "level": 0.4})
            control._phase = "stopping"
            self.assertEqual(http.get("/api/audio/level", base_url=base, headers=h).json,
                             {"available": False, "level": 0.0})

    def test_meter_only_successful_get_is_quiet(self):
        from webui.app import QuietPollingRequestHandler
        from werkzeug.serving import WSGIRequestHandler
        handler = QuietPollingRequestHandler.__new__(QuietPollingRequestHandler)
        handler.command, handler.path = "GET", "/api/audio/level"
        with patch.object(WSGIRequestHandler, "log_request") as log:
            handler.log_request(200, "-")
            log.assert_not_called()
            handler.log_request(403, "-")
            log.assert_called_once_with(403, "-")


if __name__ == "__main__":
    unittest.main()
