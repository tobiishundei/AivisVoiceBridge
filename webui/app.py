import json
import asyncio
import hmac
import secrets
import shlex
import signal
import socket
import threading
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request as UrlRequest
from urllib.request import urlopen

from flask import Flask, Response, jsonify, render_template, request
from werkzeug.serving import WSGIRequestHandler, make_server

from core.config import public_client_id, TwitchConfigurationError
from music.music_monitor import discover_players, get_music_metadata, format_music_message, selected_music_player, valid_player_name, music_posting_enabled, music_overlay_enabled, music_artwork_enabled, music_online_artwork_enabled
from music.artwork import artwork_kind, load_artwork
from webui.public_control import PublicControl, ControlError
from services.comment_overlay import OverlaySettings, load_overlay_settings, RANGES, CHOICES, ALERT_TYPES
from services.alert_service import AlertSettings, load_alert_settings
from services.dictionary_store import DictionaryStore, DictionaryError
from services.dictionary_manager import DictionaryManager
from services.shared_dictionary import import_document, encode as encode_shared_dictionary, MAX_FILE_BYTES as SHARED_MAX_BYTES
from webui.instance import HOST, PORT, URL, WEB_LOCK, InstanceLease, InstanceBusy, identity

from core.secure_storage import (
    copy_private_file,
    protect_private_file,
    write_private_json,
)


class QuietPollingRequestHandler(WSGIRequestHandler):
    """Keep errors, actions and app logs; omit only successful status and meter polling."""
    def log_request(self, code="-", size="-"):
        if (getattr(self, "command", None) == "GET" and
                getattr(self, "path", None) in ("/api/public/status", "/api/audio/level", "/api/app/instance", "/api/obs/comments") and str(code) == "200"):
            return
        super().log_request(code, size)


app = Flask(__name__)


PROJECT_ROOT = Path(__file__).resolve().parent.parent
control = PublicControl(PROJECT_ROOT)
_server = None
_quit_lock = threading.Lock()
_quit_requested = False
_dictionary_lock = threading.Lock()
CONTROL_CSRF = secrets.token_urlsafe(32)
OVERLAY_CSRF = secrets.token_urlsafe(32)
CONFIG_PATH = PROJECT_ROOT / "settings" / "config.json"
CONFIG_BACKUP_PATH = PROJECT_ROOT / "settings" / "config.json.backup"
VERSION_PATH = PROJECT_ROOT / "VERSION"
DICTIONARIES_ROOT = PROJECT_ROOT / "dictionaries"

COMMON_DICTIONARY_DIR = (
    DICTIONARIES_ROOT / "common"
)

GAME_DICTIONARY_DIR = (
    DICTIONARIES_ROOT / "game"
)

PERSONAL_DICTIONARY_DIR = (
    DICTIONARIES_ROOT / "personal"
)
VOICE_PROFILE_NAMES = {
    "default": "通常ユーザー",
    "broadcaster": "配信者",
    "moderator": "モデレーター",
    "vip": "VIP",
    "subscriber": "サブスクライバー",
}

TTS_BACKEND_NAMES = {
    "aivis": "AivisSpeech Engine",
    "voicevox": "VOICEVOX Engine",
}

DEFAULT_ENGINE_PORTS = {
    "aivis": 10101,
    "voicevox": 50021,
}

def get_app_version() -> str:
    """
    VERSIONファイルから
    AivisVoiceBridgeのバージョンを取得する。
    """
    if not VERSION_PATH.exists():
        return "development"

    try:
        version = VERSION_PATH.read_text(
            encoding="utf-8"
        ).strip()

    except OSError:
        return "development"

    return version or "development"

def load_config() -> dict[str, Any]:
    """
    既存の機密ファイルを保護し、
    settings/config.jsonを読み込む。
    """

    protect_private_file(CONFIG_BACKUP_PATH)

    if not protect_private_file(CONFIG_PATH):
        raise FileNotFoundError(
            "settings/config.json が見つかりません。"
            " config.json.example をコピーして作成してください。"
        )

    try:
        with CONFIG_PATH.open(
            "r",
            encoding="utf-8",
        ) as file:
            config = json.load(file)

    except (
        json.JSONDecodeError,
        UnicodeDecodeError,
    ):
        raise ValueError(
            "settings/config.json のJSON形式、"
            "または文字コードが正しくありません。"
        ) from None

    if not isinstance(config, dict):
        raise ValueError(
            "settings/config.json のルートは"
            "JSONオブジェクトである必要があります。"
        )

    # Public Web UI must never chmod, move or read legacy token files.
    return config


def save_config(
    config: dict[str, Any],
) -> None:
    """
    設定ファイルを安全に保存する。

    1. 現在のconfig.jsonの権限を保護
    2. 安全なバックアップを作成
    3. 新しい設定をアトミックに保存
    """

    if protect_private_file(CONFIG_PATH):
        copy_private_file(
            CONFIG_PATH,
            CONFIG_BACKUP_PATH,
        )

    write_private_json(
        CONFIG_PATH,
        config,
        ensure_ascii=False,
        indent=2,
        trailing_newline=True,
    )

def get_engine_information(
    config: dict[str, Any],
) -> dict[str, Any]:
    """
    設定から現在の音声エンジン情報を取得する。
    """
    tts_config = config.get("tts", {})

    if not isinstance(tts_config, dict):
        tts_config = {}

    backend = str(
        tts_config.get("backend", "aivis")
    ).lower()

    if backend == "aivis":
        engine_name = "AivisSpeech Engine"
        engine_config = config.get("aivis", {})

    elif backend == "voicevox":
        engine_name = "VOICEVOX Engine"
        engine_config = config.get("voicevox", {})

    else:
        engine_name = f"不明なエンジン（{backend}）"
        engine_config = {}

    if not isinstance(engine_config, dict):
        engine_config = {}

    host = str(
        engine_config.get("host", "127.0.0.1")
    )

    try:
        port = int(
            engine_config.get("port", 0)
        )
    except (TypeError, ValueError):
        port = 0

    if port > 0:
        base_url = f"http://{host}:{port}"
    else:
        base_url = ""

    return {
        "backend": backend,
        "engine_name": engine_name,
        "host": host,
        "port": port,
        "base_url": base_url,
    }


def get_engine_information_by_backend(
    config: dict[str, Any],
    backend: str,
) -> dict[str, Any]:
    """
    指定されたbackendの接続情報を取得する。
    """
    backend = str(backend).strip().lower()

    if backend not in TTS_BACKEND_NAMES:
        raise ValueError(
            "音声エンジンが正しくありません。"
        )

    engine_config = config.get(
        backend,
        {},
    )

    if not isinstance(engine_config, dict):
        engine_config = {}

    host = str(
        engine_config.get(
            "host",
            "127.0.0.1",
        )
    ).strip()

    default_port = DEFAULT_ENGINE_PORTS[
        backend
    ]

    try:
        port = int(
            engine_config.get(
                "port",
                default_port,
            )
        )

    except (TypeError, ValueError):
        port = default_port

    if not 1 <= port <= 65535:
        port = default_port

    return {
        "backend": backend,
        "engine_name": TTS_BACKEND_NAMES[backend],
        "host": host,
        "port": port,
        "base_url": f"http://{host}:{port}",
    }


