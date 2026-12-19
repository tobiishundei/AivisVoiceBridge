"""Local, ordered shared dictionary library and portable JSON packs."""
import hashlib
import json
import re
import uuid
from dataclasses import dataclass, field

from services.dictionary_store import (
    DictionaryError, Group, Source, MAX_FILE_BYTES, MAX_FILE_ENTRIES,
    MAX_TOTAL_ENTRIES, directory, _read_at, _atomic_at, _duplicate_free, _revision,
    decode_entries,
)

FORMAT = "avb-dictionary"
CATALOG = "library.json"
MAX_PACKS = 128
META = ("name", "version", "author", "license", "theme", "source")


def encode(value):
    try:
        data = (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    except (UnicodeError, ValueError, RecursionError):
        raise DictionaryError("不正なJSON文字列があります。") from None
    if len(data) > MAX_FILE_BYTES:
        raise DictionaryError("共有辞書の保存容量（16 MiB）を超えています。")
    return data


def parse(raw):
    if not isinstance(raw, bytes) or len(raw) > MAX_FILE_BYTES:
        raise DictionaryError("JSONファイルは16 MiB以下にしてください。")
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_duplicate_free)
    except (UnicodeError, json.JSONDecodeError, RecursionError, ValueError) as exc:
        if isinstance(exc, DictionaryError):
            raise
        raise DictionaryError("UTF-8のJSON形式を確認してください。") from None


def metadata(data):
    result = {}
    for key in META:
        value = data.get(key, "" if key in ("theme", "source") else None)
        if (not isinstance(value, str) or len(value) > 256 or
                (key in ("name", "version") and not value.strip()) or
                any(ord(c) < 32 or ord(c) == 127 for c in value)):
            raise DictionaryError("辞書名・版・作者・ライセンスの入力を確認してください（各256文字以内）。")
        try:
            value.encode("utf-8")
        except UnicodeError:
            raise DictionaryError("辞書情報に不正なUnicode文字列があります。") from None
        result[key] = value.strip()
    return result


