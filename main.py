"""
AivisVoiceBridge のエントリーポイント。

通常起動では Twitch コメント読み上げアプリを常駐起動する。
--audio-test を指定した場合は、OBS 初回設定用の長めの音声テストのみ実行する。
"""

import argparse
import asyncio
import sys

from commands.audio_test import run_audio_test
from core.application import Application
from core.config import (
    TwitchConfigurationError,
    load_config,
    load_public_config,
    validate_twitch_credentials,
)
from twitch.twitch_client import TwitchAuthenticationError


def parse_args():
    """
    コマンドライン引数を解析する。
    """

    parser = argparse.ArgumentParser(
        description="AivisVoiceBridge", allow_abbrev=False
    )

    parser.add_argument(
        "--audio-test",
        action="store_true",
        help="Play a long test voice for OBS audio setup",
    )

    parser.add_argument(
        "--twitch-public", action="store_true",
        help="Public OAuthで自分のチャンネルを読み上げる（楽曲投稿なし）",
    )
    parser.add_argument(
        "--twitch-login", action="store_true",
        help="--twitch-public と併用して新規認証または同一ユーザーの再認証を行う",
    )
    args = parser.parse_args()
    if args.twitch_login and not args.twitch_public:
        parser.error("--twitch-login には --twitch-public が必要です。")
    if args.audio_test and args.twitch_public:
        parser.error("--audio-test と --twitch-public は同時に使用できません。")
    return args


async def run_application(config, *, login=False):
    """
    通常モードでアプリケーションを起動し、終了まで待機する。
    """

    app = Application(config, login=login)

    try:
        await app.start()

        await app.wait()

    finally:
        await app.stop()


async def async_main():
    """
    起動モードを判定し、対応する処理を実行する。
    """

    args = parse_args()
    if args.twitch_public:
        config = load_public_config()
        try:
            await run_application(config, login=args.twitch_login)
        except TwitchAuthenticationError:
            raise
        except Exception:
            raise TwitchAuthenticationError(
                "読み上げを継続できません。音声設定と接続状態を確認してください。"
            ) from None
        return

    config = load_config()

    if args.audio_test:
        await run_audio_test(config)
        return

    validate_twitch_credentials(config)

    await run_application(config)


if __name__ == "__main__":
    try:
        asyncio.run(async_main())

    except (
        TwitchConfigurationError,
        TwitchAuthenticationError,
    ) as error:
        print(
            f"ERROR: {error}",
            file=sys.stderr,
        )
        sys.exit(1)

    except KeyboardInterrupt:
        pass
