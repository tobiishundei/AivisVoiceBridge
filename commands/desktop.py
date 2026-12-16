"""Register a user-local Linux desktop entry and start/reuse the local Web UI."""
import argparse
import http.client
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from webui.instance import APP_ID, HOST, PORT, URL, ROOT, LAUNCH_LOCK, InstanceBusy, InstanceLease, identity

MARKER = "X-AivisVoiceBridge-Installation"
START_TIMEOUT = 20.0


def xdg_home(variable, default):
    value = os.environ.get(variable)
    return Path(value) if value and Path(value).is_absolute() else Path.home() / default


def desktop_path():
    return xdg_home("XDG_DATA_HOME", ".local/share") / "applications" / (APP_ID + ".desktop")


def desktop_value(text):
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        raise ValueError("Unsupported control character in installation path")
    return text.replace("\\", "\\\\")


def exec_arg(text):
    # The general desktop-entry escape layer is decoded before Exec quoting.
    escaped = "".join("\\" + ch if ch in '\\"$`' else ch for ch in text.replace("%", "%%"))
    return desktop_value('"' + escaped + '"')


def entry_text(root=ROOT):
    python = str(root / ".venv/bin/python")
    if "=" in python:
        raise ValueError("An executable path containing '=' cannot be registered")
    return "\n".join((
        "[Desktop Entry]",
        "Type=Application",
        "Name=AivisVoiceBridge",
        "Comment=Twitchコメント読み上げ",
        "Comment[en]=Twitch chat text-to-speech",
        "Exec=" + exec_arg(python) + " -B -m commands.desktop --launch",
        "TryExec=" + desktop_value(python),
        "Path=" + desktop_value(str(root)),
        "Icon=" + desktop_value(str(root / "webui/avb-app-icon.png")),
        "Terminal=false",
        "Categories=AudioVideo;Audio;",
        MARKER + "=" + identity(root)["installation"],
        "",
    ))


def check_directory(path, private=False):
    st = path.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o022:
        raise RuntimeError("保存先の所有者または権限を確認してください。")
    if private and stat.S_IMODE(st.st_mode) != 0o700:
        raise RuntimeError("ログ保存先の権限を確認してください（0700）。")


def read_entry(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_nlink != 1
                or st.st_size > 16384 or st.st_mode & 0o022):
            raise RuntimeError("既存のデスクトップ登録を確認してください。")
        return f.read(16385)


def register(root=ROOT):
    path = desktop_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    check_directory(path.parent)
    wanted = entry_text(root).encode("utf-8")
    existing = read_entry(path)
    if existing == wanted:
        return "DESKTOP_ENTRY=ALREADY_REGISTERED"
    if existing is not None:
        raise RuntimeError("既存の同名デスクトップ登録が異なります。上書きせず停止しました。")
    fd, tmpname = tempfile.mkstemp(prefix=".avb-entry-", dir=path.parent)
    tmp = Path(tmpname)
    try:
        with os.fdopen(fd, "wb") as f:
            os.fchmod(f.fileno(), 0o644)
            f.write(wanted)
            f.flush()
            os.fsync(f.fileno())
        # Never overwrite a concurrently created or custom entry.
        os.link(tmp, path, follow_symlinks=False)
    finally:
        tmp.unlink(missing_ok=True)
    return "DESKTOP_ENTRY=REGISTERED"


def unregister(root=ROOT):
    path = desktop_path()
    if not path.parent.exists():
        return "DESKTOP_ENTRY=ABSENT"
    check_directory(path.parent)
    current = read_entry(path)
    if current is None:
        return "DESKTOP_ENTRY=ABSENT"
    if current != entry_text(root).encode("utf-8"):
        raise RuntimeError("デスクトップ登録が変更されているため自動削除しません。")
    path.unlink()
    return "DESKTOP_ENTRY=REMOVED"


def probe(root=ROOT):
    # Direct loopback HTTP only; no proxy or redirects, bounded response.
    connection = http.client.HTTPConnection(HOST, PORT, timeout=1.0)
    try:
        connection.request("GET", "/api/app/instance")
        response = connection.getresponse()
        if response.status == 200 and json.loads(response.read(4097)) == identity(root):
            return "ready"
        return "other"
    except ConnectionRefusedError:
        return "absent"
    except (OSError, ValueError, http.client.HTTPException):
        return "other"
    finally:
        connection.close()


def open_browser():
    command = shutil.which("xdg-open")
    if not command:
        raise RuntimeError("xdg-open が見つかりません。ブラウザで " + URL + " を開いてください。")
    subprocess.Popen([command, URL], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)


def log_directory():
    path = xdg_home("XDG_STATE_HOME", ".local/state") / "AivisVoiceBridge"
    path.mkdir(parents=True, mode=0o700, exist_ok=True)
    check_directory(path, private=True)
    return path


def launch(root=ROOT):
    deadline = time.monotonic() + START_TIMEOUT + 3
    while True:
        try:
            lease = InstanceLease(LAUNCH_LOCK, root)
            break
        except InstanceBusy:
            if time.monotonic() >= deadline:
                raise RuntimeError("起動処理が完了していません。")
            time.sleep(0.2)
    with lease:
        state = probe(root)
        if state == "ready":
            open_browser()
            return "WEBUI=REUSED"
        if state == "other":
            raise RuntimeError("ポート17564は別の処理が使用しています。既存の処理は停止しません。")
        python = root / ".venv/bin/python"
        if not python.is_file() or not os.access(python, os.X_OK):
            raise RuntimeError("先に install.sh を実行してください。")
        fd, filename = tempfile.mkstemp(prefix="webui-", suffix=".log", dir=log_directory())
        with os.fdopen(fd, "wb") as output:
            child = subprocess.Popen([str(python), "-B", "-m", "webui.app"], cwd=root,
                                      stdin=subprocess.DEVNULL, stdout=output, stderr=output,
                                      start_new_session=True, umask=0o077)
        deadline = time.monotonic() + START_TIMEOUT
        try:
            while time.monotonic() < deadline:
                if probe(root) == "ready":
                    open_browser()
                    return "WEBUI=STARTED"
                if child.poll() is not None:
                    # A concurrently started manual Web UI may acquire the server first.
                    if probe(root) == "ready":
                        open_browser()
                        return "WEBUI=REUSED"
                    raise RuntimeError("Web UIを起動できませんでした。ログ: " + filename)
                time.sleep(0.25)
            raise RuntimeError("Web UIの起動がタイムアウトしました。ログ: " + filename)
        except BaseException:
            # Never terminate a process by port or name. Only our own failed child
            # may be stopped; leave a ready Web UI running if browser launch failed.
            if child.poll() is None and probe(root) != "ready":
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=5)
            raise


def show_error(message):
    print(message, file=sys.stderr, flush=True)
    # Optional desktop notification, no new mandatory GUI dependency.
    notifier = shutil.which("zenity")
    if notifier:
        subprocess.Popen([notifier, "--error", "--title=AivisVoiceBridge", "--text=" + message],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    elif shutil.which("notify-send"):
        subprocess.Popen(["notify-send", "AivisVoiceBridge", message],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--register", action="store_true")
    mode.add_argument("--unregister", action="store_true")
    mode.add_argument("--launch", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        if os.geteuid() == 0:
            raise RuntimeError("rootでは実行しないでください。")
        result = register() if args.register else unregister() if args.unregister else launch()
        print(result, flush=True)
        return 0
    except (RuntimeError, OSError, ValueError) as exc:
        if args.launch:
            show_error(str(exc))
        else:
            print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
