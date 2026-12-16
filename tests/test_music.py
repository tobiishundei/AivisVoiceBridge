"""Player discovery, exact instance selection and local setup routes."""
import copy
import subprocess
import unittest
from unittest.mock import patch

from music import music_monitor as monitor


def completed(stdout="", code=0):
    return subprocess.CompletedProcess([], code, stdout, "")


def track(instance="vlc.instance42", status="Playing", artist="A &amp; B",
          title="Song | &lt;intro&gt;", album="Album"):
    return (f"<track><instance>{instance}</instance><status>{status}</status>"
            f"<artist>{artist}</artist><title>{title}</title><album>{album}</album></track>")


class PlayerTests(unittest.TestCase):
    def test_discovery_is_dynamic_and_excludes_proxy_and_invalid_names(self):
        with patch.object(monitor, "_run", return_value=completed(
                "vlc.instance42\nmpv\nfirefox.instance100\nmpv\nplayerctld\n%any\na,b\n--all\n")) as run:
            result = monitor.discover_players()
        run.assert_called_once_with("--list-all")
        self.assertEqual(result["state"], "ready")
        self.assertEqual(result["players"], ["firefox.instance100", "mpv", "vlc.instance42"])

    def test_missing_empty_and_timeout(self):
        for outcome, state in [(FileNotFoundError(), "missing"),
                               (subprocess.TimeoutExpired("playerctl", 3), "unavailable"),
                               (completed(code=1), "empty"), (completed(), "empty")]:
            with self.subTest(state=state):
                with patch.object(monitor, "_run", side_effect=outcome if isinstance(outcome, Exception) else None,
                                  return_value=outcome):
                    self.assertEqual(monitor.discover_players()["state"], state)
                    self.assertEqual(monitor.discover_players()["players"], [])

    def test_exact_player_with_escaped_punctuation(self):
        with patch.object(monitor, "_run", return_value=completed(track())) as run:
            music = monitor.get_playing_music("vlc.instance42")
        run.assert_called_once_with("--player", "vlc.instance42", "metadata", "--format", monitor.TRACK_FORMAT)
        self.assertEqual(music["title"], "Song | <intro>")
        self.assertEqual(music["artist"], "A & B")
        self.assertEqual(monitor.format_music_message(music), "🎵 Now Playing: A & B — Song | <intro>（Album）")

    def test_no_fallback_no_paused_post_and_missing_metadata(self):
        for body in [track(instance="vlc.instance43"), track(title=""), "<bad", track(status="Paused")]:
            with self.subTest(body=body):
                with patch.object(monitor, "_run", return_value=completed(body)):
                    self.assertIsNone(monitor.get_playing_music("vlc.instance42"))
        with patch.object(monitor, "_run", return_value=completed(track(status="Paused"))):
            self.assertEqual(monitor.get_music_metadata("vlc.instance42")["status"], "Paused")

    def test_invalid_player_never_invokes_playerctl(self):
        with patch.object(monitor, "_run") as run:
            for bad in ("", "--all", "%any", "a,b", "playerctld", "a b", "../bad"):
                self.assertIsNone(monitor.get_music_metadata(bad))
            run.assert_not_called()

    def test_text_format_optional_parts_and_limit(self):
        self.assertEqual(monitor.format_music_message({"title": "  曲\n名  "}), "🎵 Now Playing: 曲 名")
        self.assertEqual(monitor.format_music_message({"artist": "no title"}), "")
        result = monitor.format_music_message({"title": "曲" * 900})
        self.assertEqual(len(result), 500)
        self.assertTrue(result.endswith("…"))
        self.assertEqual(monitor.selected_music_player({"music": {"player": "mpv"}}), "mpv")
        self.assertEqual(monitor.selected_music_player({}), "")


