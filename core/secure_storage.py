"""
機密情報を含むファイルの安全な保存処理。

LinuxなどのPOSIX環境では、
機密ファイルのアクセス権限を600に制限する。
"""

import errno
import json
import os
import secrets
import stat
import tempfile

from pathlib import Path
from typing import Any


PRIVATE_FILE_MODE = 0o600
PRIVATE_DIRECTORY_MODE = 0o700
MAX_PRIVATE_FILE_BYTES = 64 * 1024


class SecureStorageError(RuntimeError):
    """
    新方式の安全なファイル操作に関する基底例外。
    """


class SecureStorageUnsafeError(SecureStorageError):
    """
    ファイルまたはディレクトリの安全性を確認できない。
    """


class SecureStorageReadError(SecureStorageError):
    """
    保存領域またはファイルの読み込みに失敗した。
    """


class SecureStorageWriteError(SecureStorageError):
    """
    保存領域またはファイルの書き込みに失敗した。
    """


class SecureStorageUncertainError(SecureStorageError):
    """
    ファイル操作の永続化結果を確定できない。
    """


def protect_private_file(path: Path) -> bool:
    """
    既存の機密ファイルを保護する。

    ファイルが存在しない場合はFalseを返す。
    シンボリックリンクや通常ファイル以外は拒否する。
    """

    path = Path(path)

    try:
        file_stat = path.lstat()

    except FileNotFoundError:
        return False

    if not stat.S_ISREG(file_stat.st_mode):
        raise ValueError(
            "機密ファイルは通常ファイルである必要があります。"
        )

    if os.name == "posix":
        fd = os.open(
            path,
            os.O_RDONLY
            | os.O_NOFOLLOW
            | os.O_NONBLOCK,
        )

        try:
            opened_stat = os.fstat(fd)

            if not stat.S_ISREG(opened_stat.st_mode):
                raise ValueError(
                    "機密ファイルは通常ファイルである必要があります。"
                )

            os.fchmod(
                fd,
                PRIVATE_FILE_MODE,
            )

        finally:
            os.close(fd)

    return True


def write_private_bytes(
    path: Path,
    data: bytes,
) -> None:
    """
    機密データを安全に保存する。

    同一ディレクトリ内に一時ファイルを作成し、
    書き込み完了後にアトミックに置換する。
    """

    path = Path(path)

    protect_private_file(path)

    temporary_path = None

    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            prefix=f".{path.name}.",
            suffix=".tmp",
            dir=path.parent,
            delete=False,
        ) as temporary_file:

            temporary_path = Path(
                temporary_file.name
            )

            if os.name == "posix":
                os.fchmod(
                    temporary_file.fileno(),
                    PRIVATE_FILE_MODE,
                )

            temporary_file.write(data)
            temporary_file.flush()

            os.fsync(
                temporary_file.fileno()
            )

        os.replace(
            temporary_path,
            path,
        )

    finally:
        if temporary_path is not None:
            temporary_path.unlink(
                missing_ok=True
            )


def write_private_json(
    path: Path,
    data: Any,
    *,
    ensure_ascii: bool = False,
    indent: int | None = 2,
    trailing_newline: bool = True,
) -> None:
    """
    JSON形式の機密データを安全に保存する。
    """

    content = json.dumps(
        data,
        ensure_ascii=ensure_ascii,
        indent=indent,
    )

    if trailing_newline:
        content += "\n"

    write_private_bytes(
        path,
        content.encode("utf-8"),
    )


def copy_private_file(
    source: Path,
    destination: Path,
) -> None:
    """
    機密ファイルの安全なバックアップを作成する。

    コピー元のアクセス権限は引き継がず、
    コピー先を機密ファイルとして保存する。
    """

    source = Path(source)
    destination = Path(destination)

    if not protect_private_file(source):
        raise FileNotFoundError(source)

    write_private_bytes(
        destination,
        source.read_bytes(),
    )


def _validate_storage_entry_name(
    name: str,
) -> None:
    """
    ディレクトリ内の単一エントリ名を検証する。

    絶対パス、相対パスによる移動、
    パス区切り文字などを拒否する。
    """

    if (
        not isinstance(name, str)
        or not name
        or name in (".", "..")
        or "/" in name
        or "\\" in name
        or any(
            ord(character) < 32
            or ord(character) == 127
            for character in name
        )
    ):
        raise SecureStorageUnsafeError(
            "保存領域のエントリ名が不正です。"
        )