def get_voice_settings(
    config: dict[str, Any],
    profile_name: str,
) -> dict[str, Any]:
    """
    指定されたvoicesプロフィールから
    現在の音声設定を取得する。
    """
    settings = {
        "backend": str(
            config.get(
                "tts",
                {},
            ).get(
                "backend",
                "aivis",
            )
        ),
        "speaker": None,
        "speed": 1.0,
        "pitch": 0.0,
        "volume": 1.0,
        "enabled": True,
    }

    voices = config.get("voices", {})

    if not isinstance(voices, dict):
        return settings

    voice_profile = voices.get(
        profile_name,
        {},
    )

    if not isinstance(voice_profile, dict):
        return settings

    backend = str(
        voice_profile.get(
            "backend",
            settings["backend"],
        )
    ).strip().lower()

    if backend in TTS_BACKEND_NAMES:
        settings["backend"] = backend

    speaker_id = voice_profile.get("speaker")

    if not isinstance(speaker_id, bool):
        try:
            settings["speaker"] = int(
                speaker_id
            )
        except (TypeError, ValueError):
            pass

    try:
        speed = float(
            voice_profile.get("speed", 1.0)
        )

        if 0.5 <= speed <= 2.0:
            settings["speed"] = speed

    except (TypeError, ValueError):
        pass

    try:
        pitch = float(
            voice_profile.get("pitch", 0.0)
        )

        if -0.15 <= pitch <= 0.15:
            settings["pitch"] = pitch

    except (TypeError, ValueError):
        pass

    try:
        volume = float(
            voice_profile.get("volume", 1.0)
        )

        if 0.0 <= volume <= 2.0:
            settings["volume"] = volume

    except (TypeError, ValueError):
        pass

    enabled = voice_profile.get(
        "enabled",
        True,
    )

    if isinstance(enabled, bool):
        settings["enabled"] = enabled

    return settings

def get_twitch_settings(
    config: dict[str, Any],
) -> dict[str, str]:
    """
    Twitch接続に関する基本設定を取得する。
    """
    channel = str(
        config.get("channel", "")
    ).strip()

    redirect_uri = str(
        config.get(
            "redirect_uri",
            "http://localhost:17563",
        )
    ).strip()

    return {
        "channel": channel,
        "redirect_uri": redirect_uri,
    }

def dictionary_store():
    return DictionaryStore(DICTIONARIES_ROOT)


def get_available_game_dictionaries() -> list[str]:
    return dictionary_store().games()


def dictionary_snapshot(config):
    return dictionary_store().snapshot(config.get("game_dictionary", ""))


def get_dictionary_status(config: dict[str, Any]) -> dict[str, Any]:
    return dictionary_snapshot(config).status()


def parse_game_dictionary(value: Any) -> str:
    if not isinstance(value, str):
        raise DictionaryError("ゲーム辞書の指定が不正です。")
    game = value.strip()
    if game and game not in get_available_game_dictionaries():
        raise DictionaryError("選択されたゲーム辞書は存在しません。")
    return game


def update_dictionary_settings(config: dict[str, Any], game_dictionary: str) -> None:
    config["game_dictionary"] = game_dictionary


def get_speech_settings(
    config: dict[str, Any],
) -> dict[str, Any]:
    """
    speechセクションから読み上げ基本設定を取得する。
    """
    settings = {
        "max_length": 120,
        "cooldown": 3.0,
        "skip_url_only": True,
        "skip_empty": True,
    }

    speech_config = config.get("speech", {})

    if not isinstance(speech_config, dict):
        return settings

    max_length = speech_config.get(
        "max_length",
        120,
    )

    if not isinstance(max_length, bool):
        try:
            parsed_max_length = int(max_length)

            if 1 <= parsed_max_length <= 1000:
                settings["max_length"] = (
                    parsed_max_length
                )

        except (TypeError, ValueError):
            pass

    cooldown = speech_config.get(
        "cooldown",
        3.0,
    )

    if not isinstance(cooldown, bool):
        try:
            parsed_cooldown = float(cooldown)

            if 0.0 <= parsed_cooldown <= 60.0:
                settings["cooldown"] = parsed_cooldown

        except (TypeError, ValueError):
            pass

    skip_url_only = speech_config.get(
        "skip_url_only",
        True,
    )

    if isinstance(skip_url_only, bool):
        settings["skip_url_only"] = skip_url_only

    skip_empty = speech_config.get(
        "skip_empty",
        True,
    )

    if isinstance(skip_empty, bool):
        settings["skip_empty"] = skip_empty

    return settings

def get_all_voice_profiles(
    config: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    """
    Web UIで扱う全音声プロフィールを取得する。
    """
    profiles: dict[str, dict[str, Any]] = {}

    for profile_name in VOICE_PROFILE_NAMES:
        profiles[profile_name] = get_voice_settings(
            config,
            profile_name,
        )

    return profiles

def update_voice_profile(
    config: dict[str, Any],
    profile_name: str,
    backend: str,
    speaker_id: int,
    speed: float,
    pitch: float,
    volume: float,
    enabled: bool,
) -> None:
    """
    指定されたvoicesプロフィールを更新する。
    """
    if profile_name not in VOICE_PROFILE_NAMES:
        raise ValueError(
            "保存対象の音声プロフィールが正しくありません。"
        )

    if backend not in TTS_BACKEND_NAMES:
        raise ValueError(
            "音声エンジンが正しくありません。"
        )

    voices = config.get("voices")

    if not isinstance(voices, dict):
        voices = {}
        config["voices"] = voices

    voice_profile = voices.get(profile_name)

    if not isinstance(voice_profile, dict):
        voice_profile = {}
        voices[profile_name] = voice_profile

    voice_profile["backend"] = backend
    voice_profile["speaker"] = speaker_id
    voice_profile["speed"] = speed
    voice_profile["pitch"] = pitch
    voice_profile["volume"] = volume
    voice_profile["enabled"] = enabled


def request_json(
    url: str,
    timeout: float = 3,
) -> Any:
    """
    指定URLへGETリクエストを送り、
    JSONレスポンスをPythonの値へ変換する。
    """
    with urlopen(
        url,
        timeout=timeout,
    ) as response:
        response_text = (
            response.read()
            .decode("utf-8")
            .strip()
        )

    try:
        return json.loads(response_text)

    except json.JSONDecodeError as error:
        raise ValueError(
            "音声エンジンからJSON形式ではない"
            "応答が返されました。"
        ) from error

def post_json(
    url: str,
    data: Any,
    timeout: float = 10,
) -> Any:
    """
    JSONをPOSTし、JSONレスポンスを取得する。
    """
    body = json.dumps(
        data,
        ensure_ascii=False,
    ).encode("utf-8")

    url_request = UrlRequest(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
        },
    )

    with urlopen(
        url_request,
        timeout=timeout,
    ) as response:
        response_text = (
            response.read()
            .decode("utf-8")
            .strip()
        )

    try:
        return json.loads(response_text)

    except json.JSONDecodeError as error:
        raise ValueError(
            "音声エンジンからJSON形式ではない"
            "応答が返されました。"
        ) from error


def post_for_binary(
    url: str,
    data: Any,
    timeout: float = 30,
) -> bytes:
    """
    JSONをPOSTし、音声などのバイナリデータを取得する。
    """
    body = json.dumps(
        data,
        ensure_ascii=False,
    ).encode("utf-8")

    url_request = UrlRequest(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
        },
    )

    with urlopen(
        url_request,
        timeout=timeout,
    ) as response:
        return response.read()

def parse_float_setting(
    value: Any,
    setting_name: str,
    minimum: float,
    maximum: float,
) -> float:
    """
    Web UIから送られた音声設定をfloatへ変換し、
    許可範囲内か確認する。
    """
    if isinstance(value, bool):
        raise ValueError(
            f"{setting_name}の値が正しくありません。"
        )

    try:
        parsed_value = float(value)

    except (TypeError, ValueError) as error:
        raise ValueError(
            f"{setting_name}の値が正しくありません。"
        ) from error

    if not minimum <= parsed_value <= maximum:
        raise ValueError(
            f"{setting_name}は"
            f"{minimum}～{maximum}の範囲で指定してください。"
        )

    return parsed_value

