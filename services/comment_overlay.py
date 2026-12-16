"""Thread-safe, bounded, in-memory OBS comment view. No credentials or disk log."""
from collections import deque
from dataclasses import asdict, dataclass
import re
import threading
import time
import uuid

from music.artwork import Artwork

MAX_COMMENTS = 6
LIFETIME = 120
HISTORY_LIMIT = 12
RANGES = {"max_comments": (1, HISTORY_LIMIT), "duration": (0, 600),
          "font_size": (16, 40), "opacity": (0, 100),
          "normal_width": (150, 1200), "expanded_width": (150, 1200),
          "transition_ms": (0, 1000), "music_emphasis_seconds": (1, 15),
          "alert_emphasis_seconds": (1, 30)}
CHOICES = {"theme": ("dark", "light"), "highlight": ("teal", "blue", "amber", "pink"),
           "width_mode": ("full", "expand"), "alignment": ("left", "right")}
ALERT_TYPES = {
    "follow": ("フォロー", "フォローありがとうございます！"),
    "subscription": ("サブスク", "サブスクありがとうございます！"),
    "gift": ("ギフトサブスク", "ギフトサブスクありがとうございます！"),
    "raid": ("レイド", "レイドありがとうございます！"),
    "bits": ("Bits", "応援ありがとうございます！"),
}


@dataclass(frozen=True, slots=True)
class OverlaySettings:
    max_comments: int = MAX_COMMENTS
    duration: int = LIFETIME
    font_size: int = 21
    opacity: int = 90
    theme: str = "dark"
    highlight: str = "teal"
    width_mode: str = "full"  # Keep all existing OBS layouts unchanged by default.
    normal_width: int = 300
    expanded_width: int = 350
    alignment: str = "left"
    transition_ms: int = 250
    music_emphasis_seconds: int = 4
    alert_emphasis_seconds: int = 6

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_mapping(cls, source, *, strict=False):
        if not isinstance(source, dict):
            if strict:
                raise ValueError("OBS設定が不正です。")
            return cls()
        values = cls().to_dict()
        for name, (lo, hi) in RANGES.items():
            value = source.get(name)
            if type(value) is int and lo <= value <= hi:
                values[name] = value
            elif strict:
                raise ValueError("OBS設定の範囲を確認してください。")
        for name, allowed in CHOICES.items():
            value = source.get(name)
            if isinstance(value, str) and value in allowed:
                values[name] = value
            elif strict:
                raise ValueError("OBS設定の選択肢を確認してください。")
        if values["expanded_width"] < values["normal_width"]:
            if strict:
                raise ValueError("強調時の幅は通常時以上にしてください。")
            values["expanded_width"] = values["normal_width"]
        return cls(**values)


def load_overlay_settings(config):
    return OverlaySettings.from_mapping(config.get("obs_overlay", {}))


