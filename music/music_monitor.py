"""
Spotify / Strawberry の楽曲情報を監視し、
曲変更時にTwitchチャットへ投稿する。
"""

import subprocess


PLAYERS = [
    "spotify",
    "strawberry",
]


def get_playing_music():
    """
    再生中のプレイヤーから楽曲情報を取得する。
    """

    for player in PLAYERS:
        try:
            status = subprocess.run(
                [
                    "playerctl",
                    "--player", player,
                    "status",
                ],
                capture_output=True,
                text=True,
                timeout=3,
            )

            if status.returncode != 0:
                continue

            if status.stdout.strip() != "Playing":
                continue

            metadata = subprocess.run(
                [
                    "playerctl",
                    "--player", player,
                    "metadata",
                    "--format",
                    "{{artist}}|{{title}}|{{album}}",
                ],
                capture_output=True,
                text=True,
                timeout=3,
            )

            if metadata.returncode != 0:
                continue

            values = metadata.stdout.strip().split("|", 2)

            if len(values) != 3:
                continue

            artist, title, album = values

            if not artist or not title:
                continue

            return {
                "player": player,
                "artist": artist,
                "title": title,
                "album": album,
            }

        except (
            subprocess.TimeoutExpired,
            FileNotFoundError,
        ):
            continue

    return None


def format_music_message(music):
    """
    楽曲情報からTwitch投稿用メッセージを生成する。
    """

    return (
        f'「{music["artist"]}」、'
        f'「{music["album"]}」から、'
        f'「{music["title"]}」'
    )