"""Validated, shared dictionary reader and personal-dictionary storage (Linux)."""
import hashlib
import grp
import pwd
import json
import os
import secrets
import stat
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

MAX_FILE_BYTES = 16 * 1024 * 1024
MAX_FILE_ENTRIES = 100_000
MAX_FILES = 256
MAX_TOTAL_ENTRIES = 200_000
MAX_DEPTH = 16
DEFAULT_PERSONAL = "personal/personal.json"
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC


class DictionaryError(ValueError):
    """Text safe for the local UI; never contains individual dictionary words."""


def _duplicate_free(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise DictionaryError("同一JSON内に重複キーがあります。")
        result[key] = value
    return result


def decode_entries(data):
    try:
        parsed = json.loads(data.decode("utf-8"), object_pairs_hook=_duplicate_free)
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        raise DictionaryError("UTF-8のJSON形式を確認してください。") from None
    if not isinstance(parsed, dict) or len(parsed) > MAX_FILE_ENTRIES:
        raise DictionaryError("辞書の形式または登録件数が上限を超えています。")
    for key, value in parsed.items():
        if not isinstance(key, str) or not key or not isinstance(value, str):
            raise DictionaryError("空でない変換前文字列と文字列の読み方が必要です。")
        try:
            key.encode("utf-8")
            value.encode("utf-8")
        except UnicodeError:
            raise DictionaryError("不正なUnicode文字列があります。") from None
    return parsed


def _component(name):
    if (not isinstance(name, str) or not name or name in (".", "..")
            or "/" in name or "\\" in name
            or any(ord(c) < 32 or ord(c) == 127 for c in name)):
        raise DictionaryError("辞書の保存場所が不正です。")
    try:
        name.encode("utf-8")
    except UnicodeError:
        raise DictionaryError("辞書のファイル名が不正です。") from None
    return name


def _parts(relative):
    if not isinstance(relative, str):
        raise DictionaryError("辞書の保存場所が不正です。")
    parts = PurePosixPath(relative).parts
    if not parts or "/".join(parts) != relative:
        raise DictionaryError("辞書の保存場所が不正です。")
    return tuple(_component(p) for p in parts)


def _exclusive_user_group(gid):
    """Only the current user and root may belong to a write-enabled group."""
    try:
        uids = {entry.pw_uid for entry in pwd.getpwall() if entry.pw_gid == gid}
        uids.update(pwd.getpwnam(name).pw_uid for name in grp.getgrgid(gid).gr_mem)
    except (KeyError, OSError):
        return False
    return uids <= {0, os.geteuid()}


def _owned_permissions(fd, info):
    mode = stat.S_IMODE(info.st_mode)
    if (info.st_uid != os.geteuid() or mode & 0o002
            or (mode & 0o020 and not _exclusive_user_group(info.st_gid))
            or {"system.posix_acl_access", "system.posix_acl_default"}.intersection(os.listxattr(fd))):
        raise DictionaryError("辞書保存先の所有者・書き込み権限を確認してください。")


def _owned_directory(fd):
    _owned_permissions(fd, os.fstat(fd))


@contextmanager
def directory(root, parts=(), *, create=False, owned=False):
    """Open every directory without following symlinks."""
    fd = None
    try:
        if create:
            # Project root is trusted; the dictionary root itself must be a real directory.
            try:
                os.mkdir(root, mode=0o700)
            except FileExistsError:
                pass
        fd = os.open(root, DIR_FLAGS)
        if owned:
            _owned_directory(fd)
        for part in parts:
            _component(part)
            if create:
                try:
                    os.mkdir(part, mode=0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            child = os.open(part, DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
            if owned:
                _owned_directory(fd)
        yield fd
    finally:
        if fd is not None:
            os.close(fd)


def _read_at(fd, name, *, owned=False):
    _component(name)
    source = os.open(name, FILE_FLAGS, dir_fd=fd)
    with os.fdopen(source, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_FILE_BYTES:
            raise DictionaryError("通常のJSONファイル（16 MiB以下）が必要です。")
        if owned:
            _owned_permissions(stream.fileno(), info)
        data = stream.read(MAX_FILE_BYTES + 1)
        after = os.fstat(stream.fileno())
        current = os.stat(name, dir_fd=fd, follow_symlinks=False)
        fingerprint = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
        if len(data) > MAX_FILE_BYTES or fingerprint(info) != fingerprint(after) or fingerprint(info) != fingerprint(current):
            raise DictionaryError("辞書ファイルが読み込み中に変更されました。")
        return data


def _revision(data):
    return hashlib.sha256(data).hexdigest()


@dataclass
class Source:
    path: str
    entries: dict[str, str] = field(default_factory=dict)
    revision: str = ""
    error: str | None = None

    def status(self):
        return dict(path=self.path, entry_count=len(self.entries), success=self.error is None,
                    error=self.error)


@dataclass
class Group:
    directory: str
    exists: bool = False
    sources: list[Source] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    merged: dict[str, str] = field(default_factory=dict)

    def status(self):
        return dict(directory=self.directory, exists=self.exists, file_count=len(self.sources),
                    entry_count=len(self.merged), files=[s.status() for s in self.sources],
                    errors=self.errors, merged_entries=self.merged)


class DictionaryStore:
    def __init__(self, root):
        self.root = Path(root)

    def games(self):
        try:
            with directory(self.root, ("game",)) as fd:
                names = []
                for name in os.listdir(fd):
                    try:
                        _component(name)
                        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                        if stat.S_ISDIR(info.st_mode):
                            names.append(name)
                    except (DictionaryError, OSError):
                        continue
                return sorted(names, key=lambda n: (n.lower(), n))
        except OSError:
            return []

    def inspect(self, parts, *, optional=False):
        result = Group(str(self.root.joinpath(*parts)))
        candidates = []

        def walk(fd, prefix, depth):
            if depth > MAX_DEPTH or len(candidates) > MAX_FILES:
                raise DictionaryError("辞書ファイル数またはディレクトリ階層が上限を超えています。")
            for name in sorted(os.listdir(fd)):
                if len(candidates) > MAX_FILES:
                    raise DictionaryError("辞書ファイル数が上限を超えています。")
                try:
                    _component(name)
                    info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                    path = (*prefix, name)
                    if stat.S_ISDIR(info.st_mode):
                        child = os.open(name, DIR_FLAGS, dir_fd=fd)
                        try:
                            walk(child, path, depth + 1)
                        finally:
                            os.close(child)
                    elif name.endswith(".json"):
                        if len(candidates) >= MAX_FILES:
                            raise DictionaryError("辞書ファイル数が上限を超えています。")
                        candidates.append(path)
                    elif stat.S_ISLNK(info.st_mode):
                        result.errors.append("辞書ディレクトリ内のリンクを読み飛ばしました。")
                except OSError:
                    result.errors.append("辞書ディレクトリ内の項目を確認できません。")

        try:
            with directory(self.root, parts) as fd:
                result.exists = True
                walk(fd, tuple(parts), 0)
        except FileNotFoundError:
            if not optional:
                result.errors.append("辞書ディレクトリが存在しません。")
        except (DictionaryError, OSError) as exc:
            result.errors.append(str(exc) if isinstance(exc, DictionaryError) else "辞書ディレクトリを安全に開けません。")
        if result.exists and not candidates and not optional and not result.errors:
            result.errors.append("JSON辞書ファイルがありません。")

        total = 0
        for path in sorted(candidates):
            label = "/".join(path)
            try:
                with directory(self.root, path[:-1]) as fd:
                    data = _read_at(fd, path[-1])
                entries = decode_entries(data)
                total += len(entries)
                if total > MAX_TOTAL_ENTRIES:
                    raise DictionaryError("辞書グループの登録件数が上限を超えています。")
                source = Source(label, entries, _revision(data))
                result.merged.update(entries)
            except (DictionaryError, OSError) as exc:
                error = str(exc) if isinstance(exc, DictionaryError) else "辞書ファイルを安全に読み込めません。"
                source = Source(label, error=error)
                result.errors.append(f"{label}: {error}")
            result.sources.append(source)
        return result

    def snapshot(self, selected_game):
        selected_game = selected_game.strip() if isinstance(selected_game, str) else None
        games = self.games()
        common = self.inspect(("common",))
        if selected_game == "":
            game = Group("", exists=True)
        elif isinstance(selected_game, str) and selected_game in games:
            game = self.inspect(("game", selected_game))
        else:
            game = Group("", errors=["選択されたゲーム辞書が存在しません。"])
        from services.shared_dictionary import SharedCatalog
        catalog = SharedCatalog.load(self.root)
        personal = self.inspect(("personal",), optional=True)
        groups = {"common": common, "game": game, "shared": catalog.group(self.root), "personal": personal}
        entries, origins, errors = {}, {}, []
        for group in groups.values():
            errors.extend(group.errors)
            for source in group.sources:
                if not source.error:
                    entries.update(source.entries)
                    origins.update(dict.fromkeys(source.entries, source.path))
        return Snapshot(selected_game, games, groups, entries, origins, errors, catalog)

    def edit_personal(self, snapshot, body):
        """Edit one source only. A stale page may never overwrite a newer version."""
        group = snapshot.groups["personal"]
        if group.errors:
            raise DictionaryError("個人辞書のエラーを解消してから編集してください。")
        operation = body.get("operation")
        if not isinstance(operation, str) or operation not in {"add", "edit", "delete"}:
            raise DictionaryError("編集操作が不正です。")
        sources = {s.path: s for s in group.sources}
        path = DEFAULT_PERSONAL if operation == "add" else body.get("source")
        if not isinstance(path, str):
            raise DictionaryError("編集対象が不正です。")
        source = sources.get(path)
        if operation != "add" and not source:
            raise DictionaryError("編集対象が見つかりません。")
        if "revision" not in body or body["revision"] != (source.revision if source else None):
            raise DictionaryError("辞書が変更されました。一覧を再読み込みしてください。")
        before = body.get("before")
        key, reading = body.get("key"), body.get("reading")
        entries = dict(source.entries) if source else {}
        if operation != "add":
            if not isinstance(before, str) or before not in entries:
                raise DictionaryError("編集対象の語句が見つかりません。")
        if operation != "delete":
            if (not isinstance(key, str) or not key.strip() or len(key) > 256
                    or not isinstance(reading, str) or len(reading) > 1024):
                raise DictionaryError("変換前は1〜256文字、読み方は1024文字以内にしてください。")
            if any(ord(c) < 32 or ord(c) == 127 for c in key + reading):
                raise DictionaryError("制御文字は登録できません。")
            if (operation == "add" or key != before) and key in group.merged:
                raise DictionaryError("個人辞書に同じ語句があります。既存の登録を編集してください。")
            if operation == "edit" and key != before:
                # Preserve the ordering of a renamed key relative to overlapping entries.
                entries = {key if k == before else k: reading if k == before else v
                           for k, v in entries.items()}
            else:
                entries[key] = reading
        else:
            if body.get("confirm") is not True:
                raise DictionaryError("削除の確認が必要です。")
            del entries[before]
        try:
            data = (json.dumps(entries, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        except UnicodeError:
            raise DictionaryError("不正なUnicode文字列があります。") from None
        if len(data) > MAX_FILE_BYTES or len(entries) > MAX_FILE_ENTRIES:
            raise DictionaryError("辞書の容量または登録件数が上限を超えています。")
        parts = _parts(path)
        if parts[0] != "personal" or not parts[-1].endswith(".json"):
            raise DictionaryError("個人辞書以外は変更できません。")
        with directory(self.root, parts[:-1], create=source is None, owned=True) as fd:
            current = _read_at(fd, parts[-1], owned=True) if source else None
            if source and _revision(current) != source.revision:
                raise DictionaryError("辞書が変更されました。一覧を再読み込みしてください。")
            if current is not None:
                _atomic_at(fd, "." + parts[-1] + ".avb-backup", current, backup=True)
            _atomic_at(fd, parts[-1], data, expected=current)


def _atomic_at(fd, name, data, *, expected=None, backup=False):
    def existing():
        try:
            return _read_at(fd, name, owned=True)
        except FileNotFoundError:
            return None
    original = existing()
    if not backup and original != expected:
        raise DictionaryError("辞書が変更されました。一覧を再読み込みしてください。")
    temp = ".avb-" + secrets.token_hex(16) + ".tmp"
    output = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=fd)
    try:
        with os.fdopen(output, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if existing() != original:
            raise DictionaryError("辞書が変更されました。一覧を再読み込みしてください。")
        os.replace(temp, name, src_dir_fd=fd, dst_dir_fd=fd)
        os.fsync(fd)
    finally:
        try:
            os.unlink(temp, dir_fd=fd)
        except FileNotFoundError:
            pass


@dataclass
class Snapshot:
    selected_game: str
    games: list[str]
    groups: dict[str, Group]
    entries: dict[str, str]
    origins: dict[str, str]
    errors: list[str]
    catalog: object = None

    def status(self):
        return dict(selected_game=self.selected_game, available_games=self.games,
                    **{name: group.status() for name, group in self.groups.items()},
                    effective_entry_count=len(self.entries), has_errors=bool(self.errors),
                    errors=self.errors)

    def list_rows(self, group, query, page, per_page=50):
        sources = self.groups[group].sources
        query = query.casefold()
        rows = []
        for source in sources:
            for key, reading in source.entries.items():
                if query in key.casefold() or query in reading.casefold():
                    rows.append(dict(key=key, reading=reading, source=source.path,
                                     revision=source.revision,
                                     effective=self.origins.get(key) == source.path,
                                     effective_source=self.origins.get(key)))
        rows.sort(key=lambda r: (r["key"].casefold(), r["key"], r["source"]))
        count = len(rows)
        start = (page - 1) * per_page
        default = next((s.revision for s in sources if s.path == DEFAULT_PERSONAL), None)
        return dict(rows=rows[start:start+per_page], count=count, page=page, per_page=per_page,
                    default_revision=default, errors=self.errors, editable=not self.groups["personal"].errors,
                    counts={name: len(g.merged) for name, g in self.groups.items()},
                    effective_count=len(self.entries))
