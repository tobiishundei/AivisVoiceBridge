"""Convert a local UTF-8 CSV into an AVB dictionary JSON without overwriting files."""
import argparse
import csv
import io
import os
import stat
import sys
import tempfile
from pathlib import Path

from services.dictionary_store import DictionaryError, MAX_FILE_BYTES, MAX_FILE_ENTRIES
from services.shared_dictionary import encode, import_document, make_document

ROOT = Path(__file__).resolve().parents[1]
HEADERS = (["key", "reading"], ["変換前", "読み方"])


def read_csv(path, *, allow_empty_reading=False):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE_BYTES:
            raise DictionaryError("16 MiB以下の通常のCSVファイルを指定してください。")
        raw = stream.read(MAX_FILE_BYTES + 1)
    if len(raw) > MAX_FILE_BYTES:
        raise DictionaryError("CSVファイルは16 MiB以下にしてください。")
    try:
        reader = csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
    except UnicodeError:
        raise DictionaryError("UTF-8（BOM付きも可）のCSVを指定してください。") from None
    entries, origin = {}, {}
    try:
        header = next(reader, None)
        if header not in HEADERS:
            raise DictionaryError("1行目は key,reading または 変換前,読み方 にしてください。")
        while True:
            line = reader.line_num + 1
            row = next(reader, None)
            if row is None:
                break
            if not row or row == ["", ""]:
                continue
            if len(row) != 2:
                raise DictionaryError(f"{line}行目：2列必要です。")
            key, reading = row
            if not key.strip() or len(key) > 256 or len(reading) > 1024:
                raise DictionaryError(f"{line}行目：語句1〜256文字、読み方1024文字以内にしてください。")
            if any(ord(c) < 32 or ord(c) == 127 for c in key + reading):
                raise DictionaryError(f"{line}行目：制御文字・改行は登録できません。")
            if reading == "" and not allow_empty_reading:
                raise DictionaryError(f"{line}行目：空の読み方は語句を除去します。意図した場合のみ --allow-empty-reading を指定してください。")
            if key in entries:
                raise DictionaryError(f"{line}行目：{origin[key]}行目と同じ変換前語句があります。")
            if len(entries) >= MAX_FILE_ENTRIES:
                raise DictionaryError("登録語数が10万語を超えています。")
            entries[key] = reading
            origin[key] = line
    except csv.Error:
        raise DictionaryError(f"{reader.line_num}行目前後：CSV形式を確認してください。") from None
    if not entries:
        raise DictionaryError("登録する語句がありません。")
    return entries


def convert(entries, *, pack_id=None, name=None, version=None, author=None,
            license=None, theme=None, source=None):
    if pack_id is None:
        if any(v is not None for v in (name, version, author, license, theme, source)):
            raise DictionaryError("共有形式のメタデータを指定する場合は --id が必要です。")
        data = encode(entries)
        # Check the same importer that the Web UI uses, including detection of
        # portable documents vs legacy flat JSON.
        imported = import_document(data, dict(name="CSV", version="1", author="", license=""))
        if imported["entries"] != entries or list(imported["entries"]) != list(entries):
            raise DictionaryError("フラットJSONとして導入できません。共有形式を指定してください。")
    else:
        data = encode(make_document(
            dict(name=name, version=version, author=author or "", license=license or "",
                 theme=theme or "", source=source or ""), entries, pack_id))
        import_document(data, {})
    return data


def output_path(path):
    path = path.absolute()
    if path.suffix.lower() != ".json":
        raise DictionaryError("出力ファイルの拡張子は .json にしてください。")
    parent = path.parent.resolve(strict=True)
    managed = (ROOT / "dictionaries").resolve()
    if parent == managed or managed in parent.parents:
        raise DictionaryError("辞書管理ディレクトリへ直接保存せず、別の場所に出力してWeb UIから導入してください。")
    if not parent.is_dir():
        raise DictionaryError("出力先のディレクトリがありません。")
    return parent / path.name


def write_new(path, data):
    """Publish complete bytes atomically without replacing any existing path."""
    path = output_path(path)
    fd, temp = tempfile.mkstemp(prefix=".avb-csv-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(temp, path, follow_symlinks=False)
        except FileExistsError:
            raise DictionaryError("出力ファイルが既に存在します。別のファイル名を指定してください。") from None
    finally:
        os.unlink(temp)


def main(argv=None):
    parser = argparse.ArgumentParser(description="CSVから辞書JSONを作成します（既存ファイルは上書きしません）。")
    parser.add_argument("input", type=Path, help="UTF-8 CSV（BOM可）")
    parser.add_argument("output", type=Path, nargs="?", help="新規JSONファイル")
    parser.add_argument("--check", action="store_true", help="変換・検証のみ（保存しない）")
    parser.add_argument("--allow-empty-reading", action="store_true", help="空の読み方による語句除去を明示的に許可")
    parser.add_argument("--id", help="共有形式の固定ID（版更新でも維持）")
    parser.add_argument("--name", help="共有辞書名")
    parser.add_argument("--version", help="共有辞書の版")
    parser.add_argument("--author", help="作者")
    parser.add_argument("--license", help="ライセンス")
    parser.add_argument("--theme", help="ゲーム・テーマ")
    parser.add_argument("--source", help="出所")
    args = parser.parse_args(argv)
    if args.check and args.output is not None:
        parser.error("--check の場合は出力先を指定しないでください。")
    if not args.check and args.output is None:
        parser.error("出力先または --check が必要です。")
    try:
        entries = read_csv(args.input, allow_empty_reading=args.allow_empty_reading)
        data = convert(entries, pack_id=args.id, name=args.name, version=args.version,
                       author=args.author, license=args.license, theme=args.theme, source=args.source)
        if not args.check:
            write_new(args.output, data)
    except DictionaryError as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 1
    except (OSError, UnicodeError):
        # Do not print path names or dictionary words in error logs.
        print("エラー: 入力・出力ファイル、保存先、権限を確認してください。", file=sys.stderr)
        return 1
    status = "検証成功（保存なし）" if args.check else "変換成功"
    print(f"{status}: {len(entries)}語 / {len(data)} bytes / 語句除去 {sum(v == '' for v in entries.values())}件")
    return 0


if __name__ == "__main__":
    sys.exit(main())
