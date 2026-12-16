"""
AivisVoiceBridge の設定読み込みを行う。

settings/config.json を読み込み、アプリ全体で使う Config オブジェクトへ変換する。
秘密情報を含む config.json は Git 管理しない。
"""

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from twitchAPI.type import AuthScope

from models.voice_profile import VoiceProfile
from music.music_monitor import selected_music_player, music_posting_enabled, music_overlay_enabled, music_artwork_enabled, music_online_artwork_enabled
from services.comment_overlay import OverlaySettings, load_overlay_settings
from services.alert_service import AlertSettings, load_alert_settings
from core.secure_storage import (
    _validate_private_file_fd,
    _validate_storage_parent_fd,
    protect_private_file,
)


# Release builds will set the shared Public application ID here.
PUBLIC_CLIENT_ID = "jtav7daaeyw5d0a5ms4mcten5sv00d"


def public_client_id():
    """The environment override is for development; the shared ID is public."""
    client_id = os.environ.get("AVB_TWITCH_PUBLIC_CLIENT_ID", PUBLIC_CLIENT_ID)
    if not re.fullmatch(r"[a-zA-Z0-9]{10,128}", client_id):
        raise TwitchConfigurationError("PublicアプリのClient IDが設定されていません。")
    return client_id


CONFIG_PATH = Path("settings") / "config.json"


@dataclass
class AivisConfig:
    """
    AivisSpeech Engine への接続設定。
    """

    host: str
    port: int

@dataclass
class VoicevoxConfig:
    """
    VOICEVOX Engine への接続設定。
    """

    host: str
    port: int

@dataclass
class SpeechConfig:
    """
    読み上げ可否を判定するための設定。
    """

    max_length: int
    cooldown: float
    skip_url_only: bool
    skip_empty: bool


@dataclass
class AudioConfig:
    """
    音声出力バックエンドの設定。
    """

    backend: str
    app_name: str
    media_role: str

@dataclass
class TtsConfig:
    """
    使用する TTS エンジンの設定。
    """

    backend: str

@dataclass
class Config:
    """
    アプリケーション全体の設定。
    """

    client_id: str
    client_secret: str = field(repr=False)
    channel: str
    redirect_uri: str
    token_file: str
    scopes: list[AuthScope]

    game_dictionary: str

    tts: TtsConfig
    aivis: AivisConfig
    voicevox: VoicevoxConfig
    speech: SpeechConfig
    audio: AudioConfig
    voice_profiles: dict[str, VoiceProfile]
    public_client_id: str | None = field(default=None, repr=False)
    music_player: str = ""
    music_enabled: bool = False
    music_obs_enabled: bool = False
    music_artwork_enabled: bool = False
    music_online_artwork: bool = False
    obs_overlay: OverlaySettings = field(default_factory=OverlaySettings)
    alerts: AlertSettings = field(default_factory=AlertSettings)


_SCOPE_MAP = {
    "CHAT_READ": AuthScope.CHAT_READ,
    "CHAT_EDIT": AuthScope.CHAT_EDIT,
    "USER_READ_CHAT": AuthScope.USER_READ_CHAT,
    "USER_WRITE_CHAT": AuthScope.USER_WRITE_CHAT,
    "USER_BOT": AuthScope.USER_BOT,
    "CHANNEL_BOT": AuthScope.CHANNEL_BOT,
}


def load_config() -> Config:
    """
    既存の機密ファイルを保護し、
    config.json から Config オブジェクトを生成する。
    """

    protect_private_file(CONFIG_PATH)

    protect_private_file(
        CONFIG_PATH.with_name(
            f"{CONFIG_PATH.name}.backup"
        )
    )

    data = _load_json(CONFIG_PATH)

    if any(key not in data for key in ("client_id", "client_secret", "channel", "redirect_uri", "token_file", "scopes")):
        raise TwitchConfigurationError("旧認証方式の設定がありません。通常の新認証方式をご利用ください。")
    token_path = Path(data["token_file"])

    protect_private_file(token_path)

    protect_private_file(
        token_path.with_name(
            f"{token_path.name}.reauth-backup"
        )
    )

    return _make_config(data)


def load_public_config() -> Config:
    """旧認証の設定、トークン、バックアップには書き込まない。"""
    return _load_local_config(public_client_id=public_client_id())


def load_audio_config() -> Config:
    """音声テストにはTwitch設定も認証情報も必要としない。"""
    return _load_local_config(public_client_id=None)


def _load_local_config(*, public_client_id: str | None) -> Config:
    # Keep dictionary, log, configuration and credential roots consistent.
    if Path.cwd() != Path(__file__).resolve().parents[1]:
        raise TwitchConfigurationError("プロジェクトのルートから起動してください。")
    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW
    try:
        directory = os.open(CONFIG_PATH.parent, flags | os.O_DIRECTORY)
        try:
            _validate_storage_parent_fd(directory)
            fd = os.open(CONFIG_PATH.name, flags | os.O_NONBLOCK, dir_fd=directory)
            with os.fdopen(fd, "rb") as f:
                _validate_private_file_fd(fd)
                data = json.loads(f.read().decode("utf-8"))
        finally:
            os.close(directory)
        return _make_config(data, public_client_id=public_client_id, include_legacy=False)
    except Exception:
        raise TwitchConfigurationError(
            "settings/config.json の内容・所有者・権限（0600）を確認してください。"
        ) from None


