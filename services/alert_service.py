"""Local, bounded Twitch event notifications; no chat posts or user message text."""
from collections import OrderedDict
from dataclasses import asdict, dataclass
from functools import lru_cache
import io
import math
import struct
import unicodedata
import wave

from models.chat_message import ChatMessage
from services.comment_overlay import ALERT_TYPES

# Subscription variants map to the five user-visible types.
EVENT_SCOPES = {
    "follow": "moderator:read:followers",
    "subscription": "channel:read:subscriptions",
    "resubscription": "channel:read:subscriptions",
    "gift": "channel:read:subscriptions",
    "raid": None,
    "bits": "bits:read",
}
ALERT_SCOPES = tuple(dict.fromkeys(s for s in EVENT_SCOPES.values() if s))


@dataclass(frozen=True, slots=True)
class AlertSettings:
    enabled: bool = False
    display: bool = True
    chime: bool = True
    speech: bool = True

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_mapping(cls, value):
        values = cls().to_dict()
        if isinstance(value, dict):
            for key in values:
                if type(value.get(key)) is bool:
                    values[key] = value[key]
        return cls(**values)


def load_alert_settings(config):
    return AlertSettings.from_mapping(config.get("alerts"))


def _name(value):
    if not isinstance(value, str):
        return "視聴者"
    # Do not expose control characters, bidi overrides or excessively long names.
    return "".join(c for c in value[:80] if not unicodedata.category(c).startswith("C")).strip() or "視聴者"


def _details(kind, name, count=None):
    label, thanks = ALERT_TYPES[kind]
    if count is not None:
        unit = {"gift": "件", "raid": "人", "bits": "Bits", "subscription": "か月"}[kind]
        thanks = f"{count} {unit} · {thanks}"
    return label, thanks


@lru_cache(maxsize=1)
def notification_chime():
    """Original gentle two-tone PCM WAV, played by the existing audio worker."""
    rate = 24000
    result = io.BytesIO()
    with wave.open(result, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        frames = bytearray()
        for frequency, length in ((660, .13), (880, .20)):
            n = int(rate * length)
            for i in range(n):
                envelope = min(1, i / 240, (n - i - 1) / 480)
                frames.extend(struct.pack("<h", int(3500 * envelope * math.sin(2 * math.pi * frequency * i / rate))))
        out.writeframes(frames)
    return result.getvalue()


class AlertService:
    def __init__(self, settings, queue, overlay, logger):
        self.settings = settings
        self.queue = queue
        self.overlay = overlay
        self.logger = logger
        self._seen = OrderedDict()

    async def _notify(self, kind, name, count=None, *, test=False):
        label, text = _details(kind, name, count)
        if self.overlay is not None:
            if not self.overlay.observe_alert(kind, label, name, text, test=test, display=self.settings.display):
                return False
        if self.settings.chime or self.settings.speech:
            # Do not interrupt an in-flight utterance. Prioritize the next slot.
            if self.queue.size() < 512:
                spoken = ("テスト通知。 " if test else "") + f"{name}さん、{text.replace(' · ', '、')}"
                await self.queue.put(ChatMessage("", name, spoken, notification=True,
                                notification_chime=self.settings.chime, notification_speech=self.settings.speech))
            else:
                self.logger.warning("読み上げ待ちが多いため通知音声を省略しました。")
        return True

    async def test(self, kind):
        if kind not in ALERT_TYPES:
            return False
        return await self._notify(kind, "テスト視聴者", {"gift": 5, "raid": 12, "bits": 100}.get(kind), test=True)

    async def receive(self, kind, data, user_id):
        if not self.settings.enabled or kind not in EVENT_SCOPES:
            return False
        metadata = getattr(data, "metadata", None)
        key = getattr(metadata, "message_id", None)
        payload = getattr(data, "event", None)
        if not isinstance(key, str) or not key or len(key) > 128 or key in self._seen or payload is None:
            return False
        channel = getattr(payload, "to_broadcaster_user_id" if kind == "raid" else "broadcaster_user_id", None)
        if channel != user_id:
            return False
        # Gift recipients would otherwise duplicate the gift notification.
        if kind == "subscription" and getattr(payload, "is_gift", False) is True:
            return False
        name = "匿名の視聴者" if getattr(payload, "is_anonymous", False) is True else _name(
            getattr(payload, "from_broadcaster_user_name" if kind == "raid" else "user_name", None))
        count_field = {"gift": "total", "raid": "viewers", "bits": "bits", "resubscription": "cumulative_months"}.get(kind)
        count = getattr(payload, count_field, None) if count_field else None
        if type(count) is not int or not 1 <= count <= 100_000_000:
            count = None
        self._seen[key] = None
        if len(self._seen) > 1024:
            self._seen.popitem(last=False)
        return await self._notify("subscription" if kind == "resubscription" else kind, name, count)
