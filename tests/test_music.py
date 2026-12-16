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
        run.assert_called_once_with("--player", "vlc.instance42", "metadata", "--format", monitor.TRACK_FORMAT_WITH_ART)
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
        original["music"]["obs_enabled"] = False
        original["music"]["artwork_enabled"] = False
        original["music"]["online_artwork"] = False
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


    async def test_obs_only_no_write_permission_or_twitch_post_and_no_duplicates(self):
        from music import music_service as service
        from services.comment_overlay import CommentOverlay
        from models.chat_message import ChatMessage
        from unittest.mock import AsyncMock, Mock
        overlay = CommentOverlay()
        overlay.begin(True)
        client = Mock(music_posting_available=Mock(return_value=False),
                      send_music_message=AsyncMock())
        obj = service.MusicService(client, Mock(), "mpv", posting_enabled=False, overlay=overlay)
        first = ChatMessage("u","viewer","hello")
        overlay.observe(first)
        overlay.playing(first)
        def music(title):
            return dict(player="mpv",title=title,artist="Artist",album="Album",art_url="file:///private/path")
        with patch.object(service,"get_playing_music",side_effect=[
                music("A"), None, music("A"), music("B"), None, music("B"), music("C")]):
            for _ in range(7):
                await obj._poll()
        snapshot=overlay.snapshot()
        rows=snapshot["comments"]
        self.assertEqual([r["title"] for r in rows if r.get("kind")=="music"],["B","C"])
        self.assertEqual(set(rows[-1]),{"id","kind","title","artist","album"})
        self.assertEqual(snapshot["active_id"],first.display_id)
        self.assertEqual(obj.state,"disabled")
        self.assertEqual(obj.overlay_state,"monitoring")
        client.music_posting_available.assert_not_called()
        client.send_music_message.assert_not_awaited()
        overlay.clear()
        with patch.object(service,"get_playing_music",return_value=music("C")):
            await obj._poll()
        self.assertEqual(overlay.snapshot()["comments"],[])

    async def test_obs_and_post_independent_of_permission_and_rate_limit(self):
        from music import music_service as service
        from services.comment_overlay import CommentOverlay
        from unittest.mock import AsyncMock, Mock
        overlay=CommentOverlay()
        overlay.begin(True)
        client=Mock(music_posting_available=Mock(return_value=False),
                    send_music_message=AsyncMock(return_value=True))
        obj=service.MusicService(client,Mock(),"mpv",overlay=overlay)
        obj.MIN_POST_INTERVAL=10
        def music(title):return dict(player="mpv",title=title,artist="",album="")
        with patch.object(service,"get_playing_music") as get:
            get.return_value=music("A")
            await obj._poll()
            get.return_value=music("B")
            await obj._poll()
            self.assertEqual(obj.state,"permission")
            client.music_posting_available.return_value=True
            await obj._poll()
            get.return_value=music("C")
            await obj._poll()
            get.return_value=music("D")
            await obj._poll()
            self.assertEqual([r["title"] for r in overlay.snapshot()["comments"]],["B","C","D"])
            client.send_music_message.assert_awaited_once_with("🎵 Now Playing: C")
            obj.last_attempt-=11
            await obj._poll()
            self.assertEqual(client.send_music_message.await_count,2)
            self.assertEqual([r["title"] for r in overlay.snapshot()["comments"]],["B","C","D"])
        overlay.end()
        self.assertEqual(overlay.snapshot()["comments"],[])

    def test_obs_config_explicit_opt_in(self):
        from core.config import _make_config
        import json
        from pathlib import Path
        cfg=json.loads((Path(__file__).resolve().parents[1]/"settings/config.json.example").read_text())
        cfg["music"]={"player":"mpv","enabled":False}
        self.assertFalse(_make_config(cfg,include_legacy=False).music_obs_enabled)
        cfg["music"]["obs_enabled"]="true"
        self.assertFalse(monitor.music_overlay_enabled(cfg))
        cfg["music"]["obs_enabled"]=True
        self.assertTrue(_make_config(cfg,include_legacy=False).music_obs_enabled)
        self.assertFalse(_make_config(cfg,include_legacy=False).music_enabled)