def _validate_storage_parent_fd(
    directory_fd: int,
) -> None:
    """
    親ディレクトリのファイル記述子を検証する。

    実行ユーザーが所有し、
    グループやその他のユーザーに
    書き込みを許可していないことを確認する。
    """

    try:
        directory_stat = os.fstat(
            directory_fd
        )

    except OSError:
        raise SecureStorageReadError(
            "親ディレクトリを確認できません。"
        ) from None

    if not stat.S_ISDIR(
        directory_stat.st_mode
    ):
        raise SecureStorageUnsafeError(
            "親ディレクトリの形式が不正です。"
        )

    if directory_stat.st_uid != os.geteuid():
        raise SecureStorageUnsafeError(
            "親ディレクトリの所有者が不正です。"
        )

    if directory_stat.st_mode & 0o022:
        raise SecureStorageUnsafeError(
            "親ディレクトリの権限が安全ではありません。"
        )


def _validate_private_directory_fd(
    directory_fd: int,
) -> None:
    """
    機密情報保存用ディレクトリを検証する。

    所有者とアクセス権限を厳格に確認し、
    不正な権限を自動修正しない。
    """

    try:
        directory_stat = os.fstat(
            directory_fd
        )

    except OSError:
        raise SecureStorageReadError(
            "機密ディレクトリを確認できません。"
        ) from None

    if not stat.S_ISDIR(
        directory_stat.st_mode
    ):
        raise SecureStorageUnsafeError(
            "機密ディレクトリの形式が不正です。"
        )

    if directory_stat.st_uid != os.geteuid():
        raise SecureStorageUnsafeError(
            "機密ディレクトリの所有者が不正です。"
        )

    if (
        stat.S_IMODE(directory_stat.st_mode)
        != PRIVATE_DIRECTORY_MODE
    ):
        raise SecureStorageUnsafeError(
            "機密ディレクトリの権限が不正です。"
        )


def _close_after_storage_failure(file_fd: int) -> None:
    # Preserve the primary exception. On Linux, close may release the
    # descriptor even if it reports an error; never retry that FD number.
    try:
        os.close(file_fd)
    except OSError:
        pass


def open_private_directory_at(
    parent_fd: int,
    name: str,
    *,
    create: bool = False,
) -> int:
    """
    親ディレクトリFDを基準として、
    安全な機密ディレクトリを開く。

    create=Trueの場合は、
    存在しないディレクトリの作成を許可する。

    戻り値のファイル記述子は、
    呼び出し元がos.close()で解放する。
    """

    _validate_storage_entry_name(name)

    _validate_storage_parent_fd(
        parent_fd
    )

    if create:
        try:
            os.mkdir(
                name,
                mode=PRIVATE_DIRECTORY_MODE,
                dir_fd=parent_fd,
            )

        except FileExistsError:
            pass

        except OSError:
            raise SecureStorageWriteError(
                "機密ディレクトリを作成できません。"
            ) from None

    try:
        directory_fd = os.open(
            name,
            os.O_RDONLY
            | os.O_DIRECTORY
            | os.O_NOFOLLOW
            | os.O_CLOEXEC,
            dir_fd=parent_fd,
        )

    except FileNotFoundError:
        raise SecureStorageReadError(
            "機密ディレクトリが存在しません。"
        ) from None

    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise SecureStorageUnsafeError(
                "機密ディレクトリを安全に開けません。"
            ) from None
        raise SecureStorageReadError(
            "機密ディレクトリを開けません。"
        ) from None

    try:
        _validate_private_directory_fd(
            directory_fd
        )

        if create:
            try:
                os.fsync(directory_fd)
                os.fsync(parent_fd)

            except OSError:
                raise SecureStorageUncertainError(
                    "機密ディレクトリの永続化を確認できません。"
                ) from None

    except BaseException:
        _close_after_storage_failure(directory_fd)
        raise

    return directory_fd


def _validate_private_file_fd(
    file_fd: int,
) -> os.stat_result:
    """
    機密ファイルのファイル記述子を検証する。

    通常ファイル、所有者、アクセス権限、
    ハードリンク数を厳格に確認する。

    検証に成功した場合はstat情報を返す。
    """

    try:
        file_stat = os.fstat(
            file_fd
        )

    except OSError:
        raise SecureStorageReadError(
            "機密ファイルを確認できません。"
        ) from None

    if not stat.S_ISREG(
        file_stat.st_mode
    ):
        raise SecureStorageUnsafeError(
            "機密ファイルの形式が不正です。"
        )

    if file_stat.st_uid != os.geteuid():
        raise SecureStorageUnsafeError(
            "機密ファイルの所有者が不正です。"
        )

    if (
        stat.S_IMODE(file_stat.st_mode)
        != PRIVATE_FILE_MODE
    ):
        raise SecureStorageUnsafeError(
            "機密ファイルの権限が不正です。"
        )

    if file_stat.st_nlink != 1:
        raise SecureStorageUnsafeError(
            "機密ファイルのリンク数が不正です。"
        )

    return file_stat


