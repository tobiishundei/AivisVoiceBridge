"""Monitor one selected player and send only changed-track text."""
import asyncio

from music.music_monitor import get_playing_music, format_music_message


class MusicService:
    POLL_INTERVAL = 2
    MIN_POST_INTERVAL = 10

    def __init__(self, twitch_client, logger, player):
        self.twitch_client = twitch_client
        self.logger = logger
        self.player = player
        self.running = False
        self.last_music = None
        self.baselined = False
        self.last_attempt = float("-inf")
        self.state = "waiting"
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
        self.state = "waiting"
        self.logger.info("Music monitoring stopped")

    async def _poll(self):
        # Check permission before observing the player and never use a different one.
        if not self.twitch_client.music_posting_available():
            self.state = "permission"
            self.baselined = False
            return
        music = await asyncio.to_thread(get_playing_music, self.player)
        key = None if music is None else (
            music["player"], music["artist"], music["title"], music["album"])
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
                self.state = "failed"
                self.logger.warning("Music monitoring failed")
            await asyncio.sleep(self.POLL_INTERVAL)
