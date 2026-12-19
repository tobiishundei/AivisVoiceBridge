"""Dictionary normalization and replacement, shared by runtime and preview."""
import logging
import re
import threading
import unicodedata
from pathlib import Path

from services.dictionary_store import DictionaryStore

DICTIONARIES_ROOT = Path("dictionaries")
MAX_OUTPUT_CHARS = 8192


class DictionaryManager:
    def __init__(self, root=DICTIONARIES_ROOT):
        self.store = DictionaryStore(root)
        self.dictionary = {}
        self._lock = threading.Lock()

    def load(self, game_dictionary: str):
        snapshot = self.store.snapshot(game_dictionary)
        # Startup uses all valid files and reports the issue without exposing words.
        self.install(snapshot.entries)
        if snapshot.errors:
            logging.getLogger(__name__).warning("辞書ファイルに確認が必要な問題があります。Web UIの辞書画面を確認してください。")
        return snapshot

    def install(self, entries):
        # Replace the whole mapping; the next message reads the new snapshot.
        with self._lock:
            self.dictionary = dict(entries)

    def process(self, text: str) -> str:
        return self.process_result(text)[0]

    def process_result(self, text):
        normalized = self.normalize(text)
        with self._lock:
            entries = self.dictionary
        return self._replace_bounded(normalized, entries)

    def normalize(self, text: str) -> str:
        text = unicodedata.normalize("NFKC", text)
        text = re.sub(r"w{3,}", "www", text, flags=re.IGNORECASE)
        return re.sub(r"8{3,}", "888", text)

    def replace(self, text: str) -> str:
        with self._lock:
            entries = self.dictionary
        return self._replace_bounded(text, entries)[0]

    @staticmethod
    def _replace_bounded(text, entries):
        original = text
        for before, after in entries.items():
            if len(after) > len(before) and len(text) + text.count(before) * (len(after) - len(before)) > MAX_OUTPUT_CHARS:
                # Preserve the unconverted, normalized text rather than allocating
                # an enormous replacement or silently truncating the message.
                return original, True
            text = text.replace(before, after)
        return text, False