class MusicWebTests(unittest.TestCase):
    def test_local_discovery_and_preview_require_control_header(self):
        from webui import app as avb
        headers = {"X-AVB-CSRF": avb.CONTROL_CSRF}
        music = dict(player="mpv", status="Playing", title="Fixture", artist="", album="")
        with patch.object(avb, "discover_players", return_value=dict(state="ready", players=["mpv"], message="ok")), \
             patch.object(avb, "get_music_metadata", return_value=music) as metadata:
            with avb.app.test_client() as client:
                self.assertEqual(client.get("/api/music/players").status_code, 403)
                self.assertEqual(client.get("/api/music/players", headers=headers).json["players"], ["mpv"])
                self.assertEqual(client.get("/api/music/preview?player=%25any", headers=headers).status_code, 400)
                self.assertEqual(client.get("/api/music/preview?player=mpv", headers=headers).json["preview"],
                                 "🎵 Now Playing: Fixture")
        metadata.assert_called_once_with("mpv")

    def test_save_selection_preserves_other_settings(self):
        from webui import app as avb
        original = {"tts": {"backend": "voicevox"}, "music": {"player": "old", "enabled": False}, "other": {"keep": 123}}
        config = copy.deepcopy(original)
        with patch.object(avb, "load_config", return_value=config), patch.object(avb, "save_config") as save, \
             patch.object(avb, "render_index", return_value="fixture"):
            with avb.app.test_client() as client:
                headers = {"Origin": "http://localhost"}
                self.assertEqual(client.post("/save-music-settings", data={"music_player": "mpv"}, headers=headers).status_code, 200)
                self.assertEqual(client.post("/save-music-settings", data={"music_player": "a,b"}, headers=headers).status_code, 200)
        original["music"]["player"] = "mpv"
        save.assert_called_once_with(original)


class MusicPostingTests(unittest.IsolatedAsyncioTestCase):
    async def test_change_only_no_retry_and_exact_player(self):
        from music import music_service as service
        from unittest.mock import AsyncMock, Mock
        client = Mock()
        client.music_posting_available.return_value = True
        client.send_music_message = AsyncMock(side_effect=[True, False])
        monitor_service = service.MusicService(client, Mock(), "mpv")
        monitor_service.MIN_POST_INTERVAL = 0
        def info(title):
            return dict(player="mpv", artist="Artist", title=title, album="Album")
        with patch.object(service, "get_playing_music", side_effect=[
                info("A"), info("A"), None, info("A"), info("B"),
                info("B"), info("C"), info("C")]) as get:
            for _ in range(8):
                await monitor_service._poll()
        self.assertEqual(client.send_music_message.await_count, 2)
        self.assertEqual([x.args[0] for x in client.send_music_message.await_args_list],
                         ["🎵 Now Playing: Artist — B（Album）", "🎵 Now Playing: Artist — C（Album）"])
        self.assertEqual(monitor_service.state, "failed")
        self.assertTrue(all(x.args == ("mpv",) for x in get.call_args_list))

    async def test_permission_blocks_post_and_recovers_without_backlog(self):
        from music import music_service as service
        from unittest.mock import AsyncMock, Mock
        client = Mock()
        client.music_posting_available.return_value = False
        client.send_music_message = AsyncMock()
        monitor_service = service.MusicService(client, Mock(), "mpv")
        with patch.object(service, "get_playing_music") as get:
            await monitor_service._poll()
            self.assertEqual(monitor_service.state, "permission")
            get.assert_not_called()
            client.music_posting_available.return_value = True
            get.return_value = dict(player="mpv", artist="", title="Song", album="")
            await monitor_service._poll()
        client.send_music_message.assert_not_awaited()

    async def test_interval_retains_latest_track_and_pause_no_reset(self):
        from music import music_service as service
        from unittest.mock import AsyncMock, Mock
        import asyncio
        client = Mock(music_posting_available=Mock(return_value=True),
                      send_music_message=AsyncMock(return_value=True))
        obj = service.MusicService(client, Mock(), "mpv")
        obj.baselined = True
        obj.last_attempt = asyncio.get_running_loop().time()
        with patch.object(service, "get_playing_music", return_value=None) as get:
            await obj._poll()
            get.return_value = dict(player="mpv", artist="", title="B", album="")
            await obj._poll()
            client.send_music_message.assert_not_awaited()
            get.return_value["title"] = "C"
            obj.last_attempt -= 11
            await obj._poll()
        client.send_music_message.assert_awaited_once_with("🎵 Now Playing: C")

    def test_enabled_requires_explicit_boolean(self):
        self.assertFalse(monitor.music_posting_enabled({}))
        self.assertFalse(monitor.music_posting_enabled({"music": {"enabled": "true"}}))
        self.assertTrue(monitor.music_posting_enabled({"music": {"enabled": True}}))