def parse_engine_host(
    value: Any,
) -> str:
    """
    音声エンジンのホスト名を検証する。

    localhost、IPアドレス、一般的なホスト名を想定する。
    URLやパスは受け付けない。
    """
    host = str(value).strip()

    if not host:
        raise ValueError(
            "ホストを入力してください。"
        )

    if len(host) > 253:
        raise ValueError(
            "ホスト名が長すぎます。"
        )

    forbidden_characters = {
        "/",
        "\\",
        ":",
        "?",
        "#",
        "@",
        " ",
        "\t",
        "\n",
    }

    if any(
        character in host
        for character in forbidden_characters
    ):
        raise ValueError(
            "ホストにはURLやポートを含めず、"
            "ホスト名またはIPアドレスだけを入力してください。"
        )

    return host

def parse_twitch_channel(
    value: Any,
) -> str:
    """
    Twitchチャンネル名を検証する。

    URLではなく、チャンネル名だけを保存する。
    """
    channel = str(value).strip()

    if not channel:
        raise ValueError(
            "Twitchチャンネル名を入力してください。"
        )

    if len(channel) > 25:
        raise ValueError(
            "Twitchチャンネル名が長すぎます。"
        )

    allowed_characters = set(
        "abcdefghijklmnopqrstuvwxyz"
        "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
        "0123456789_"
    )

    if any(
        character not in allowed_characters
        for character in channel
    ):
        raise ValueError(
            "Twitchチャンネル名には、"
            "半角英数字とアンダースコアだけを使用してください。"
        )

    return channel.lower()

def parse_redirect_uri(
    value: Any,
) -> str:
    """
    Twitch認証用Redirect URIを検証する。
    """
    redirect_uri = str(value).strip()

    if not redirect_uri:
        raise ValueError(
            "Redirect URIを入力してください。"
        )

    if len(redirect_uri) > 500:
        raise ValueError(
            "Redirect URIが長すぎます。"
        )

    if not (
        redirect_uri.startswith("http://")
        or redirect_uri.startswith("https://")
    ):
        raise ValueError(
            "Redirect URIは"
            "http:// または https:// から始めてください。"
        )

    if any(
        character in redirect_uri
        for character in ("\n", "\r", "\t", " ")
    ):
        raise ValueError(
            "Redirect URIに空白や改行は使用できません。"
        )

    return redirect_uri

def parse_speech_max_length(
    value: Any,
) -> int:
    """
    最大読み上げ文字数を検証する。
    """
    if isinstance(value, bool):
        raise ValueError(
            "最大読み上げ文字数が正しくありません。"
        )

    try:
        max_length = int(value)

    except (TypeError, ValueError) as error:
        raise ValueError(
            "最大読み上げ文字数は整数で"
            "入力してください。"
        ) from error

    if not 1 <= max_length <= 1000:
        raise ValueError(
            "最大読み上げ文字数は"
            "1～1000の範囲で指定してください。"
        )

    return max_length


def parse_speech_cooldown(
    value: Any,
) -> float:
    """
    コメント間の読み上げ間隔を検証する。
    """
    if isinstance(value, bool):
        raise ValueError(
            "読み上げ間隔が正しくありません。"
        )

    try:
        cooldown = float(value)

    except (TypeError, ValueError) as error:
        raise ValueError(
            "読み上げ間隔は数値で入力してください。"
        ) from error

    if not 0.0 <= cooldown <= 60.0:
        raise ValueError(
            "読み上げ間隔は"
            "0～60秒の範囲で指定してください。"
        )

    return cooldown

def update_speech_settings(
    config: dict[str, Any],
    max_length: int,
    cooldown: float,
    skip_url_only: bool,
    skip_empty: bool,
) -> None:
    """
    speechセクションの基本設定を更新する。
    """
    speech_config = config.get("speech")

    if not isinstance(speech_config, dict):
        speech_config = {}
        config["speech"] = speech_config

    speech_config["max_length"] = max_length
    speech_config["cooldown"] = cooldown
    speech_config["skip_url_only"] = skip_url_only
    speech_config["skip_empty"] = skip_empty

def update_twitch_settings(
    config: dict[str, Any],
    channel: str,
    redirect_uri: str,
) -> None:
    """
    TwitchチャンネルとRedirect URIを更新する。
    """
    config["channel"] = channel
    config["redirect_uri"] = redirect_uri

def parse_engine_port(
    value: Any,
) -> int:
    """
    音声エンジンのポート番号を検証する。
    """
    if isinstance(value, bool):
        raise ValueError(
            "ポート番号が正しくありません。"
        )

    try:
        port = int(value)

    except (TypeError, ValueError) as error:
        raise ValueError(
            "ポート番号が正しくありません。"
        ) from error

    if not 1 <= port <= 65535:
        raise ValueError(
            "ポート番号は1～65535の範囲で"
            "指定してください。"
        )

    return port

def update_engine_settings(
    config: dict[str, Any],
    backend: str,
    host: str,
    port: int,
) -> None:
    """
    選択された音声エンジンと接続先を更新する。
    """
    if backend not in TTS_BACKEND_NAMES:
        raise ValueError(
            "音声エンジンの種類が正しくありません。"
        )

    tts_config = config.get("tts")

    if not isinstance(tts_config, dict):
        tts_config = {}
        config["tts"] = tts_config

    tts_config["backend"] = backend

    engine_config = config.get(backend)

    if not isinstance(engine_config, dict):
        engine_config = {}
        config[backend] = engine_config

    engine_config["host"] = host
    engine_config["port"] = port

def format_version(version: Any) -> str:
    """
    /versionの応答を画面表示用の文字列に変換する。
    """
    if isinstance(version, str):
        return version

    return json.dumps(
        version,
        ensure_ascii=False,
    )


def normalize_speakers(
    speakers_data: Any,
) -> list[dict[str, Any]]:
    """
    /speakersの応答を画面表示用に整形する。
    """
    if not isinstance(speakers_data, list):
        raise ValueError(
            "話者一覧の応答形式が正しくありません。"
        )

    normalized_speakers: list[dict[str, Any]] = []

    for speaker in speakers_data:
        if not isinstance(speaker, dict):
            continue

        speaker_name = str(
            speaker.get("name", "名前不明")
        )

        speaker_uuid = str(
            speaker.get("speaker_uuid", "")
        )

        styles_data = speaker.get("styles", [])

        if not isinstance(styles_data, list):
            styles_data = []

        normalized_styles: list[dict[str, Any]] = []

        for style in styles_data:
            if not isinstance(style, dict):
                continue

            style_name = str(
                style.get("name", "スタイル名不明")
            )

            style_id = style.get("id")

            if isinstance(style_id, bool):
                continue

            try:
                style_id = int(style_id)
            except (TypeError, ValueError):
                continue

            normalized_styles.append({
                "name": style_name,
                "id": style_id,
            })

        normalized_speakers.append({
            "name": speaker_name,
            "speaker_uuid": speaker_uuid,
            "styles": normalized_styles,
        })

    return normalized_speakers


def find_style(
    speakers: list[dict[str, Any]],
    style_id: int,
) -> dict[str, str] | None:
    """
    話者一覧から指定されたスタイルIDを探す。
    """
    for speaker in speakers:
        styles = speaker.get("styles", [])

        if not isinstance(styles, list):
            continue

        for style in styles:
            if style.get("id") == style_id:
                return {
                    "speaker_name": str(
                        speaker.get("name", "名前不明")
                    ),
                    "style_name": str(
                        style.get("name", "スタイル名不明")
                    ),
                }

    return None