def read_private_bytes_at(
    directory_fd: int,
    name: str,
) -> bytes | None:
    """
    検証済みの機密ディレクトリを基準として、
    機密ファイルを安全に読み込む。

    ファイルが存在しない場合はNoneを返す。

    ファイルの検証と読み込みには、
    同一のファイル記述子を使用する。

    最大ファイルサイズを超えるデータは拒否する。
    """

    _validate_storage_entry_name(name)

    _validate_private_directory_fd(
        directory_fd
    )

    try:
        file_fd = os.open(
            name,
            os.O_RDONLY
            | os.O_NOFOLLOW
            | os.O_NONBLOCK
            | os.O_CLOEXEC,
            dir_fd=directory_fd,
        )

    except FileNotFoundError:
        return None

    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise SecureStorageUnsafeError(
                "機密ファイルを安全に開けません。"
            ) from None
        raise SecureStorageReadError(
            "機密ファイルを安全に開けません。"
        ) from None

    try:
        file_stat = _validate_private_file_fd(
            file_fd
        )

        if (
            file_stat.st_size
            > MAX_PRIVATE_FILE_BYTES
        ):
            raise SecureStorageUnsafeError(
                "機密ファイルのサイズが上限を超えています。"
            )

        data = bytearray()

        try:
            while True:
                remaining = (
                    MAX_PRIVATE_FILE_BYTES
                    + 1
                    - len(data)
                )

                chunk = os.read(
                    file_fd,
                    min(8192, remaining),
                )

                if not chunk:
                    break

                data.extend(chunk)

                if (
                    len(data)
                    > MAX_PRIVATE_FILE_BYTES
                ):
                    raise SecureStorageUnsafeError(
                        "機密ファイルのサイズが上限を超えています。"
                    )

        except OSError:
            raise SecureStorageReadError(
                "機密ファイルを読み込めません。"
            ) from None

        final_stat = _validate_private_file_fd(
            file_fd
        )

        if (
            final_stat.st_size
            != file_stat.st_size
            or final_stat.st_size
            != len(data)
            or final_stat.st_mtime_ns
            != file_stat.st_mtime_ns
            or final_stat.st_ctime_ns
            != file_stat.st_ctime_ns
        ):
            raise SecureStorageUnsafeError(
                "読み込み中に機密ファイルが変更されました。"
            )

        result = bytes(data)

    except BaseException:
        _close_after_storage_failure(file_fd)
        raise

    try:
        os.close(file_fd)
    except OSError:
        raise SecureStorageReadError(
            "機密ファイルを閉じられません。"
        ) from None

    return result


def _validate_private_target_at(
    directory_fd: int,
    name: str,
) -> bool:
    """
    保存・削除対象のファイルを検証する。

    シンボリックリンクを追跡せず、
    ファイルの形式、所有者、権限、
    ハードリンク数を確認する。

    ファイルが存在しない場合はFalseを返す。
    """

    _validate_storage_entry_name(name)

    _validate_private_directory_fd(
        directory_fd
    )

    try:
        file_stat = os.stat(
            name,
            dir_fd=directory_fd,
            follow_symlinks=False,
        )

    except FileNotFoundError:
        return False

    except OSError:
        raise SecureStorageReadError(
            "機密ファイルの状態を確認できません。"
        ) from None

    if not stat.S_ISREG(
        file_stat.st_mode
    ):
        raise SecureStorageUnsafeError(
            "機密ファイルの形式が不正です。"
        )

    if file_stat.st_uid != os.geteuid():
        raise SecureStorageUnsafeError(
            "機密ファイルの所有者が不正です。"
        )

    if (
        stat.S_IMODE(file_stat.st_mode)
        != PRIVATE_FILE_MODE
    ):
        raise SecureStorageUnsafeError(
            "機密ファイルの権限が不正です。"
        )

    if file_stat.st_nlink != 1:
        raise SecureStorageUnsafeError(
            "機密ファイルのリンク数が不正です。"
        )

    return True


def _create_private_temporary_file_at(
    directory_fd: int,
) -> tuple[int, str]:
    """
    機密ディレクトリ内に一時ファイルを作成する。

    予測困難なファイル名とO_EXCLを使用し、
    既存ファイルの上書きを防止する。

    ファイル記述子とファイル名を返す。
    """

    _validate_private_directory_fd(
        directory_fd
    )

    for _ in range(10):
        try:
            temporary_name = (
                ".avb-private-"
                + secrets.token_hex(16)
                + ".tmp"
            )
        except OSError:
            raise SecureStorageWriteError(
                "機密一時ファイル名を生成できません。"
            ) from None

        try:
            file_fd = os.open(
                temporary_name,
                os.O_WRONLY
                | os.O_CREAT
                | os.O_EXCL
                | os.O_NOFOLLOW
                | os.O_CLOEXEC,
                PRIVATE_FILE_MODE,
                dir_fd=directory_fd,
            )

        except FileExistsError:
            continue

        except OSError:
            raise SecureStorageWriteError(
                "機密一時ファイルを作成できません。"
            ) from None

        return file_fd, temporary_name

    raise SecureStorageWriteError(
        "機密一時ファイル名を確保できません。"
    )


