"""Read MPRIS player information exclusively through playerctl.

Do not fall back to a different player when the selected instance disappears.
No playback-control commands or shell invocation are used.
"""

import re
import subprocess
import unicodedata
from xml.etree import ElementTree

PLAYER_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,191}\Z")
PLAYER_TIMEOUT = 3
MAX_MESSAGE_LENGTH = 500
MUSIC_PREFIX = "🎵 Now Playing: "

# Markup escaping prevents delimiters inside titles/artists from corrupting
# the fields. The instance check also prevents playerctl's name-prefix match
# from silently selecting another instance.
TRACK_FORMAT = (
    "<track>"
    "<instance>{{markup_escape(playerInstance)}}</instance>"
    "<status>{{markup_escape(status)}}</status>"
    "<artist>{{markup_escape(artist)}}</artist>"
    "<title>{{markup_escape(title)}}</title>"
    "<album>{{markup_escape(album)}}</album>"
    "</track>"
)


TRACK_FORMAT_WITH_ART = TRACK_FORMAT.replace("</track>", "<art>{{markup_escape(mpris:artUrl)}}</art></track>")


def valid_player_name(value):
    return (
        isinstance(value, str)
        and PLAYER_NAME.fullmatch(value) is not None
        and value != "playerctld"
    )


def selected_music_player(config):
    settings = config.get("music")
    player = settings.get("player", "") if isinstance(settings, dict) else ""
    return player if valid_player_name(player) else ""


def music_posting_enabled(config):
    settings = config.get("music")
    return isinstance(settings, dict) and settings.get("enabled") is True


def music_overlay_enabled(config):
    settings = config.get("music")
    return isinstance(settings, dict) and settings.get("obs_enabled") is True


def music_artwork_enabled(config):
    settings = config.get("music")
    return isinstance(settings, dict) and settings.get("artwork_enabled") is True


def music_online_artwork_enabled(config):
    settings = config.get("music")
    return music_artwork_enabled(config) and settings.get("online_artwork") is True


def is_automatic_music_message(event, own_user_id):
    """The own-account Now Playing prefix is reserved for text-only posts."""
    return (bool(own_user_id) and getattr(event, "chatter_user_id", None) == own_user_id
            and isinstance(getattr(getattr(event, "message", None), "text", None), str)
            and event.message.text.startswith(MUSIC_PREFIX))


def _run(*args):
    return subprocess.run(
        ["playerctl", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=PLAYER_TIMEOUT,
        check=False,
    )


def discover_players():
    """Return a safe UI result even without playerctl or a desktop session."""
    try:
        result = _run("--list-all")
    except FileNotFoundError:
        return {"state": "missing", "players": [],
                "message": "playerctlが未導入です。"}
    except (OSError, subprocess.TimeoutExpired):
        return {"state": "unavailable", "players": [],
                "message": "プレイヤー情報を取得できません。デスクトップセッションを確認してください。"}
    if result.returncode:
        # playerctl returns nonzero with no active MPRIS player as well.
        return {"state": "empty", "players": [],
                "message": "プレイヤーを検出できません。対応アプリでメディアを開いて再確認してください。"}
    players = sorted({line.strip() for line in result.stdout.splitlines()
                      if valid_player_name(line.strip())}, key=str.casefold)
    return {"state": "ready" if players else "empty", "players": players,
            "message": "プレイヤーを選択してください。" if players else
                       "プレイヤーを検出できません。対応アプリでメディアを開いて再確認してください。"}


def _clean(value):
    # Keep international characters, punctuation, emoji and directionally
    # neutral visible text; strip control/format characters and fold whitespace.
    return " ".join("".join(
        " " if char.isspace() else char
        for char in value if char.isspace() or unicodedata.category(char) not in ("Cc", "Cf", "Cs")
    ).split())


def get_music_metadata(player):
    """Read one selected MPRIS instance, whether playing or paused."""
    if not valid_player_name(player):
        return None
    try:
        result = _run("--player", player, "metadata", "--format", TRACK_FORMAT_WITH_ART)
        if result.returncode:
            # Some players/playerctl versions omit the optional art expression.
            # Preserve existing metadata rather than making artwork mandatory.
            result = _run("--player", player, "metadata", "--format", TRACK_FORMAT)
        if result.returncode or len(result.stdout) > 65536:
            return None
        xml = ElementTree.fromstring(result.stdout.strip())
        if xml.tag != "track" or xml.findtext("instance") != player:
            return None
        status = xml.findtext("status")
        if status not in ("Playing", "Paused", "Stopped"):
            return None
        title = _clean(xml.findtext("title", ""))
        if not title:
            return None
        art_url = xml.findtext("art", "")
        return {
            "player": player,
            "status": status,
            "artist": _clean(xml.findtext("artist", ""))[:500],
            "title": title[:500],
            "album": _clean(xml.findtext("album", ""))[:500],
            "art_url": art_url if len(art_url) <= 4096 else "",
        }
    except (OSError, subprocess.TimeoutExpired, ElementTree.ParseError, ValueError):
        return None


def get_playing_music(player):
    music = get_music_metadata(player)
    return music if music is not None and music["status"] == "Playing" else None


def format_music_message(music):
    """Text only; no URL, media path, album art or file attachment."""
    artist = _clean(music.get("artist", ""))
    title = _clean(music.get("title", ""))
    album = _clean(music.get("album", ""))
    if not title:
        return ""
    message = MUSIC_PREFIX + (f"{artist} — " if artist else "") + title
    if album:
        message += f"（{album}）"
    if len(message) > MAX_MESSAGE_LENGTH:
        message = message[:MAX_MESSAGE_LENGTH - 1] + "…"
    return message