def check_engine_and_get_speakers(
    engine: dict[str, Any],
) -> dict[str, Any]:
    """
    音声エンジンの接続確認を行い、
    成功した場合は話者一覧も取得する。
    """
    base_url = engine.get("base_url", "")

    if not base_url:
        return {
            "success": False,
            "message": "接続先が正しく設定されていません。",
            "version": None,
            "speakers": [],
        }

    version_url = f"{base_url}/version"
    speakers_url = f"{base_url}/speakers"

    try:
        version_data = request_json(
            version_url,
            timeout=3,
        )

        speakers_data = request_json(
            speakers_url,
            timeout=5,
        )

        speakers = normalize_speakers(
            speakers_data
        )

        return {
            "success": True,
            "message": (
                f"{engine['engine_name']} に接続できました。"
            ),
            "version": format_version(version_data),
            "speakers": speakers,
        }

    except HTTPError as error:
        return {
            "success": False,
            "message": (
                "音声エンジンからHTTPエラーが返されました。"
                f" ステータスコード: {error.code}"
            ),
            "version": None,
            "speakers": [],
        }

    except URLError as error:
        reason = error.reason

        if isinstance(reason, ConnectionRefusedError):
            detail = "接続が拒否されました。"
        else:
            detail = str(reason)

        return {
            "success": False,
            "message": (
                f"{engine['engine_name']} に接続できませんでした。"
                f" {detail}"
            ),
            "version": None,
            "speakers": [],
        }

    except (TimeoutError, socket.timeout):
        return {
            "success": False,
            "message": (
                "音声エンジンへの接続が"
                "タイムアウトしました。"
            ),
            "version": None,
            "speakers": [],
        }

    except UnicodeDecodeError:
        return {
            "success": False,
            "message": (
                "音声エンジンからの応答を"
                "読み取れませんでした。"
            ),
            "version": None,
            "speakers": [],
        }

    except ValueError as error:
        return {
            "success": False,
            "message": str(error),
            "version": None,
            "speakers": [],
        }


def render_index(
    connection_result: dict[str, Any] | None = None,
    save_result: dict[str, Any] | None = None,
):
    """
    設定画面を表示するための共通処理。
    """
    try:
        config = load_config()
        engine = get_engine_information(config)
        voice_profiles = get_all_voice_profiles(
            config
        )
        speech_settings = get_speech_settings(
            config
        )
        twitch_settings = get_twitch_settings(
            config
        )
        dictionary_status = (
            get_dictionary_status(config)
        )
        return render_template(
            "index.html",
            config_loaded=True,
            legacy_configured=all(key in config for key in ("client_id", "client_secret", "channel", "redirect_uri", "token_file", "scopes")),
            error_message=None,
            engine=engine,
            engine_connections={
                backend: get_engine_information_by_backend(config, backend)
                for backend in TTS_BACKEND_NAMES
            },
            setup_command_prefix="cd -- " + shlex.quote(str(PROJECT_ROOT)) + " && ",
            config_path=str(CONFIG_PATH),
            backup_path=str(CONFIG_BACKUP_PATH),
            connection_result=connection_result,
            save_result=save_result,
            music_player=selected_music_player(config),
            music_enabled=music_posting_enabled(config),
            music_obs_enabled=music_overlay_enabled(config),
            music_artwork_enabled=music_artwork_enabled(config),
            music_online_artwork=music_online_artwork_enabled(config),
            obs_settings=load_overlay_settings(config).to_dict(),
            obs_defaults=OverlaySettings().to_dict(),
            alert_settings=load_alert_settings(config).to_dict(),
            voice_profiles=voice_profiles,
            voice_profile_names=VOICE_PROFILE_NAMES,
            tts_backend_names=TTS_BACKEND_NAMES,
            default_engine_ports=DEFAULT_ENGINE_PORTS,
            speech_settings=speech_settings,
            twitch_settings=twitch_settings,
            dictionary_status=dictionary_status,
            app_version=get_app_version(),
        )

    except (FileNotFoundError, ValueError) as error:
        return render_template(
            "index.html",
            config_loaded=False,
            legacy_configured=False,
            error_message=str(error),
            engine=None,
            config_path=str(CONFIG_PATH),
            backup_path=str(CONFIG_BACKUP_PATH),
            connection_result=None,
            save_result=save_result,
            voice_profiles={},
            voice_profile_names=VOICE_PROFILE_NAMES,
            tts_backend_names=TTS_BACKEND_NAMES,
            default_engine_ports=DEFAULT_ENGINE_PORTS,
            speech_settings={
                "max_length": 120,
                "cooldown": 3.0,
                "skip_url_only": True,
                "skip_empty": True,
            },
            twitch_settings={
                "channel": "",
                "redirect_uri": "http://localhost:17563",
            },
            dictionary_status={
                "selected_game": "",
                "available_games": [],
                "common": {
                    "directory": str(
                        COMMON_DICTIONARY_DIR
                    ),
                    "exists": False,
                    "file_count": 0,
                    "entry_count": 0,
                    "files": [],
                    "errors": [],
                },
                "game": {
                    "directory": "",
                    "exists": False,
                    "file_count": 0,
                    "entry_count": 0,
                    "files": [],
                    "errors": [],
                },
                "personal": {
                    "directory": str(
                        PERSONAL_DICTIONARY_DIR
                    ),
                    "exists": False,
                    "file_count": 0,
                    "entry_count": 0,
                    "files": [],
                    "errors": [],
                },
                "effective_entry_count": 0,
                "has_errors": True,
                "errors": [
                    "設定ファイルを読み込めないため、"
                    "辞書状態を確認できません。"
                ],
            },
            app_version=get_app_version(),
        )

@app.before_request
def require_local_browser():
    # Do not accept an arbitrary hostname (DNS rebinding) or cross-site writes.
    if request.host not in ("127.0.0.1:17564", "localhost:17564",
                            "127.0.0.1", "localhost"):
        return "Local Web UI only", 403
    expected = "http://" + request.host
    origin = request.headers.get("Origin")
    if request.headers.get("Sec-Fetch-Site") == "cross-site" or (origin is not None and origin != expected):
        return "Forbidden", 403
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        referer = urlsplit(request.headers.get("Referer", ""))
        if origin != expected and (referer.scheme + "://" + referer.netloc != expected):
            return "Forbidden", 403


