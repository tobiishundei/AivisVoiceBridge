"""Linux desktop entry and instance lifecycle tests; no real browser/network."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from commands import desktop
from webui.instance import InstanceLease, InstanceBusy, WEB_LOCK, LAUNCH_LOCK, identity


class DesktopTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "project"
        self.root.mkdir(mode=0o700)
        self.enterContext(patch.dict(os.environ, {"XDG_DATA_HOME": str(Path(self.tmp.name) / "data")}))

    def test_register_idempotent_and_unregister(self):
        self.assertEqual(desktop.register(self.root), "DESKTOP_ENTRY=REGISTERED")
        p = desktop.desktop_path()
        body = p.read_text()
        self.assertIn("Terminal=false", body)
        self.assertIn("Name=AivisVoiceBridge", body)
        self.assertIn(" -B -m commands.desktop --launch", body)
        self.assertEqual(desktop.register(self.root), "DESKTOP_ENTRY=ALREADY_REGISTERED")
        self.assertEqual(desktop.unregister(self.root), "DESKTOP_ENTRY=REMOVED")
        self.assertFalse(p.exists())
        self.assertEqual(desktop.unregister(self.root), "DESKTOP_ENTRY=ABSENT")

    def test_no_overwrite_or_remove_custom_entry(self):
        p = desktop.desktop_path()
        p.parent.mkdir(parents=True)
        p.write_text("custom")
        with self.assertRaises(RuntimeError):
            desktop.register(self.root)
        with self.assertRaises(RuntimeError):
            desktop.unregister(self.root)
        self.assertEqual(p.read_text(), "custom")

    def test_no_symlink_follow(self):
        p = desktop.desktop_path()
        p.parent.mkdir(parents=True)
        target = self.root / "unrelated"
        target.write_text("unrelated")
        p.symlink_to(target)
        with self.assertRaises(OSError):
            desktop.register(self.root)
        with self.assertRaises(OSError):
            desktop.unregister(self.root)
        self.assertEqual(target.read_text(), "unrelated")

    def test_exec_escaping_and_relative_xdg_fallback(self):
        self.assertEqual(desktop.exec_arg("/tmp/my path/50%"), '"/tmp/my path/50%%"')
        self.assertEqual(desktop.exec_arg('$'), '"\\\\$"')
        with patch.dict(os.environ, {"XDG_DATA_HOME": "relative"}):
            self.assertEqual(desktop.xdg_home("XDG_DATA_HOME", ".local/share"), Path.home()/".local/share")
        with self.assertRaises(ValueError):
            desktop.entry_text(self.root/"bad=path")

    def test_instance_and_launcher_lock_are_independent(self):
        with InstanceLease(WEB_LOCK, self.root), InstanceLease(LAUNCH_LOCK, self.root):
            with self.assertRaises(InstanceBusy):
                InstanceLease(WEB_LOCK, self.root)
            with self.assertRaises(InstanceBusy):
                InstanceLease(LAUNCH_LOCK, self.root)
        with InstanceLease(WEB_LOCK, self.root):
            pass

    def test_reuse_matching_webui_without_starting_child(self):
        with patch.object(desktop, "probe", return_value="ready"), patch.object(desktop, "open_browser") as browser:
            with patch.object(desktop.subprocess, "Popen") as start:
                self.assertEqual(desktop.launch(self.root), "WEBUI=REUSED")
                start.assert_not_called()
            browser.assert_called_once()

    def test_start_new_webui_once(self):
        python = self.root / ".venv/bin/python"
        python.parent.mkdir(parents=True)
        python.write_bytes(b"fixture")
        python.chmod(0o700)
        log = self.root / "log"
        log.mkdir()
        with patch.object(desktop, "probe", side_effect=["absent", "ready"]), \
                patch.object(desktop, "open_browser") as browser, \
                patch.object(desktop, "log_directory", return_value=log), \
                patch.object(desktop.subprocess, "Popen") as start:
            self.assertEqual(desktop.launch(self.root), "WEBUI=STARTED")
            self.assertEqual(start.call_args.args[0], [str(python), "-B", "-m", "webui.app"])
            start.return_value.terminate.assert_not_called()
            browser.assert_called_once()

    def test_foreign_service_is_not_opened_or_terminated(self):
        with patch.object(desktop, "probe", return_value="other"), patch.object(desktop, "open_browser") as browser:
            with patch.object(desktop.subprocess, "Popen") as start:
                with self.assertRaises(RuntimeError):
                    desktop.launch(self.root)
                start.assert_not_called()
            browser.assert_not_called()

    def test_probe_requires_exact_identity(self):
        http = Mock()
        response = http.getresponse.return_value
        response.status = 200
        response.read.return_value = json.dumps(identity(self.root)).encode()
        with patch.object(desktop.http.client, "HTTPConnection", return_value=http):
            self.assertEqual(desktop.probe(self.root), "ready")
            response.read.return_value = b'{"application":"foreign"}'
            self.assertEqual(desktop.probe(self.root), "other")
            http.request.side_effect = ConnectionRefusedError()
            self.assertEqual(desktop.probe(self.root), "absent")


class WebDesktopTests(unittest.TestCase):
    def test_identity_local_only_and_quit_confirmation(self):
        from webui import app as web
        client = web.app.test_client()
        base = "http://127.0.0.1:17564"
        headers = {"Origin": base, "X-AVB-CSRF": web.CONTROL_CSRF}
        self.assertEqual(client.get("/api/app/instance", base_url=base).json, identity(web.PROJECT_ROOT))
        self.assertEqual(client.get("/api/app/instance", base_url="http://invalid.example").status_code,403)
        fake_server, fake_control = Mock(), Mock()
        with patch.object(web, "_server", fake_server), patch.object(web, "_quit_requested", False), patch.object(web, "control", fake_control):
            self.assertEqual(client.post("/api/app/quit", base_url=base, headers={"Origin":base}, json={"confirm":True}).status_code,403)
            self.assertEqual(client.post("/api/app/quit", base_url=base, headers=headers, json={"confirm":False}).status_code,400)
            fake_control.prepare_quit.assert_not_called()
            fake_control.prepare_quit.return_value = "pending"
            self.assertEqual(client.post("/api/app/quit", base_url=base, headers=headers, json={"confirm":True}).status_code,202)
            fake_control.stop.assert_called_once()
            fake_control.prepare_quit.return_value = "blocked"
            self.assertEqual(client.post("/api/app/quit", base_url=base, headers=headers, json={"confirm":True}).status_code,409)
            fake_control.prepare_quit.return_value = "ready"
            with patch.object(web.threading, "Thread") as thread:
                response = client.post("/api/app/quit", base_url=base, headers=headers, json={"confirm":True})
                self.assertEqual(response.status_code,200)
                self.assertEqual(fake_control.prepare_quit.call_count,3)
                response.close()
                thread.assert_called_once()
                self.assertEqual(thread.call_args.kwargs["target"], fake_server.shutdown)
                thread.return_value.start.assert_called_once()

    def test_prepare_quit_preserves_pending_auth(self):
        from webui.public_control import PublicControl
        control = PublicControl()
        control._phase = "save_pending"
        self.assertEqual(control.prepare_quit(), "blocked")
        self.assertFalse(control._closing)
        control._phase = "running"
        self.assertEqual(control.prepare_quit(), "pending")
        self.assertFalse(control._closing)
        control._phase = "idle"
        self.assertEqual(control.prepare_quit(), "ready")
        self.assertTrue(control._closing)

    def test_instance_success_only_quiet(self):
        from webui.app import QuietPollingRequestHandler
        from werkzeug.serving import WSGIRequestHandler
        handler=QuietPollingRequestHandler.__new__(QuietPollingRequestHandler)
        handler.command,handler.path="GET","/api/app/instance"
        with patch.object(WSGIRequestHandler,"log_request") as parent:
            handler.log_request(200,"-")
            parent.assert_not_called()
            handler.log_request(403,"-")
            parent.assert_called_once_with(403,"-")


class WebUILayoutTests(unittest.TestCase):
    """Render the real Jinja template without Twitch, audio or config writes."""

    def setUp(self):
        from flask import Flask
        self.app = Flask(__name__, template_folder=str(
            Path(__file__).resolve().parents[1] / "webui/templates"))
        for endpoint in ("index", "check_engine", "save_engine_settings",
                         "save_voice_profile", "save_speech_settings",
                         "save_dictionary_settings", "save_twitch_settings", "save_music_settings", "save_obs_settings", "save_alert_settings", "test_speech"):
            rule = "/" if endpoint == "index" else "/" + endpoint.replace("_", "-")
            self.app.add_url_rule(rule, endpoint, lambda: "", methods=["GET", "POST"])

    def render(self, endpoint="index", **overrides):
        from flask import render_template
        group = dict(directory="/fixture/dictionaries", exists=True,
                     file_count=1, entry_count=20,
                     files=[dict(path="fixture.json", success=True, entry_count=20, error="")])
        from services.comment_overlay import OverlaySettings
        from services.alert_service import AlertSettings
        data = dict(alert_settings=AlertSettings().to_dict(), obs_settings=OverlaySettings().to_dict(), obs_defaults=OverlaySettings().to_dict(), config_loaded=True, legacy_configured=True, error_message=None,
                    app_version="1.5.0", control_csrf="fixture", public_configured=True,
                    config_path="/fixture/config.json", backup_path="/fixture/config.json.backup",
                    save_result=None, connection_result=None,
                    engine=dict(backend="voicevox", host="127.0.0.1", port=50021,
                                base_url="http://127.0.0.1:50021"),
                    engine_connections={
                        "aivis": dict(host="engine.local", port=10102),
                        "voicevox": dict(host="127.0.0.1", port=50031),
                    },
                    setup_command_prefix="cd -- '/fixture/my project' && ",
                    music_player="vlc.instance1234",
                    voice_profiles={"default": dict(backend="voicevox", speaker=8, speed=1,
                                                   pitch=0, volume=1, enabled=True)},
                    voice_profile_names={"default": "標準", "broadcaster": "配信者"},
                    tts_backend_names={"aivis": "AivisSpeech Engine", "voicevox": "VOICEVOX Engine"},
                    default_engine_ports={"aivis": 10101, "voicevox": 50021},
                    speech_settings=dict(max_length=120, cooldown=3, skip_url_only=True, skip_empty=True),
                    twitch_settings=dict(channel="fixture", redirect_uri="http://localhost:17563"),
                    dictionary_status=dict(common=group, game=group, personal=group, selected_game="fixture",
                                           available_games=["fixture"], effective_entry_count=20,
                                           has_errors=False, errors=[]))
        data.update(overrides)
        path = "/" if endpoint == "index" else "/" + endpoint.replace("_", "-")
        with self.app.test_request_context(path, method="GET" if endpoint == "index" else "POST"):
            return render_template("index.html", **data)

    def test_navigation_and_unique_control_ids(self):
        import re
        html = self.render()
        panels = re.findall(r'data-panel="([^"]+)"', html)
        self.assertEqual(panels, ["home", "engine", "voice", "speech", "music", "obs", "alerts", "dictionary", "system"])
        self.assertEqual(re.findall(r'data-nav="([^"]+)"', html), panels)
        ids = re.findall(r'\bid="([^"]+)"', html)
        self.assertEqual(len(ids), len(set(ids)))
        for expected in ("public-authorize", "public-start", "public-stop", "public-level",
                         "public-quit", "speaker-select", "style-select", "test-speech-button",
                         "test-audio", "game-dictionary-select"):
            self.assertIn(expected, ids)
        self.assertEqual(html.count("const backendSelect ="), 1)

    def test_save_and_connection_results_return_to_right_panel(self):
        for endpoint, panel in (("check_engine", "engine"), ("save_engine_settings", "engine"),
                                ("save_voice_profile", "voice"), ("save_speech_settings", "speech"),
                                ("save_dictionary_settings", "dictionary"), ("save_music_settings", "music"), ("save_obs_settings", "obs"), ("save_alert_settings", "alerts"), ("save_twitch_settings", "system")):
            with self.subTest(endpoint=endpoint):
                html = self.render(endpoint, save_result=dict(success=False, message="fixture result"))
                self.assertIn(f'data-initial-panel="{panel}"', html)
                self.assertIn("fixture result", html)
        html = self.render("check_engine", connection_result=dict(success=True, message="fixture connected", version="1"))
        self.assertIn("fixture connected", html)

    def test_config_error_has_only_available_panels(self):
        html = self.render(config_loaded=False, legacy_configured=False,
                           engine=None, error_message="fixture config error")
        self.assertIn("fixture config error", html)
        self.assertIn('data-panel="home"', html)
        self.assertIn('data-panel="system"', html)
        self.assertNotIn('data-panel="voice"', html)
        self.assertNotIn('data-nav="engine"', html)
        self.assertNotIn('id="profile-select"', html)

    def test_dictionary_details_and_legacy_conditions(self):
        html = self.render(legacy_configured=False)
        self.assertEqual(html.count('<details class="dictionary-section"'), 3)
        self.assertNotIn("旧認証方式の設定（互換用）", html)
        self.assertIn("旧認証方式の設定（互換用）", self.render())

    def test_existing_form_fields_and_destinations(self):
        import re
        html = self.render()
        for endpoint, names in {
            "save-engine-settings": ("backend", "host", "port"),
            "save-voice-profile": ("profile_name", "profile_backend", "style_id", "speed", "pitch", "volume", "enabled"),
            "save-speech-settings": ("max_length", "cooldown", "skip_url_only", "skip_empty"),
            "save-dictionary-settings": ("game_dictionary",),
            "save-music-settings": ("music_player", "music_enabled", "music_obs_enabled", "music_artwork_enabled", "music_online_artwork"),
            "save-twitch-settings": ("channel", "redirect_uri"),
            "save-alert-settings": ("alert_csrf", "enabled", "display", "chime", "speech"),
            "save-obs-settings": ("obs_csrf", "max_comments", "duration", "font_size", "opacity", "theme", "highlight", "width_mode", "alignment", "normal_width", "expanded_width", "transition_ms", "music_emphasis_seconds", "alert_emphasis_seconds"),
        }.items():
            form = re.search(r'<form\b[^>]*action="/' + endpoint + r'"[^>]*>(.*?)</form>', html, re.S)
            self.assertIsNotNone(form, endpoint)
            self.assertEqual(set(re.findall(r'\bname="([^"]+)"', form.group(1))), set(names))

    def test_readiness_and_setup_controls(self):
        html = self.render()
        for backend in ("aivis", "voicevox"):
            self.assertEqual(html.count(f'data-engine-state="{backend}"'), 2)
            self.assertIn(f'data-engine-detail="{backend}"', html)
        for control in ("engine-refresh", "setup-engine", "setup-mode", "setup-command",
                        "setup-copy", "voice-refresh", "voice-save-button"):
            self.assertIn(f'id="{control}"', html)
        self.assertIn("engine.local:10102", html)
        self.assertIn("127.0.0.1:50031", html)
        self.assertIn("docker compose up -d voicevox", html)
        self.assertIn("docker compose ", html)
        self.assertIn("自動実行しません", html)

    def test_no_new_setup_controls_without_valid_config(self):
        html = self.render(config_loaded=False, engine=None, legacy_configured=False)
        self.assertNotIn('id="engine-refresh"', html)
        self.assertNotIn('id="setup-command"', html)
        self.assertNotIn("const savedEngineConnections", html)


class EngineSetupTests(unittest.TestCase):
    def test_render_uses_saved_connections_and_safe_project_path(self):
        import shlex
        from webui import app as avb
        config = {
            "tts": {"backend": "voicevox"},
            "aivis": {"host": "aivis-box.local", "port": 10102},
            "voicevox": {"host": "127.0.0.1", "port": 50031},
        }
        root = Path("/fixture/owner's project")
        with patch.object(avb, "PROJECT_ROOT", root), patch.object(avb, "load_config", return_value=config), \
             patch.object(avb, "render_template", return_value="rendered") as render:
            with avb.app.test_request_context("/"):
                self.assertEqual(avb.render_index(), "rendered")
        data = render.call_args.kwargs
        self.assertEqual(data["engine_connections"]["aivis"]["host"], "aivis-box.local")
        self.assertEqual(data["engine_connections"]["aivis"]["port"], 10102)
        self.assertEqual(data["engine_connections"]["voicevox"]["port"], 50031)
        self.assertEqual(data["setup_command_prefix"], "cd -- " + shlex.quote(str(root)) + " && ")

    def test_status_calls_existing_api_independently(self):
        from webui import app as avb
        cfg = {"aivis": {"host": "127.0.0.1", "port": 10102},
               "voicevox": {"host": "engine.local", "port": 50031}}
        ready = dict(success=True, message="fixture connected", version="1.0", speakers=[])
        down = dict(success=False, message="fixture offline", version=None, speakers=[])
        with patch.object(avb, "load_config", return_value=cfg), \
             patch.object(avb, "check_engine_and_get_speakers", side_effect=[ready, down]) as check:
            with avb.app.test_client() as client:
                a = client.get("/api/engine-speakers/aivis")
                v = client.get("/api/engine-speakers/voicevox")
        self.assertEqual((a.status_code, v.status_code), (200, 502))
        self.assertEqual(a.json, ready)
        self.assertEqual(v.json, down)
        self.assertEqual([call.args[0]["base_url"] for call in check.call_args_list],
                         ["http://127.0.0.1:10102", "http://engine.local:50031"])
