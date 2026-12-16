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
from core.runtime_lock import RuntimeBusy, RuntimeLease
from core.config import (
    TwitchConfigurationError,
    load_config,
    load_audio_config,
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

    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--audio-test",
        action="store_true",
        help="Play a long test voice for OBS audio setup",
    )

    mode.add_argument(
        "--twitch-public", dest="twitch_public", action="store_true",
        help="Public OAuthで自分のチャンネルを読み上げる（既定、楽曲投稿なし）",
    )
    mode.add_argument(
        "--twitch-legacy", dest="twitch_public", action="store_false",
        help="設定済みの旧認証方式を明示的に起動する（互換用）",
    )
    parser.set_defaults(twitch_public=True)
    parser.add_argument(
        "--twitch-login", action="store_true",
        help="新規認証または同一ユーザーの再認証を行う",
    )
    args = parser.parse_args()
    if args.twitch_login and (not args.twitch_public or args.audio_test):
        parser.error("--twitch-login は新認証方式の読み上げでのみ使用できます。")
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
    try:
        lease = RuntimeLease()
    except RuntimeBusy as error:
        raise TwitchAuthenticationError(str(error)) from None
    except Exception:
        raise TwitchAuthenticationError("読み上げ起動ロックの保存先を確認してください。") from None
    with lease:
        if args.audio_test:
            await run_audio_test(load_audio_config())
        else:
            await _run_reading(args)


async def _run_reading(args):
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
