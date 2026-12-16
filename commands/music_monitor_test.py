from music.music_monitor import (
    get_playing_music,
    format_music_message,
)


def main():
    from core.config import load_audio_config
    music = get_playing_music(load_audio_config().music_player)

    if music is None:
        print("再生中の音楽が見つかりません。")
        return

    print("=" * 50)
    print(f'Player : {music["player"]}')
    print(f'Artist : {music["artist"]}')
    print(f'Title  : {music["title"]}')
    print(f'Album  : {music["album"]}')
    print()
    print("Twitch Chat Message:")
    print(format_music_message(music))
    print("=" * 50)


if __name__ == "__main__":
    main()