@app.after_request
def privacy_headers(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.context_processor
def public_ui_context():
    try:
        public_client_id()
        configured = True
    except TwitchConfigurationError:
        configured = False
    return dict(control_csrf=CONTROL_CSRF, public_configured=configured)


def control_request_valid():
    return hmac.compare_digest(request.headers.get("X-AVB-CSRF", "").encode(), CONTROL_CSRF.encode())


@app.get("/obs/comments")
def obs_comments():
    nonce = secrets.token_urlsafe(24)
    response = Response(render_template("obs_comments.html", overlay_csrf=OVERLAY_CSRF, nonce=nonce),
                        content_type="text/html; charset=utf-8")
    response.headers["Content-Security-Policy"] = (
        f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
        "connect-src 'self'; img-src blob:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    )
    return response


@app.get("/api/obs/comments")
def obs_comment_data():
    # The read-only overlay does not receive the privileged control token.
    if not hmac.compare_digest(request.headers.get("X-AVB-Overlay", "").encode(), OVERLAY_CSRF.encode()):
        return jsonify(message="Forbidden"), 403
    return jsonify(control.overlay.snapshot())


@app.get("/api/obs/art/<art_id>")
def obs_artwork(art_id):
    if not hmac.compare_digest(request.headers.get("X-AVB-Overlay", "").encode(), OVERLAY_CSRF.encode()):
        return jsonify(message="Forbidden"), 403
    if len(art_id) != 32 or any(c not in "0123456789abcdef" for c in art_id):
        return "", 404
    image = control.overlay.artwork(art_id)
    return Response(image.data, content_type=image.mime) if image is not None else ("", 404)


@app.post("/api/obs/clear")
def obs_clear():
    if not control_request_valid():
        return jsonify(message="操作画面を開き直してください。"), 403
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or body.get("confirm") is not True:
        return jsonify(message="表示消去の確認が必要です。"), 400
    control.overlay.clear()
    return jsonify(cleared=True)


@app.post("/api/obs/test-alert")
def obs_test_alert():
    if not control_request_valid():
        return jsonify(message="操作画面を開き直してください。"), 403
    body = request.get_json(silent=True)
    event = body.get("event") if isinstance(body, dict) else None
    if not isinstance(event, str) or event not in ALERT_TYPES:
        return jsonify(message="通知の種類が不正です。"), 400
    try:
        control.test_alert(event)
    except ControlError as exc:
        return jsonify(message=str(exc)), 409
    except Exception:
        return jsonify(message="通知の結果を確認できませんでした。"), 500
    return jsonify(message="テスト通知を受け付けました。")


@app.post("/save-alert-settings")
def save_alert_settings():
    if not hmac.compare_digest(request.form.get("alert_csrf", "").encode(), CONTROL_CSRF.encode()):
        return "Forbidden", 403
    try:
        settings = AlertSettings(**{key: request.form.get(key) == "on"
                                    for key in AlertSettings().to_dict()})
        config = load_config()
        previous = config.get("alerts")
        config["alerts"] = {**(previous if isinstance(previous, dict) else {}), **settings.to_dict()}
        save_config(config)
        return render_index(save_result={"success": True, "message": "通知設定を保存しました。次回の読み上げ開始時に反映します。"})
    except (ValueError, FileNotFoundError, OSError):
        return render_index(save_result={"success": False, "message": "通知設定を保存できませんでした。"})


@app.post("/save-obs-settings")
def save_obs_settings():
    if not control_request_valid():
        # Form submission has Origin/Referer checked; a distinct form token
        # is accepted since plain HTML forms cannot send custom headers.
        submitted = request.form.get("obs_csrf", "")
        if not hmac.compare_digest(submitted.encode(), CONTROL_CSRF.encode()):
            return "Forbidden", 403
    try:
        values = {name: int(request.form.get(name, "")) for name in RANGES}
        values.update({name: request.form.get(name, "") for name in CHOICES})
        settings = OverlaySettings.from_mapping(values, strict=True)
        config = load_config()
        previous = config.get("obs_overlay")
        config["obs_overlay"] = {**(previous if isinstance(previous, dict) else {}), **settings.to_dict()}
        save_config(config)
        control.overlay.configure(settings)
        return render_index(save_result={"success": True, "message": "OBS表示設定を保存・反映しました。"})
    except (ValueError, FileNotFoundError, OSError):
        return render_index(save_result={"success": False, "message": "OBS表示設定を保存できませんでした。設定値を確認してください。"})


@app.get("/api/app/instance")
def app_instance():
    # Nonsecret identity used only to distinguish this installation from a
    # different service on the fixed loopback port.
    return jsonify(identity(PROJECT_ROOT))


@app.post("/api/app/quit")
def app_quit():
    global _quit_requested
    if not control_request_valid():
        return jsonify(message="操作画面を開き直してください。"), 403
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or body.get("confirm") is not True:
        return jsonify(message="終了の確認が必要です。"), 400
    with _quit_lock:
        server = _server
        if server is None:
            return jsonify(message="このWeb UIを終了できません。"), 409
        if _quit_requested:
            return jsonify(success=True)
        state = control.prepare_quit()
        if state == "blocked":
            return jsonify(message="認証情報の保存または停止状態を確認してから終了してください。"), 409
        if state == "pending":
            control.stop()
            return jsonify(success=True, pending=True), 202
        _quit_requested = True
    response = jsonify(success=True)
    def after_response():
        threading.Thread(target=server.shutdown, name="AVB-WebUI-Quit", daemon=True).start()
    response.call_on_close(after_response)
    return response


@app.get("/api/public/status")
def public_status():
    if not control_request_valid():
        return jsonify(message="操作画面を開き直してください。"), 403
    return jsonify(control.state())


@app.get("/api/audio/level")
def audio_level():
    if not control_request_valid():
        return jsonify(message="操作画面を開き直してください。"), 403
    return jsonify(control.audio_level())


@app.post("/api/public/action")
def public_action():
    if not control_request_valid():
        return jsonify(message="操作画面を開き直してください。"), 403
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify(message="操作を確認してください。"), 400
    action = payload.get("action")
    try:
        if action in ("authorize", "authorize_music", "authorize_alerts", "authorize_all", "start", "disconnect"):
            if action == "authorize_music" and payload.get("confirm") is not True:
                return jsonify(message="楽曲投稿権限の追加確認が必要です。"), 400
            if action in ("authorize_alerts", "authorize_all") and payload.get("confirm") is not True:
                return jsonify(message="配信イベント権限の追加確認が必要です。"), 400
            if action == "disconnect" and payload.get("confirm") is not True:
                return jsonify(message="ローカル認証解除の確認が必要です。"), 400
            control.launch(action)
        elif action == "repair_permissions":
            if payload.get("confirm") is not True:
                return jsonify(message="権限変更の確認が必要です。"), 400
            control.repair_permissions(payload.get("expected_mode"))
        elif action == "stop":
            if not control.stop():
                return jsonify(message="停止可能な処理はありません。"), 409
        elif action == "retry_save":
            if not control.retry_save():
                return jsonify(message="保存の再試行を待っていません。"), 409
        else:
            return jsonify(message="操作を確認してください。"), 400
    except (ControlError, TwitchConfigurationError) as error:
        return jsonify(message=str(error)), 409
    except Exception:
        return jsonify(message="操作を開始できませんでした。"), 500
    return jsonify(accepted=True), 202


@app.post("/prepare-twitch-reauth")
def prepare_twitch_reauth():
    # The previous UI moved credential files. Keep all legacy files intact.
    return render_index(save_result={
        "success": False,
        "message": "旧認証のトークンは変更していません。新しいTwitch認証欄をご利用ください。",
    })


@app.get("/")
def index():
    """
    AivisVoiceBridgeの設定画面を表示する。
    """
    return render_index()


@app.post("/check-engine")
def check_engine():
    """
    現在設定されている音声エンジンへ接続し、
    話者一覧を取得する。
    """
    try:
        config = load_config()
        engine = get_engine_information(config)

        connection_result = (
            check_engine_and_get_speakers(engine)
        )

    except (FileNotFoundError, ValueError) as error:
        connection_result = {
            "success": False,
            "message": str(error),
            "version": None,
            "speakers": [],
        }

    return render_index(
        connection_result=connection_result,
    )


@app.get("/api/engine-speakers/<backend>")
def api_engine_speakers(
    backend: str,
):
    """
    指定されたTTSエンジンへ接続し、
    話者・スタイル一覧を返す。
    """
    try:
        config = load_config()

        engine = (
            get_engine_information_by_backend(
                config,
                backend,
            )
        )

        result = (
            check_engine_and_get_speakers(
                engine
            )
        )

        status_code = (
            200
            if result["success"]
            else 502
        )

        return jsonify(result), status_code

    except (
        FileNotFoundError,
        ValueError,
        OSError,
    ) as error:
        return jsonify({
            "success": False,
            "message": str(error),
            "version": None,
            "speakers": [],
        }), 400


@app.post("/save-voice-profile")
def save_voice_profile():
    """
    選択された役割の音声設定を保存する。
    """
    profile_name = request.form.get(
        "profile_name",
        "",
    ).strip()

    if profile_name not in VOICE_PROFILE_NAMES:
        return render_index(
            save_result={
                "success": False,
                "message": (
                    "保存対象の音声プロフィールが"
                    "正しくありません。"
                ),
            }
        )

    backend = request.form.get(
        "profile_backend",
        "",
    ).strip().lower()

    if backend not in TTS_BACKEND_NAMES:
        return render_index(
            save_result={
                "success": False,
                "message": (
                    "音声エンジンが正しくありません。"
                ),
            }
        )

    raw_style_id = request.form.get(
        "style_id",
        "",
    ).strip()

    raw_speed = request.form.get(
        "speed",
        "",
    ).strip()

    raw_pitch = request.form.get(
        "pitch",
        "",
    ).strip()

    raw_volume = request.form.get(
        "volume",
        "",
    ).strip()

    raw_enabled = request.form.get(
        "enabled",
        "",
    )

    enabled = raw_enabled == "on"

    try:
        style_id = int(raw_style_id)

    except ValueError:
        return render_index(
            save_result={
                "success": False,
                "message": (
                    "スタイルIDが正しくありません。"
                ),
            }
        )

    if style_id < 0:
        return render_index(
            save_result={
                "success": False,
                "message": (
                    "スタイルIDが正しくありません。"
                ),
            }
        )

    try:
        speed = parse_float_setting(
            raw_speed,
            "話速",
            0.5,
            2.0,
        )

        pitch = parse_float_setting(
            raw_pitch,
            "音高",
            -0.15,
            0.15,
        )

        volume = parse_float_setting(
            raw_volume,
            "音量",
            0.0,
            2.0,
        )

    except ValueError as error:
        return render_index(
            save_result={
                "success": False,
                "message": str(error),
            }
        )

    try:
        config = load_config()
        engine = (
            get_engine_information_by_backend(
                config,
                backend,
            )
        )

        connection_result = (
            check_engine_and_get_speakers(engine)
        )

        if not connection_result["success"]:
            return render_index(
                connection_result=connection_result,
                save_result={
                    "success": False,
                    "message": (
                        "音声エンジンへ接続できないため、"
                        "設定を保存しませんでした。"
                    ),
                },
            )

        speakers = connection_result["speakers"]

        selected_style = find_style(
            speakers,
            style_id,
        )

        if selected_style is None:
            return render_index(
                connection_result=connection_result,
                save_result={
                    "success": False,
                    "message": (
                        "選択されたスタイルIDは、"
                        "現在の音声エンジンに存在しません。"
                    ),
                },
            )

        update_voice_profile(
            config=config,
            profile_name=profile_name,
            backend=backend,
            speaker_id=style_id,
            speed=speed,
            pitch=pitch,
            volume=volume,
            enabled=enabled,
        )

        save_config(config)

        speaker_name = (
            selected_style["speaker_name"]
        )

        style_name = (
            selected_style["style_name"]
        )

        profile_label = VOICE_PROFILE_NAMES[
            profile_name
        ]

        engine_label = TTS_BACKEND_NAMES[
            backend
        ]

        return render_index(
            connection_result=connection_result,
            save_result={
                "success": True,
                "message": (
                    f"「{profile_label}」の音声設定を"
                    f"「{engine_label} / "
                    f"{speaker_name} / {style_name}」"
                    f"へ変更しました。"
                    f" 話速: {speed:.2f}、"
                    f"音高: {pitch:.2f}、"
                    f"音量: {volume:.2f}、"
                    f"有効: {'はい' if enabled else 'いいえ'}"
                ),
            },
        )

    except (
        FileNotFoundError,
        ValueError,
        OSError,
    ) as error:
        return render_index(
            save_result={
                "success": False,
                "message": (
                    f"設定を保存できませんでした。"
                    f" {error}"
                ),
            }
        )

@app.post("/save-engine-settings")
def save_engine_settings():
    """
    使用する音声エンジンと接続先を保存する。
    """
    backend = request.form.get(
        "backend",
        "",
    ).strip().lower()

    raw_host = request.form.get(
        "host",
        "",
    )

    raw_port = request.form.get(
        "port",
        "",
    )

    if backend not in TTS_BACKEND_NAMES:
        return render_index(
            save_result={
                "success": False,
                "message": (
                    "音声エンジンの種類が"
                    "正しくありません。"
                ),
            }
        )

    try:
        host = parse_engine_host(
            raw_host
        )

        port = parse_engine_port(
            raw_port
        )

    except ValueError as error:
        return render_index(
            save_result={
                "success": False,
                "message": str(error),
            }
        )

    try:
        config = load_config()

        update_engine_settings(
            config=config,
            backend=backend,
            host=host,
            port=port,
        )

        save_config(config)

        updated_engine = (
            get_engine_information(config)
        )

        connection_result = (
            check_engine_and_get_speakers(
                updated_engine
            )
        )

        engine_label = TTS_BACKEND_NAMES[
            backend
        ]

        if connection_result["success"]:
            message = (
                f"音声エンジンを"
                f"「{engine_label}」へ変更しました。"
                f" 接続先: http://{host}:{port}"
            )

        else:
            message = (
                f"音声エンジン設定を"
                f"「{engine_label}」として保存しました。"
                f" ただし、現在は接続できません。"
                f" 接続先: http://{host}:{port}"
            )

        return render_index(
            connection_result=connection_result,
            save_result={
                "success": True,
                "message": message,
            },
        )

    except (
        FileNotFoundError,
        ValueError,
        OSError,
    ) as error:
        return render_index(
            save_result={
                "success": False,
                "message": (
                    f"音声エンジン設定を"
                    f"保存できませんでした。 {error}"
                ),
            }
        )

@app.post("/save-speech-settings")
def save_speech_settings():
    """
    読み上げ基本設定を保存する。
    """
    raw_max_length = request.form.get(
        "max_length",
        "",
    ).strip()

    raw_cooldown = request.form.get(
        "cooldown",
        "",
    ).strip()

    skip_url_only = (
        request.form.get("skip_url_only") == "on"
    )

    skip_empty = (
        request.form.get("skip_empty") == "on"
    )

    try:
        max_length = parse_speech_max_length(
            raw_max_length
        )

        cooldown = parse_speech_cooldown(
            raw_cooldown
        )

    except ValueError as error:
        return render_index(
            save_result={
                "success": False,
                "message": str(error),
            }
        )

    try:
        config = load_config()

        update_speech_settings(
            config=config,
            max_length=max_length,
            cooldown=cooldown,
            skip_url_only=skip_url_only,
            skip_empty=skip_empty,
        )

        save_config(config)

        return render_index(
            save_result={
                "success": True,
                "message": (
                    "読み上げ基本設定を保存しました。"
                    f" 最大文字数: {max_length}、"
                    f"読み上げ間隔: {cooldown:.1f}秒、"
                    "URLのみを無視: "
                    f"{'はい' if skip_url_only else 'いいえ'}、"
                    "空コメントを無視: "
                    f"{'はい' if skip_empty else 'いいえ'}"
                ),
            }
        )

    except (
        FileNotFoundError,
        ValueError,
        OSError,
    ) as error:
        return render_index(
            save_result={
                "success": False,
                "message": (
                    "読み上げ基本設定を"
                    f"保存できませんでした。 {error}"
                ),
            }
        )

@app.post("/save-twitch-settings")
def save_twitch_settings():
    """
    TwitchチャンネルとRedirect URIを保存する。
    """
    raw_channel = request.form.get(
        "channel",
        "",
    )

    raw_redirect_uri = request.form.get(
        "redirect_uri",
        "",
    )

    try:
        channel = parse_twitch_channel(
            raw_channel
        )

        redirect_uri = parse_redirect_uri(
            raw_redirect_uri
        )

    except ValueError as error:
        return render_index(
            save_result={
                "success": False,
                "message": str(error),
            }
        )

    try:
        config = load_config()

        update_twitch_settings(
            config=config,
            channel=channel,
            redirect_uri=redirect_uri,
        )

        save_config(config)

        return render_index(
            save_result={
                "success": True,
                "message": (
                    "Twitch設定を保存しました。"
                    f" チャンネル: {channel}、"
                    f"Redirect URI: {redirect_uri}"
                ),
            }
        )

    except (
        FileNotFoundError,
        ValueError,
        OSError,
    ) as error:
        return render_index(
            save_result={
                "success": False,
                "message": (
                    "Twitch設定を保存できませんでした。"
                    f" {error}"
                ),
            }
        )

@app.get("/api/music/players")
def music_players():
    if not control_request_valid():
        return jsonify(message="操作画面を開き直してください。"), 403
    return jsonify(discover_players())


@app.get("/api/music/preview")
def music_preview():
    if not control_request_valid():
        return jsonify(message="操作画面を開き直してください。"), 403
    player = request.args.get("player", "")
    if not valid_player_name(player):
        return jsonify(message="プレイヤーを選択してください。"), 400
    music = get_music_metadata(player)
    if music is None:
        return jsonify(available=False, message="選択したプレイヤーの楽曲情報を取得できません。再生状態を確認してください。")
    # Never expose the MPRIS artwork URI in Web UI or OBS responses.
    visible = {k:music[k] for k in ("player","status","artist","title","album")}
    return jsonify(available=True, music=visible, preview=format_music_message(music),
                   artwork=artwork_kind(music.get("art_url", "")))


@app.post("/api/music/artwork-preview")
def music_artwork_preview():
    if not control_request_valid():
        return jsonify(message="Forbidden"), 403
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or not valid_player_name(body.get("player")):
        return "", 400
    music = get_music_metadata(body["player"])
    if music is None:
        return "", 404
    image = asyncio.run(load_artwork(music.get("art_url", ""), allow_online=body.get("online") is True))
    return Response(image.data, content_type=image.mime) if image is not None else ("", 404)


@app.post("/save-music-settings")
def save_music_settings():
    player = request.form.get("music_player", "")
    enabled = request.form.get("music_enabled") == "on"
    obs_enabled = request.form.get("music_obs_enabled") == "on"
    art_enabled = request.form.get("music_artwork_enabled") == "on"
    online_art = art_enabled and request.form.get("music_online_artwork") == "on"
    if (player and not valid_player_name(player)) or ((enabled or obs_enabled or art_enabled) and not player):
        return render_index(save_result={"success": False, "message": "プレイヤーの指定が正しくありません。"})
    try:
        config = load_config()
        music = config.get("music")
        if not isinstance(music, dict):
            music = {}
            config["music"] = music
        music["player"] = player
        music["enabled"] = enabled
        music["obs_enabled"] = obs_enabled
        music["artwork_enabled"] = art_enabled
        music["online_artwork"] = online_art
        save_config(config)
        return render_index(save_result={"success": True, "message": "楽曲設定を保存しました。読み上げ開始時に反映されます。"})
    except (FileNotFoundError, ValueError, OSError):
        return render_index(save_result={"success": False, "message": "楽曲設定を保存できませんでした。"})


def dictionary_apply_message(result):
    return {
        "live": "読み上げ中の辞書に反映しました。次に受信するコメントから有効です。",
        "next": "次回の読み上げ開始時に反映されます。",
        "restart": "現在の起動状態では即時反映できません。読み上げを開始し直してください。",
        "invalid": "辞書にエラーがあるため、読み上げ中の辞書は変更していません。",
    }[result]


@app.post("/save-dictionary-settings")
def save_dictionary_settings():
    try:
        with _dictionary_lock:
            game = parse_game_dictionary(request.form.get("game_dictionary"))
            config = load_config()
            update_dictionary_settings(config, game)
            snapshot = dictionary_snapshot(config)
            if snapshot.errors:
                raise DictionaryError("辞書に確認が必要な問題があるため、設定を変更していません。")
            save_config(config)
            applied = control.apply_dictionary(snapshot)
        message = "ゲーム辞書の設定を保存しました。 " + dictionary_apply_message(applied)
        return render_index(save_result={"success": True, "message": message})
    except DictionaryError as exc:
        return render_index(save_result={"success": False, "message": str(exc)})
    except (ValueError, OSError):
        return render_index(save_result={"success": False, "message": "辞書設定を保存できませんでした。辞書の状態を確認してください。"})


@app.post("/api/dictionary")
def manage_dictionary():
    # POST avoids private search terms and preview text appearing in access URLs.
    if not control_request_valid():
        return jsonify(message="操作画面を開き直してください。"), 403
    request.max_content_length = 32 * 1024
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify(message="リクエスト形式が正しくありません。"), 400
    try:
        with _dictionary_lock:
            config = load_config()
            store = dictionary_store()
            snapshot = dictionary_snapshot(config)
            action = body.get("action")
            if action == "list":
                group = body.get("group")
                query, page = body.get("query", ""), body.get("page", 1)
                if (not isinstance(group, str) or group not in snapshot.groups or
                        not isinstance(query, str) or len(query) > 256 or
                        type(page) is not int or not 1 <= page <= 100_000):
                    raise DictionaryError("検索条件が正しくありません。")
                result = snapshot.list_rows(group, query, page)
                result["groups"] = {name: {key: value for key, value in g.status().items()
                                            if key != "merged_entries"}
                                    for name, g in snapshot.groups.items()}
                return jsonify(result)
            if action == "shared-status":
                return jsonify(snapshot.catalog.status())
            if action == "shared-rows":
                return jsonify(snapshot.catalog.rows(snapshot, body))
            if action == "shared-export":
                snapshot.catalog.check(body)
                pack = snapshot.catalog.find(body.get("id"))
                return jsonify(id=pack["document"]["id"], json_text=encode_shared_dictionary(pack["document"]).decode("utf-8"))
            if action == "shared-edit":
                snapshot.catalog.mutate(store.root, body)
                applied = control.apply_dictionary(dictionary_snapshot(config))
                return jsonify(message="共有辞書を保存しました。 " + dictionary_apply_message(applied))
            if action == "preview":
                text = body.get("text")
                if not isinstance(text, str) or not text.strip() or len(text) > 200:
                    raise DictionaryError("プレビュー文章は1〜200文字で入力してください。")
                try:
                    text.encode("utf-8")
                except UnicodeError:
                    raise DictionaryError("不正なUnicode文字列があります。") from None
                active = control.preview_dictionary(text)
                if active is not None:
                    result, limited = active
                else:
                    manager = DictionaryManager(DICTIONARIES_ROOT)
                    manager.install(snapshot.entries)
                    result, limited = manager.process_result(text)
                profile = get_voice_settings(config, "default")
                return jsonify(text=result, limited=limited, active=active is not None,
                               errors=bool(snapshot.errors),
                               voice={key: profile[key] for key in ("backend", "speaker", "speed", "pitch", "volume")})
            if action == "edit":
                store.edit_personal(snapshot, body)
                snapshot = dictionary_snapshot(config)
                applied = control.apply_dictionary(snapshot)
                return jsonify(message="個人辞書を保存しました。 " + dictionary_apply_message(applied),
                               applied=applied)
            if action == "reload":
                if snapshot.errors:
                    raise DictionaryError("辞書にエラーがあるため、読み上げ中の辞書は変更していません。")
                applied = control.apply_dictionary(snapshot)
                return jsonify(message=dictionary_apply_message(applied), applied=applied)
            raise DictionaryError("操作が正しくありません。")
    except DictionaryError as exc:
        return jsonify(message=str(exc)), 400
    except (ValueError, OSError):
        return jsonify(message="辞書の操作を完了できませんでした。保存先と現在の辞書状態を確認してください。"), 400


@app.post("/api/dictionary/shared/import")
def import_shared_dictionary():
    if not control_request_valid():
        return jsonify(message="操作画面を開き直してください。"), 403
    request.max_content_length = SHARED_MAX_BYTES + 64 * 1024
    try:
        uploaded = request.files.get("file")
        if uploaded is None:
            raise DictionaryError("JSONファイルを選択してください。")
        meta = {key: request.form.get(key, "") for key in ("name", "version", "author", "license", "theme", "source")}
        doc = import_document(uploaded.read(SHARED_MAX_BYTES + 1), meta)
        with _dictionary_lock:
            config = load_config()
            store = dictionary_store()
            snapshot = dictionary_snapshot(config)
            if request.form.get("action") == "preview":
                return jsonify(snapshot.catalog.preview_import(snapshot, doc))
            if request.form.get("action") == "import":
                snapshot.catalog.import_pack(store.root, snapshot, doc, {
                    "confirm": request.form.get("confirm") == "true",
                    "update": request.form.get("update") == "true",
                    "token": request.form.get("token"),
                })
                applied = control.apply_dictionary(dictionary_snapshot(config))
                return jsonify(message="共有辞書を導入しました。 " + dictionary_apply_message(applied))
            raise DictionaryError("操作が正しくありません。")
    except DictionaryError as exc:
        return jsonify(message=str(exc)), 400
    except (ValueError, OSError):
        return jsonify(message="共有辞書の操作を完了できませんでした。"), 400


@app.post("/test-speech")
def test_speech():
    """
    選択されたスタイルでテスト音声を生成し、
    WAVデータをブラウザへ返す。
    """
    request_data = request.get_json(
        silent=True,
    )

    if not isinstance(request_data, dict):
        return jsonify({
            "success": False,
            "message": "リクエスト形式が正しくありません。",
        }), 400

    backend = str(
        request_data.get(
            "backend",
            "",
        )
    ).strip().lower()

    if backend not in TTS_BACKEND_NAMES:
        return jsonify({
            "success": False,
            "message": (
                "音声エンジンが正しくありません。"
            ),
        }), 400

    text = str(
        request_data.get("text", "")
    ).strip()

    raw_style_id = request_data.get(
        "style_id"
    )

    raw_speed = request_data.get(
        "speed",
        1.0,
    )

    raw_pitch = request_data.get(
        "pitch",
        0.0,
    )

    raw_volume = request_data.get(
        "volume",
        1.0,
    )

    try:
        speed = parse_float_setting(
            raw_speed,
            "話速",
            0.5,
            2.0,
        )

        pitch = parse_float_setting(
            raw_pitch,
            "音高",
            -0.15,
            0.15,
        )

        volume = parse_float_setting(
            raw_volume,
            "音量",
            0.0,
            2.0,
        )

    except ValueError as error:
        return jsonify({
            "success": False,
            "message": str(error),
        }), 400

    if not text:
        return jsonify({
            "success": False,
            "message": "テスト文章を入力してください。",
        }), 400

    if len(text) > 200:
        return jsonify({
            "success": False,
            "message": (
                "テスト文章は200文字以内にしてください。"
            ),
        }), 400

    if isinstance(raw_style_id, bool):
        return jsonify({
            "success": False,
            "message": "スタイルIDが正しくありません。",
        }), 400

    try:
        style_id = int(raw_style_id)

    except (TypeError, ValueError):
        return jsonify({
            "success": False,
            "message": "スタイルIDが正しくありません。",
        }), 400

    if style_id < 0:
        return jsonify({
            "success": False,
            "message": "スタイルIDが正しくありません。",
        }), 400

    try:
        config = load_config()
        engine = (
            get_engine_information_by_backend(
                config,
                backend,
            )
        )

        base_url = engine.get(
            "base_url",
            "",
        )

        if not base_url:
            return jsonify({
                "success": False,
                "message": (
                    "音声エンジンの接続先が"
                    "正しく設定されていません。"
                ),
            }), 400

        speakers_data = request_json(
            f"{base_url}/speakers",
            timeout=5,
        )

        speakers = normalize_speakers(
            speakers_data
        )

        selected_style = find_style(
            speakers,
            style_id,
        )

        if selected_style is None:
            return jsonify({
                "success": False,
                "message": (
                    "選択されたスタイルは、"
                    "現在の音声エンジンに存在しません。"
                ),
            }), 400

        audio_query_parameters = urlencode({
            "text": text,
            "speaker": style_id,
        })

        audio_query_url = (
            f"{base_url}/audio_query"
            f"?{audio_query_parameters}"
        )

        audio_query = post_json(
            audio_query_url,
            {},
            timeout=10,
        )

        if not isinstance(audio_query, dict):
            return jsonify({
                "success": False,
                "message": (
                    "音声クエリの応答形式が正しくありません。"
                ),
            }), 502

        audio_query["speedScale"] = speed
        audio_query["pitchScale"] = pitch
        audio_query["volumeScale"] = volume

        synthesis_parameters = urlencode({
            "speaker": style_id,
        })

        synthesis_url = (
            f"{base_url}/synthesis"
            f"?{synthesis_parameters}"
        )

        wav_data = post_for_binary(
            synthesis_url,
            audio_query,
            timeout=30,
        )

        if not wav_data:
            return jsonify({
                "success": False,
                "message": (
                    "音声エンジンから空の音声データが"
                    "返されました。"
                ),
            }), 502

        return Response(
            wav_data,
            status=200,
            mimetype="audio/wav",
            headers={
                "Content-Disposition": (
                    'inline; filename="test-speech.wav"'
                ),
                "Cache-Control": "no-store",
            },
        )

    except HTTPError as error:
        try:
            error_body = (
                error.read()
                .decode("utf-8")
                .strip()
            )
        except Exception:
            error_body = ""

        message = (
            "音声エンジンからHTTPエラーが返されました。"
            f" ステータスコード: {error.code}"
        )

        if error_body:
            message += f" 詳細: {error_body[:300]}"

        return jsonify({
            "success": False,
            "message": message,
        }), 502

    except URLError as error:
        reason = error.reason

        if isinstance(reason, ConnectionRefusedError):
            detail = "接続が拒否されました。"
        else:
            detail = str(reason)

        return jsonify({
            "success": False,
            "message": (
                f"{engine['engine_name']} に接続できませんでした。"
                f" {detail}"
            ),
        }), 502

    except (TimeoutError, socket.timeout):
        return jsonify({
            "success": False,
            "message": (
                "テスト音声の生成が"
                "タイムアウトしました。"
            ),
        }), 504

    except (
        FileNotFoundError,
        ValueError,
        UnicodeDecodeError,
    ) as error:
        return jsonify({
            "success": False,
            "message": str(error),
        }), 500

def main():
    """Start one local server and close all application resources on exit."""
    global _server
    print("AivisVoiceBridge Web UI", flush=True)
    try:
        lease = InstanceLease(WEB_LOCK, PROJECT_ROOT)
    except InstanceBusy:
        print("このインストールのWeb UIは既に起動中です。", flush=True)
        return 1

    def terminate(_signum, _frame):
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGTERM, terminate)
    try:
        with lease:
            try:
                server = make_server(HOST, PORT, app, threaded=True, request_handler=QuietPollingRequestHandler)
                _server = server
                print("ブラウザで " + URL + " を開いてください。", flush=True)
                server.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                server, _server = _server, None
                try:
                    if server is not None:
                        server.server_close()
                finally:
                    control.shutdown()
    finally:
        signal.signal(signal.SIGTERM, previous)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
