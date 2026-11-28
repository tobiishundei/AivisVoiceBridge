"""
機密情報を含むファイルの安全な保存処理。

LinuxなどのPOSIX環境では、
機密ファイルのアクセス権限を600に制限する。
"""

import json
import os
import stat
import tempfile

from pathlib import Path
from typing import Any


PRIVATE_FILE_MODE = 0o600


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
