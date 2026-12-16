"""Monitor one selected player; independently display or post changed tracks."""
import asyncio

from music.music_monitor import get_playing_music, format_music_message
from music.artwork import artwork_kind, load_artwork


class MusicService:
    POLL_INTERVAL = 2
    MIN_POST_INTERVAL = 10

    def __init__(self, twitch_client, logger, player, *, posting_enabled=True, overlay=None,
                 artwork_enabled=False, online_artwork=False):
        self.twitch_client = twitch_client
        self.logger = logger
        self.player = player
        self.posting_enabled = posting_enabled
        self.overlay = overlay
        self.artwork_enabled = overlay is not None and artwork_enabled
        self.online_artwork = online_artwork
        self._art_task = None
        self._art_row = None
        self._art_urls = set()
        self.overlay_baselined = False
        self.last_overlay_music = None
        self.overlay_state = "waiting" if overlay is not None else "disabled"
        self.running = False
        self.last_music = None
        self.baselined = False
        self.last_attempt = float("-inf")
        self.state = "waiting" if posting_enabled else "disabled"
        self.task = None

    async def start(self):
        if self.running:
            return
        self.running = True
        self.task = asyncio.create_task(self._monitor_loop())
        self.logger.info("Music monitoring started")

    async def stop(self):
        self.running = False
        if self.task is not None:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None
        if self._art_task is not None:
            self._art_task.cancel()
            await asyncio.gather(self._art_task, return_exceptions=True)
            self._art_task = None
        self.state = "waiting" if self.posting_enabled else "disabled"
        self.overlay_state = "waiting" if self.overlay is not None else "disabled"
        self.logger.info("Music monitoring stopped")

    async def _attach_artwork(self, row_id, url):
        try:
            art = await load_artwork(url, allow_online=self.online_artwork)
            if art is not None:
                self.overlay.attach_artwork(row_id, art)
        except asyncio.CancelledError:
            raise
        except Exception:
            # Artwork failure must not interrupt text updates or chat.
            return

    def _update_artwork(self, music, new_row=False):
        if not self.artwork_enabled:
            return
        if new_row:
            if self._art_task is not None:
                self._art_task.cancel()
                self._art_task = None
            self._art_urls.clear()
        if self._art_row is None or not music:
            return
        url = music.get("art_url", "")
        kind = artwork_kind(url)
        if kind != "local" and not (kind == "online" and self.online_artwork):
            return
        # Allow a late artwork URL or one changed URL for the same track,
        # without repeated requests on every playerctl poll.
        if url in self._art_urls or len(self._art_urls) >= 2:
            return
        if self._art_task is not None and not self._art_task.done():
            return
        self._art_urls.add(url)
        self._art_task = asyncio.create_task(self._attach_artwork(self._art_row, url))

    async def _poll(self):
        # The local OBS display needs neither write scope nor a chat send.
        can_post = self.posting_enabled and self.twitch_client.music_posting_available()
        if self.posting_enabled and not can_post:
            self.state = "permission"
            self.baselined = False
        if not can_post and self.overlay is None:
            return
        music = await asyncio.to_thread(get_playing_music, self.player)
        key = None if music is None else (
            music["player"], music["artist"], music["title"], music["album"])
        if self.overlay is not None:
            if not self.overlay_baselined:
                # Same change-only rule as Twitch, with independent history.
                self.last_overlay_music = key
                self.overlay_baselined = True
            elif key is not None and key != self.last_overlay_music:
                self.last_overlay_music = key
                self._art_row = self.overlay.observe_music(music)
                self._update_artwork(music, new_row=True)
            elif key is not None:
                self._update_artwork(music)
            self.overlay_state = "monitoring" if key is not None else "waiting"
        if not can_post:
            return
        if not self.baselined:
            # Do not post an already playing track on every app restart.
            self.last_music = key
            self.baselined = True
            self.state = "monitoring" if key is not None else "waiting"
            return
        if key is None:
            self.state = "waiting"
            return
        if key == self.last_music:
            if self.state in ("waiting", "permission"):
                self.state = "monitoring"
            return
        now = asyncio.get_running_loop().time()
        if now - self.last_attempt < self.MIN_POST_INTERVAL:
            return
        message = format_music_message(music)
        # Mark before sending. No automatic retransmission even if the
        # result is uncertain, AutoMod holds it or the server rejects it.
        self.last_music = key
        self.last_attempt = now
        if message and await self.twitch_client.send_music_message(message):
            self.state = "posted"
            self.logger.info("Music message posted")
        else:
            self.state = "failed"
            self.logger.warning("Music message not confirmed; no automatic retry")

    async def _monitor_loop(self):
        while self.running:
            try:
                await self._poll()
            except asyncio.CancelledError:
                raise
            except Exception:
                if self.posting_enabled:
                    self.state = "failed"
                if self.overlay is not None:
                    self.overlay_state = "failed"
                self.logger.warning("Music monitoring failed")
            await asyncio.sleep(self.POLL_INTERVAL)