def _make_config(data: dict, *, public_client_id: str | None = None,
                 include_legacy: bool | None = None) -> Config:
    if include_legacy is None:
        include_legacy = public_client_id is None
    return Config(
        public_client_id=public_client_id,
        music_player=selected_music_player(data),
        music_enabled=music_posting_enabled(data),
        music_obs_enabled=music_overlay_enabled(data),
        music_artwork_enabled=music_artwork_enabled(data),
        music_online_artwork=music_online_artwork_enabled(data),
        obs_overlay=load_overlay_settings(data),
        alerts=load_alert_settings(data),
        client_id="" if not include_legacy else data.get("client_id", ""),
        client_secret="" if not include_legacy else data.get("client_secret", ""),
        channel="" if not include_legacy else data["channel"],
        redirect_uri="" if not include_legacy else data["redirect_uri"],
        token_file="" if not include_legacy else data["token_file"],
        scopes=[] if not include_legacy else _load_scopes(data),
        game_dictionary=data["game_dictionary"],
        tts=_load_tts_config(data),
        aivis=_load_aivis_config(data),
        voicevox=_load_voicevox_config(data),
        speech=_load_speech_config(data),
        audio=_load_audio_config(data),
        voice_profiles=_load_voice_profiles(data),
    )

class TwitchConfigurationError(ValueError):
    """
    Twitch認証設定が正しくない場合の例外。
    """
    pass


def validate_twitch_credentials(config: Config) -> None:
    """
    Twitch認証に必要な設定を事前検証する。

    認証情報そのものはエラーメッセージに含めない。
    """

    invalid_fields = []

    credentials = (
        (
            "client_id",
            config.client_id,
            "YOUR_TWITCH_CLIENT_ID",
        ),
        (
            "client_secret",
            config.client_secret,
            "YOUR_TWITCH_CLIENT_SECRET",
        ),
    )

    for name, value, placeholder in credentials:
        if (
            not isinstance(value, str)
            or not value.strip()
            or value.strip() == placeholder
            or value != value.strip()
        ):
            invalid_fields.append(name)

    if invalid_fields:
        fields = ", ".join(invalid_fields)

        raise TwitchConfigurationError(
            f"Twitch認証情報が未設定、または不正です: {fields}。"
            " settings/config.json に正しい値を設定してください。"
        )

def _load_json(path: Path) -> dict:
    """
    JSONファイルを読み込む。
    """

    try:
        with open(
            path,
            "r",
            encoding="utf-8",
        ) as f:
            return json.load(f)

    except (
        json.JSONDecodeError,
        UnicodeDecodeError,
    ):
        raise ValueError(
            "設定ファイルのJSON形式、"
            "または文字コードが正しくありません。"
        ) from None


def _load_scopes(data: dict) -> list[AuthScope]:
    """
    config.json の文字列スコープを AuthScope に変換する。
    """

    scopes = []

    for scope_name in data["scopes"]:
        if scope_name not in _SCOPE_MAP:
            raise ValueError(
                f"Unknown Twitch scope: {scope_name}"
            )

        scopes.append(
            _SCOPE_MAP[scope_name]
        )

    return scopes

def _load_tts_config(data: dict) -> TtsConfig:
    """
    TTSエンジン設定を読み込む。
    """

    tts = data.get(
        "tts",
        {}
    )

    return TtsConfig(
        backend=tts.get(
            "backend",
            "aivis",
        ),
    )

def _load_aivis_config(data: dict) -> AivisConfig:
    """
    AivisSpeech Engine の接続設定を読み込む。
    """

    aivis = data["aivis"]

    return AivisConfig(
        host=aivis["host"],
        port=aivis["port"],
    )

def _load_voicevox_config(data: dict) -> VoicevoxConfig:
    """
    VOICEVOX Engine の接続設定を読み込む。
    """

    voicevox = data.get(
        "voicevox",
        {},
    )

    return VoicevoxConfig(
        host=voicevox.get(
            "host",
            "127.0.0.1",
        ),
        port=voicevox.get(
            "port",
            50021,
        ),
    )

def _load_speech_config(data: dict) -> SpeechConfig:
    """
    読み上げポリシー設定を読み込む。
    """

    speech = data["speech"]

    return SpeechConfig(
        max_length=speech["max_length"],
        cooldown=speech["cooldown"],
        skip_url_only=speech["skip_url_only"],
        skip_empty=speech["skip_empty"],
    )


def _load_audio_config(data: dict) -> AudioConfig:
    """
    音声出力設定を読み込む。
    """

    audio = data["audio"]

    return AudioConfig(
        backend=audio.get(
            "backend",
            "pipewire",
        ),
        app_name=audio.get(
            "app_name",
            "AivisVoiceBridge",
        ),
        media_role=audio.get(
            "media_role",
            "Communication",
        ),
    )


def _load_voice_profiles(
    data: dict,
) -> dict[str, VoiceProfile]:
    """
    読み上げ用の音声プロファイルを読み込む。

    profileごとにbackendが指定されていない場合は、
    従来のtts.backendを引き継ぐ。
    """
    profiles = {}

    default_backend = (
        data.get(
            "tts",
            {},
        ).get(
            "backend",
            "aivis",
        )
    )

    for name, profile in data["voices"].items():
        backend = profile.get(
            "backend",
            default_backend,
        )

        if backend not in {
            "aivis",
            "voicevox",
        }:
            raise ValueError(
                "Unknown TTS backend in "
                f"voice profile '{name}': "
                f"{backend}"
            )

        profiles[name] = VoiceProfile(
            name=name,
            backend=backend,
            speaker=profile["speaker"],
            speed=profile.get(
                "speed",
                1.0,
            ),
            pitch=profile.get(
                "pitch",
                0.0,
            ),
            volume=profile.get(
                "volume",
                1.0,
            ),
            enabled=profile.get(
                "enabled",
                True,
            ),
        )

    return profiles