class CommentOverlay:
    def __init__(self):
        self._lock = threading.Lock()
        self._recent = deque(maxlen=HISTORY_LIMIT)
        self._active = None
        self._running = False
        self._sync = False
        self._epoch = uuid.uuid4().hex
        self._settings = OverlaySettings()
        self._alert_history = deque(maxlen=30)

    def _clear_locked(self):
        self._recent.clear()
        self._active = None
        # Pending speech from before Clear must not resurrect hidden comments.
        self._epoch = uuid.uuid4().hex

    def configure(self, settings):
        if not isinstance(settings, OverlaySettings):
            raise TypeError("OverlaySettings required")
        settings = OverlaySettings.from_mapping(settings.to_dict(), strict=True)
        with self._lock:
            self._settings = settings

    def clear(self):
        with self._lock:
            self._clear_locked()

    def begin(self, synchronized):
        with self._lock:
            self._clear_locked()
            self._alert_history.clear()
            self._running = True
            self._sync = bool(synchronized)

    def end(self):
        with self._lock:
            self._running = self._sync = False
            self._clear_locked()

    @staticmethod
    def _record(message):
        color = message.color
        return dict(id=message.display_id, name=message.user_name[:80],
                    text=message.display_text[:500],
                    color=color if isinstance(color, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", color) else "#a5b4fc")

    def observe(self, message):
        # Copy the original before dictionary/normalizer mutates message.text.
        with self._lock:
            if not self._running:
                return
            message.display_id = self._epoch + "-" + uuid.uuid4().hex
            message.display_text = message.text
            self._recent.append((time.monotonic(), self._record(message)))

    def observe_music(self, music):
        # Only display fields; never store player names, media paths or URLs.
        with self._lock:
            if not self._running:
                return
            title = music.get("title", "")
            if not isinstance(title, str) or not title:
                return
            fields = {name: (music[name][:500] if isinstance(music.get(name), str) else "")
                      for name in ("title", "artist", "album")}
            row_id = self._epoch + "-" + uuid.uuid4().hex
            self._recent.append((time.monotonic(), dict(
                id=row_id, kind="music", **fields)))
            return row_id

    def alert_history(self):
        with self._lock:
            return [row.copy() for row in self._alert_history]

    def observe_alert(self, event, label, name, text, *, test=False, display=True):
        if event not in ALERT_TYPES:
            return None
        with self._lock:
            if not self._running:
                return None
            row_id = self._epoch + "-" + uuid.uuid4().hex
            row = dict(id=row_id, kind="alert", event=event, label=label,
                       name=name, text=text, test=bool(test))
            self._alert_history.append(row.copy())
            if display:
                self._recent.append((time.monotonic(), row))
            return row_id

    def test_alert(self, event):
        # Synthetic, local only. No Twitch post or speech queue action.
        if not isinstance(event, str) or event not in ALERT_TYPES:
            raise ValueError("通知の種類が不正です。")
        with self._lock:
            if not self._running:
                return None
            row_id = self._epoch + "-" + uuid.uuid4().hex
            label, message = ALERT_TYPES[event]
            self._recent.append((time.monotonic(), dict(
                id=row_id, kind="alert", event=event, label=label,
                name="テスト視聴者", text=message, test=True)))
            return row_id

    def _expire_locked(self, now):
        if self._settings.duration:
            while self._recent and now - self._recent[0][0] >= self._settings.duration:
                self._recent.popleft()

    def attach_artwork(self, row_id, image):
        if not isinstance(image, Artwork):
            return
        with self._lock:
            self._expire_locked(time.monotonic())
            for _, row in self._recent:
                if row["id"] == row_id and row.get("kind") == "music":
                    row["_artwork"] = image
                    row["art_id"] = uuid.uuid4().hex
                    return

    def artwork(self, art_id):
        with self._lock:
            self._expire_locked(time.monotonic())
            if self._running:
                for _, row in self._recent:
                    if row.get("art_id") == art_id:
                        return row.get("_artwork")
            return None

    def playing(self, message):
        with self._lock:
            if (self._running and self._sync and message.display_id
                    and message.display_id.startswith(self._epoch + "-")):
                self._active = self._record(message)

    def finished(self, message):
        with self._lock:
            if self._active is not None and self._active["id"] == message.display_id:
                self._active = None

    def snapshot(self):
        with self._lock:
            settings = self._settings
            now = time.monotonic()
            self._expire_locked(now)
            rows = [{k:v for k,v in row.items() if k != "_artwork"}
                    for _,row in list(self._recent)[-settings.max_comments:]]
            active = self._active
            if active is not None and not any(row["id"] == active["id"] for row in rows):
                keep = settings.max_comments - 1
                rows = [active.copy()] + (rows[-keep:] if keep else [])
            visible_ids = {row["id"] for row in rows}
            emphasis = [row["id"] for timestamp, row in self._recent
                        if row["id"] in visible_ids and (
                            (row.get("kind") == "music" and now - timestamp < settings.music_emphasis_seconds)
                            or (row.get("kind") == "alert" and now - timestamp < settings.alert_emphasis_seconds))]
            return dict(running=self._running, synchronized=self._sync, emphasis_ids=emphasis,
                        active_id=active["id"] if active is not None else None,
                        comments=rows, settings=settings.to_dict())