def _write_all_private_bytes(
    file_fd: int,
    data: bytes,
) -> None:
    """
    指定されたデータをすべて書き込む。

    部分書き込みに対応し、
    書き込みが進まない場合は失敗とする。
    """

    view = memoryview(data)
    offset = 0

    try:
        while offset < len(view):
            written = os.write(
                file_fd,
                view[offset:],
            )

            if (
                written <= 0
                or written > len(view) - offset
            ):
                raise SecureStorageWriteError(
                    "機密ファイルへの書き込みが進みません。"
                )

            offset += written

    except OSError:
        raise SecureStorageWriteError(
            "機密ファイルに書き込めません。"
        ) from None

    finally:
        view.release()


def write_private_bytes_at(
    directory_fd: int,
    name: str,
    data: bytes,
) -> None:
    """
    機密ファイルをアトミックに保存する。

    同一ディレクトリ内に一時ファイルを作成し、
    データを書き込んで永続化した後、
    保存先ファイルをアトミックに置換する。

    置換後はディレクトリも永続化する。

    置換処理以降の結果を確定できない場合は、
    SecureStorageUncertainErrorを送出する。

    呼び出し元は排他制御を行う必要がある。
    """

    _validate_storage_entry_name(name)

    _validate_private_directory_fd(
        directory_fd
    )

    if not isinstance(data, bytes):
        raise SecureStorageWriteError(
            "機密ファイルの保存データ形式が不正です。"
        )

    if len(data) > MAX_PRIVATE_FILE_BYTES:
        raise SecureStorageUnsafeError(
            "機密ファイルのサイズが上限を超えています。"
        )

    _validate_private_target_at(
        directory_fd,
        name,
    )

    temporary_name = None

    try:
        file_fd, temporary_name = (
            _create_private_temporary_file_at(
                directory_fd
            )
        )

        try:
            try:
                os.fchmod(
                    file_fd,
                    PRIVATE_FILE_MODE,
                )

            except OSError:
                raise SecureStorageWriteError(
                    "機密一時ファイルの権限を設定できません。"
                ) from None

            _validate_private_file_fd(
                file_fd
            )

            _write_all_private_bytes(
                file_fd,
                data,
            )

            file_stat = _validate_private_file_fd(
                file_fd
            )

            if file_stat.st_size != len(data):
                raise SecureStorageWriteError(
                    "機密ファイルの書き込みサイズが一致しません。"
                )

            try:
                os.fsync(file_fd)

            except OSError:
                raise SecureStorageWriteError(
                    "機密一時ファイルを永続化できません。"
                ) from None

        except BaseException:
            _close_after_storage_failure(file_fd)
            raise

        else:
            try:
                os.close(file_fd)

            except OSError:
                raise SecureStorageWriteError(
                    "機密一時ファイルを閉じられません。"
                ) from None

        _validate_private_target_at(
            directory_fd,
            name,
        )

        try:
            os.replace(
                temporary_name,
                name,
                src_dir_fd=directory_fd,
                dst_dir_fd=directory_fd,
            )

        except OSError:
            raise SecureStorageUncertainError(
                "機密ファイルの置換結果を確認できません。"
            ) from None

        temporary_name = None

        try:
            os.fsync(directory_fd)

        except OSError:
            raise SecureStorageUncertainError(
                "機密ファイルの永続化を確認できません。"
            ) from None

    finally:
        if temporary_name is not None:
            try:
                os.unlink(
                    temporary_name,
                    dir_fd=directory_fd,
                )

            except FileNotFoundError:
                pass

            except OSError:
                raise SecureStorageUncertainError(
                    "機密一時ファイルの削除結果を確認できません。"
                ) from None


def delete_private_file_at(
    directory_fd: int,
    name: str,
) -> bool:
    """
    機密ファイルを安全に削除する。

    ファイルの安全性を確認してから削除し、
    ディレクトリの永続化を行う。

    ファイルを削除した場合はTrue、
    存在しなかった場合はFalseを返す。

    存在しない場合もディレクトリを永続化し、
    過去の削除処理の永続化を再試行できるようにする。

    呼び出し元は排他制御を行う必要がある。
    """

    exists = _validate_private_target_at(
        directory_fd,
        name,
    )

    if exists:
        try:
            os.unlink(
                name,
                dir_fd=directory_fd,
            )

        except OSError:
            raise SecureStorageUncertainError(
                "機密ファイルの削除結果を確認できません。"
            ) from None

    try:
        os.fsync(directory_fd)

    except OSError:
        raise SecureStorageUncertainError(
            "機密ファイル削除の永続化を確認できません。"
        ) from None

    return exists