def document(data):
    if (not isinstance(data, dict) or not {"format", "format_version", "id", "entries", "name", "version", "author", "license"} <= set(data) <= {"format", "format_version", "id", "entries", *META}
            or data["format"] != FORMAT or type(data["format_version"]) is not int
            or data["format_version"] != 1 or not isinstance(data["id"], str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", data["id"])):
        raise DictionaryError("共有辞書の形式・ID・形式バージョンを確認してください。")
    if not isinstance(data["entries"], dict) or len(data["entries"]) > MAX_FILE_ENTRIES:
        raise DictionaryError("共有辞書の形式または登録件数が正しくありません。")
    if any(not isinstance(v, str) for v in data["entries"].values()):
        raise DictionaryError("共有辞書の読み方は文字列にしてください。")
    entries = decode_entries(encode(data["entries"]))
    for key, reading in entries.items():
        if (not key.strip() or len(key) > 256 or len(reading) > 1024
                or any(ord(c) < 32 or ord(c) == 127 for c in key + reading)):
            raise DictionaryError("共有辞書の語句は1〜256文字、読み方は1024文字以内（制御文字不可）です。")
    return dict(format=FORMAT, format_version=1, id=data["id"], **metadata(data), entries=entries)


def make_document(meta, entries, pack_id):
    return document(dict(format=FORMAT, format_version=1, id=pack_id,
                         **metadata(meta), entries=entries))


def import_document(raw, meta):
    data = parse(raw)
    if isinstance(data, dict) and (isinstance(data.get("entries"), dict)
                                  or ("format_version" in data and data.get("format") == FORMAT)):
        return document(data)
    entries = decode_entries(raw)
    return make_document(meta, entries, "legacy-" + hashlib.sha256(raw).hexdigest()[:32])


def row_id(p):
    return p["document"]["id"]


def validate_packs(packs):
    if not isinstance(packs, list) or len(packs) > MAX_PACKS:
        raise DictionaryError("共有辞書は128件まで登録できます。")
    result = []
    ids = set()
    total = 0
    for p in packs:
        if (not isinstance(p, dict) or set(p) != {"enabled", "editable", "document"}
                or type(p["enabled"]) is not bool or type(p["editable"]) is not bool):
            raise DictionaryError("共有辞書の管理情報が正しくありません。")
        doc = document(p["document"])
        if doc["id"] in ids:
            raise DictionaryError("共有辞書に同じIDがあります。")
        ids.add(doc["id"])
        total += len(doc["entries"])
        if total > MAX_TOTAL_ENTRIES:
            raise DictionaryError("共有辞書の合計登録語数が上限を超えています。")
        result.append(dict(enabled=p["enabled"], editable=p["editable"], document=doc))
    return result


@dataclass
class SharedCatalog:
    raw: bytes | None = None
    packs: list = field(default_factory=list)
    error: str | None = None
    exists: bool = False

    @property
    def revision(self):
        return _revision(self.raw) if self.raw is not None else None

    @classmethod
    def load(cls, root):
        result = cls()
        try:
            with directory(root, ("shared",), owned=True) as fd:
                result.exists = True
                result.raw = _read_at(fd, CATALOG, owned=True)
            value = parse(result.raw)
            if (not isinstance(value, dict) or set(value) != {"version", "packs"}
                    or type(value["version"]) is not int or value["version"] != 1):
                raise DictionaryError("共有辞書の管理ファイル形式が正しくありません。")
            result.packs = validate_packs(value["packs"])
        except FileNotFoundError:
            pass
        except (DictionaryError, OSError) as exc:
            result.error = str(exc) if isinstance(exc, DictionaryError) else "共有辞書を安全に読み取れません。"
        return result

    def group(self, root):
        group = Group(str(root / "shared"), exists=self.exists)
        if self.error:
            group.errors.append(self.error)
        for p in self.packs:
            if p["enabled"]:
                doc = p["document"]
                group.sources.append(Source("shared/" + doc["id"], doc["entries"], self.revision))
                group.merged.update(doc["entries"])
        return group

    def check(self, body):
        if self.error:
            raise DictionaryError("共有辞書のエラーを解消してください。")
        if "revision" not in body or body["revision"] != self.revision:
            raise DictionaryError("共有辞書が変更されました。一覧を再読み込みしてください。")

    def find(self, pack_id):
        for p in self.packs:
            if row_id(p) == pack_id:
                return p
        raise DictionaryError("対象の共有辞書が見つかりません。")

    def status(self):
        return dict(revision=self.revision, error=self.error,
                    packs=[dict(id=row_id(p), **{k: p["document"][k] for k in META},
                                enabled=p["enabled"], editable=p["editable"],
                                count=len(p["document"]["entries"])) for p in self.packs])

    def rows(self, snapshot, body):
        pack = self.find(body.get("id"))
        query, page = body.get("query", ""), body.get("page", 1)
        if not isinstance(query, str) or len(query) > 256 or type(page) is not int or not 1 <= page <= 100000:
            raise DictionaryError("検索条件が正しくありません。")
        query = query.casefold()
        entries = pack["document"]["entries"]
        source = "shared/" + row_id(pack)
        keys = sorted((k for k, v in entries.items() if query in k.casefold() or query in v.casefold()),
                      key=lambda k: (k.casefold(), k))
        return dict(rows=[dict(key=k, reading=entries[k], effective=snapshot.origins.get(k) == source,
                               effective_source=snapshot.origins.get(k)) for k in keys[(page-1)*50:page*50]],
                    count=len(keys), page=page, **self.status())

    def save(self, root):
        packs = validate_packs(self.packs)
        data = encode(dict(version=1, packs=packs))
        with directory(root, ("shared",), create=True, owned=True) as fd:
            try:
                current = _read_at(fd, CATALOG, owned=True)
            except FileNotFoundError:
                current = None
            if current != self.raw:
                raise DictionaryError("共有辞書が変更されました。一覧を再読み込みしてください。")
            if current is not None:
                _atomic_at(fd, "." + CATALOG + ".avb-backup", current, backup=True)
            _atomic_at(fd, CATALOG, data, expected=current)

    def mutate(self, root, body):
        self.check(body)
        operation = body.get("operation")
        if operation == "create":
            doc = make_document(body, {}, uuid.uuid4().hex)
            self.packs.append(dict(document=doc, enabled=False, editable=True))
        else:
            pack = self.find(body.get("id"))
            doc = pack["document"]
            if operation == "enable":
                if type(body.get("enabled")) is not bool:
                    raise DictionaryError("有効状態が正しくありません。")
                pack["enabled"] = body["enabled"]
            elif operation == "move":
                direction = body.get("direction")
                if direction not in ("up", "down"):
                    raise DictionaryError("移動方向が正しくありません。")
                index = self.packs.index(pack)
                target = index + (-1 if direction == "up" else 1)
                if 0 <= target < len(self.packs):
                    self.packs[index], self.packs[target] = self.packs[target], self.packs[index]
            elif operation == "delete_pack":
                if body.get("confirm") is not True:
                    raise DictionaryError("削除の確認が必要です。")
                self.packs.remove(pack)
            elif operation == "copy":
                copy_doc = make_document(body, dict(doc["entries"]), uuid.uuid4().hex)
                self.packs.append(dict(document=copy_doc, enabled=False, editable=True))
            elif operation == "metadata":
                if not pack["editable"]:
                    raise DictionaryError("導入した辞書は複製して編集してください。")
                doc.update(metadata(body))
            elif operation in ("add", "edit", "delete"):
                if not pack["editable"]:
                    raise DictionaryError("導入した辞書は複製して編集してください。")
                entries = doc["entries"]
                before = body.get("before")
                if operation != "add" and (not isinstance(before, str) or before not in entries):
                    raise DictionaryError("対象語句が見つかりません。")
                if operation == "delete":
                    if body.get("confirm") is not True:
                        raise DictionaryError("削除の確認が必要です。")
                    del entries[before]
                else:
                    key, reading = body.get("key"), body.get("reading")
                    if (not isinstance(key, str) or not key.strip() or len(key) > 256
                            or not isinstance(reading, str) or len(reading) > 1024
                            or any(ord(c) < 32 or ord(c) == 127 for c in key + reading)):
                        raise DictionaryError("変換前は1〜256文字、読み方は1024文字以内にしてください。")
                    if (operation == "add" or key != before) and key in entries:
                        raise DictionaryError("同じ語句が登録されています。")
                    if operation == "edit" and before != key:
                        doc["entries"] = {key if k == before else k: reading if k == before else v
                                          for k, v in entries.items()}
                    else:
                        entries[key] = reading
            else:
                raise DictionaryError("共有辞書の操作が正しくありません。")
        self.save(root)

    def preview_import(self, snapshot, doc):
        if self.error:
            raise DictionaryError("共有辞書のエラーを解消してください。")
        existing = next((p for p in self.packs if row_id(p) == doc["id"]), None)
        # Compare against the effective dictionary before import, including personal words.
        counts = dict(new=0, same=0, conflict=0)
        conflicts = []
        for key, reading in doc["entries"].items():
            if key not in snapshot.entries:
                counts["new"] += 1
            elif snapshot.entries[key] == reading:
                counts["same"] += 1
            else:
                counts["conflict"] += 1
                if len(conflicts) < 20:
                    conflicts.append(dict(key=key, current=snapshot.entries[key], incoming=reading,
                                          source=snapshot.origins[key]))
        # Hash incrementally; the merged dictionary can exceed the single-file size limit.
        digest = hashlib.sha256()
        for value in (self.revision, doc, snapshot.selected_game, snapshot.entries, snapshot.origins):
            digest.update(json.dumps(value, ensure_ascii=True, separators=(",", ":")).encode("ascii"))
            digest.update(b"\n")
        removed = len(existing["document"]["entries"].keys() - doc["entries"].keys()) if existing else 0
        return dict(token=digest.hexdigest(), id=doc["id"], **{k: doc[k] for k in META},
                    count=len(doc["entries"]), counts=counts, conflicts=conflicts,
                    update=existing is not None, removed=removed,
                    existing_version=existing["document"]["version"] if existing else None,
                    existing_editable=existing["editable"] if existing else False)

    def import_pack(self, root, snapshot, doc, body):
        preview = self.preview_import(snapshot, doc)
        if body.get("confirm") is not True or body.get("token") != preview["token"]:
            raise DictionaryError("導入内容が変更されました。再度プレビューしてください。")
        if preview["update"]:
            if body.get("update") is not True:
                raise DictionaryError("既存辞書の更新確認が必要です。")
            pack = self.find(doc["id"])
            pack.update(document=doc, editable=False)
        else:
            self.packs.append(dict(document=doc, enabled=False, editable=False))
        self.save(root)
