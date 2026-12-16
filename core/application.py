"""
AivisVoiceBridge アプリケーション本体の組み立てを行う。

このクラスは、各コンポーネントを生成して接続する。
実際の処理は TwitchClient、SpeechWorker、各 service に委譲する。
"""

import asyncio

from audio.audio_engine import AudioEngine
from audio.factory import create_audio_output
from core.logger import setup_logger
from services.dictionary_manager import DictionaryManager
from services.alert_service import AlertService
from services.speech_policy import SpeechPolicy
from services.voice_profile_manager import VoiceProfileManager
from speech.queue import SpeechQueue
from speech.worker import SpeechWorker
from tts.factory import create_tts_engine_manager
from twitch.twitch_client import create_twitch_client
from music.music_service import MusicService

class Application:
    """
    AivisVoiceBridge の主要コンポーネントを束ねるクラス。
    """

    def __init__(self, config, *, login=False, overlay=None):
        self.config = config
        self.overlay = overlay
        self.logger = setup_logger()

        self.dictionary = self._create_dictionary()
        self.voice_profiles = VoiceProfileManager(config)
        self.policy = SpeechPolicy(config.speech)
        self.queue = SpeechQueue()
        self.alerts = AlertService(config.alerts, self.queue, overlay, self.logger)

        self.tts = self._create_tts_manager()
        self.audio = self._create_audio_engine()

        self.worker = SpeechWorker(
            self.queue,
            self.logger,
            self.voice_profiles,
            self.tts,
            self.audio,
            overlay=overlay,
        )

        self.client = create_twitch_client(
            config,
            self.logger,
            self.queue,
            self.dictionary,
            self.policy,
            login=login,
            overlay=overlay, alerts=self.alerts,
        )

        self.public = config.public_client_id is not None
        self._worker_started = False
        music_overlay = overlay if config.music_obs_enabled else None
        self.music = (MusicService(self.client, self.logger, config.music_player,
                                   posting_enabled=config.music_enabled, overlay=music_overlay,
                                   artwork_enabled=config.music_artwork_enabled,
                                   online_artwork=config.music_online_artwork)
                      if config.music_player and (config.music_enabled or music_overlay is not None) else None)

    def _create_dictionary(self):
        """
        設定に応じた辞書を読み込む。
        """

        dictionary = DictionaryManager()
        dictionary.load(
            self.config.game_dictionary
        )

        return dictionary

    def _create_tts_manager(self):
        """
        音声プロファイルで使用する
        TTSエンジン群を生成する。
        """

        return create_tts_engine_manager(
            self.config
        )

    def _create_audio_engine(self):
        """
        設定に応じた音声出力バックエンドを生成する。
        """

        output = create_audio_output(
            self.config,
            self.logger,
        )

        return AudioEngine(output)

    async def start(self):
        """Public OAuthでは認証の確認後に音声出力を開き、最後に購読する。"""
        if self.public:
            await self.client.prepare()
        self._worker_started = True
        # Let the player finish its startup handshake even if Ctrl+C arrives.
        startup = asyncio.create_task(self.worker.start())
        try:
            await asyncio.shield(startup)
        except asyncio.CancelledError:
            await asyncio.gather(startup, return_exceptions=True)
            raise
        if self.overlay is not None:
            self.overlay.begin(self.audio.supports_playback_sync)
        await self.client.start()
        if self.music is not None:
            await self.music.start()
        self.logger.info("AivisVoiceBridge started")

    async def wait(self):
        if self.public:
            await self.client.run()
        else:
            while True:
                await asyncio.sleep(1)

    async def _stop_worker(self):
        if self._worker_started:
            self._worker_started = False
            await self.worker.stop()

    async def stop(self):
        """部分起動時や停止失敗時も、他のコンポーネントを解放する。"""
        if self.overlay is not None:
            self.overlay.end()
        if self.public:
            # The owner no longer dispatches chat. Silence playback before any
            # delayed shutdown for an unsaved refresh response.
            try:
                if self.music is not None:
                    await self.music.stop()
            finally:
                try:
                    await self._stop_worker()
                finally:
                    await self.client.stop()
        else:
            try:
                if self.music is not None:
                    await self.music.stop()
            finally:
                try:
                    await self.client.stop()
                finally:
                    await self._stop_worker()
        self.logger.info("Application stopped")
