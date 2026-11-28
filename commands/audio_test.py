"""
音声合成エンジンと音声出力の動作確認用コマンド。

通常ユーザーの音声プロファイルを使用して、
Twitchに接続せずにテスト音声を再生する。
"""

from audio.audio_engine import AudioEngine
from audio.factory import create_audio_output
from core.logger import setup_logger
from tts.factory import create_tts_engine_manager


AUDIO_TEST_TEXT = (
    "AivisVoiceBridgeの音声出力テストです。"
    "音声が正常に再生されているか確認してください。"
    "音量、話速、音高は設定画面から調整できます。"
)


async def run_audio_test(config):
    """
    音声出力テストを実行する。

    Twitchには接続せず、TTSエンジンと音声出力のみを使う。
    """

    logger = setup_logger()

    logger.info(
        "AivisVoiceBridge audio test started"
    )

    tts = create_tts_engine_manager(
        config
    )

    output = create_audio_output(
        config,
        logger,
    )

    audio = AudioEngine(output)

    profile = config.voice_profiles["default"]

    try:
        await tts.start()
        await audio.start()

        wav = await tts.synthesize(
            AUDIO_TEST_TEXT,
            profile,
        )

        await audio.output(wav)

    finally:
        await audio.stop()
        await tts.stop()

    logger.info(
        "AivisVoiceBridge audio test finished"
    )