class MusicOverlayWebTests(unittest.TestCase):
    def test_save_independent_obs_option_requires_player(self):
        from webui import app as avb
        config={"music":{"player":"mpv","enabled":True,"future":123},"other":True}
        with patch.object(avb,"load_config",return_value=config), patch.object(avb,"save_config") as save, \
             patch.object(avb,"render_index",return_value="fixture") as render, avb.app.test_client() as client:
            client.post("/save-music-settings",data={"music_obs_enabled":"on"},headers={"Origin":"http://localhost"})
            self.assertFalse(render.call_args.kwargs["save_result"]["success"])
            save.assert_not_called()
            client.post("/save-music-settings",data={"music_player":"mpv","music_obs_enabled":"on"},headers={"Origin":"http://localhost"})
            save.assert_called_once_with({"music":{"player":"mpv","enabled":False,"obs_enabled":True,"artwork_enabled":False,"online_artwork":False,"future":123},"other":True})


class ArtworkTests(unittest.IsolatedAsyncioTestCase):
    # A tiny valid PNG with no external assets or private paths.
    @staticmethod
    def png():
        import base64
        return base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+kX2kAAAAASUVORK5CYII=")

    def test_mpris_optional_url_and_fallback(self):
        value = track().replace("</track>", "<art>file:///tmp/a%20b.png</art></track>")
        with patch.object(monitor,"_run",return_value=completed(value)):
            self.assertEqual(monitor.get_music_metadata("vlc.instance42")["art_url"],"file:///tmp/a%20b.png")
        with patch.object(monitor,"_run",side_effect=[completed(code=1),completed(track())]) as run:
            self.assertEqual(monitor.get_music_metadata("vlc.instance42")["art_url"],"")
            self.assertEqual(run.call_count,2)

    def test_local_file_and_unsafe_sources(self):
        from music.artwork import read_local_artwork, validate_artwork, MAX_BYTES
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/"art space.png"
            path.write_bytes(self.png())
            result=read_local_artwork(path.as_uri())
            self.assertEqual(result.mime,"image/png")
            self.assertEqual(result.data,self.png())
            path.write_bytes(b"<svg xmlns='http://www.w3.org/2000/svg'></svg>")
            self.assertIsNone(read_local_artwork(path.as_uri()))
            path.write_bytes(b"x"*(MAX_BYTES+1))
            self.assertIsNone(read_local_artwork(path.as_uri()))
        self.assertIsNone(read_local_artwork("file:///dev/zero"))
        self.assertIsNone(read_local_artwork("file://other.example/tmp/cover.png"))
        self.assertIsNone(validate_artwork(self.png()[:16]+b"\x00\x00\x20\x00"+self.png()[20:]))
        self.assertIsNone(validate_artwork(b"<html>"))

    async def test_online_opt_in_and_destination_filter(self):
        from music.artwork import load_artwork, artwork_kind, PublicResolver
        from unittest.mock import AsyncMock
        import asyncio,socket
        for invalid in ("http://example.org/a.png","https://127.0.0.1/a","https://user:pass@example.org/a",
                        "https://example.org:8443/a","file://remote.example/a","data:image/png;base64,x"):
            self.assertEqual(artwork_kind(invalid),"")
        with patch("music.artwork.read_online_artwork",new_callable=AsyncMock) as read:
            self.assertIsNone(await load_artwork("https://example.org/a"))
            read.assert_not_awaited()
            await load_artwork("https://example.org/a",allow_online=True)
            read.assert_awaited_once()
        resolver=PublicResolver()
        loop=asyncio.get_running_loop()
        public=(socket.AF_INET,socket.SOCK_STREAM,6,"",("8.8.8.8",443))
        private=(socket.AF_INET,socket.SOCK_STREAM,6,"",("127.0.0.1",443))
        with patch.object(loop,"getaddrinfo",new_callable=AsyncMock,return_value=[public,private]):
            with self.assertRaises(OSError):await resolver.resolve("example.org",443)
        with patch.object(loop,"getaddrinfo",new_callable=AsyncMock,return_value=[public]):
            self.assertEqual((await resolver.resolve("example.org",443))[0]["host"],"8.8.8.8")

    async def test_music_card_late_art_without_duplicate_and_stop(self):
        from music import music_service as service
        from music.artwork import validate_artwork
        from services.comment_overlay import CommentOverlay
        from unittest.mock import AsyncMock, Mock
        overlay=CommentOverlay()
        overlay.begin(True)
        obj=service.MusicService(Mock(),Mock(),"mpv",posting_enabled=False,overlay=overlay,artwork_enabled=True)
        self.addAsyncCleanup(obj.stop)
        def music(title,url=""):
            return dict(player="mpv",title=title,artist="A",album="B",art_url=url)
        with patch.object(service,"get_playing_music",side_effect=[music("A"),music("B"),music("B","file:///tmp/cover.png"),music("B","file:///tmp/cover.png")]), \
             patch.object(service,"load_artwork",new_callable=AsyncMock,return_value=validate_artwork(self.png())) as loader:
            await obj._poll()
            await obj._poll()
            self.assertEqual(overlay.snapshot()["comments"][0]["title"],"B")
            self.assertNotIn("art_id",overlay.snapshot()["comments"][0])
            await obj._poll()
            await obj._art_task
            await obj._poll()
            loader.assert_awaited_once()
        rows=overlay.snapshot()["comments"]
        self.assertEqual(len(rows),1)
        art_id=rows[0]["art_id"]
        self.assertEqual(overlay.artwork(art_id).data,self.png())
        self.assertNotIn("_artwork",rows[0])
        self.assertNotIn("art_url",rows[0])
        overlay.clear()
        self.assertIsNone(overlay.artwork(art_id))
        overlay.attach_artwork(rows[0]["id"],validate_artwork(self.png()))
        self.assertEqual(overlay.snapshot()["comments"],[])

    def test_artwork_routes_private_and_expiry(self):
        from webui import app as avb
        from webui.public_control import PublicControl
        from music.artwork import validate_artwork
        from unittest.mock import AsyncMock
        control=PublicControl()
        control.overlay.begin(True)
        row=control.overlay.observe_music(dict(title="Fixture"))
        control.overlay.attach_artwork(row,validate_artwork(self.png()))
        art_id=control.overlay.snapshot()["comments"][0]["art_id"]
        music=dict(player="mpv",status="Playing",title="Fixture",artist="",album="",art_url="file:///tmp/private.png")
        base="http://localhost"
        h={"X-AVB-CSRF":avb.CONTROL_CSRF,"Origin":base}
        with patch.object(avb,"control",control), patch.object(avb,"get_music_metadata",return_value=music), \
             patch.object(avb,"load_artwork",new_callable=AsyncMock,return_value=validate_artwork(self.png())) as load, avb.app.test_client() as client:
            preview=client.get("/api/music/preview?player=mpv",headers=h)
            self.assertNotIn("private.png",preview.get_data(as_text=True))
            self.assertEqual(preview.json["artwork"],"local")
            self.assertEqual(client.post("/api/music/artwork-preview",headers={"Origin":base},json={"player":"mpv"}).status_code,403)
            response=client.post("/api/music/artwork-preview",headers=h,json={"player":"mpv","online":False})
            self.assertEqual(response.data,self.png())
            load.assert_awaited_once_with("file:///tmp/private.png",allow_online=False)
            route="/api/obs/art/"+art_id
            self.assertEqual(client.get(route).status_code,403)
            o={"X-AVB-Overlay":avb.OVERLAY_CSRF}
            response=client.get(route,headers=o)
            self.assertEqual(response.data,self.png())
            self.assertEqual(response.content_type,"image/png")
            self.assertEqual(response.headers["Cache-Control"],"no-store")
            control.overlay.end()
            self.assertEqual(client.get(route,headers=o).status_code,404)
