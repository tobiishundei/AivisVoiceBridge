"""
音楽再生を監視し、曲変更時にTwitchチャットへ投稿する。
"""

import asyncio

from music.music_monitor import (
    get_playing_music,
    format_music_message,
)


class MusicService:
    """
    Spotify / Strawberry の楽曲監視サービス。
    """

    POLL_INTERVAL = 2

    def __init__(self, twitch_client, logger):
        self.twitch_client = twitch_client
        self.logger = logger

        self.running = False
        self.last_music = None
        self.task = None

    async def start(self):
        """
        音楽監視を開始する。
        """

        if self.running:
            return

        self.running = True
        self.task = asyncio.create_task(
            self._monitor_loop()
        )

        self.logger.info("Music monitoring started")

    async def stop(self):
        """
        音楽監視を停止する。
        """

        self.running = False

        if self.task is not None:
            self.task.cancel()

            try:
                await self.task
            except asyncio.CancelledError:
                pass

            self.task = None

        self.logger.info("Music monitoring stopped")

    async def _monitor_loop(self):
        """
        楽曲の変化を監視する。
        """

        while self.running:
            try:
                music = await asyncio.to_thread(
                    get_playing_music
                )

                if music is not None:
                    music_key = (
                        music["player"],
                        music["artist"],
                        music["title"],
                        music["album"],
                    )

                    if music_key != self.last_music:
                        message = format_music_message(
                            music
                        )

                        await self.twitch_client.send_chat_message(
                            message
                        )

                        self.last_music = music_key

                        self.logger.info(
                            f"Music changed: "
                            f'{music["artist"]} - '
                            f'{music["title"]}'
                        )

            except asyncio.CancelledError:
                raise

            except Exception as e:
                self.logger.error(
                    f"Music monitoring error: {e}"
                )

            await asyncio.sleep(
                self.POLL_INTERVAL
            )
