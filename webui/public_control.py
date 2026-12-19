"""Local Web UI controller. All live auth and audio operations share one owner loop."""
import asyncio
from concurrent.futures import TimeoutError as FutureTimeout
import logging
import os
import re
import stat
import threading
import time
from pathlib import Path

from core.runtime_lock import RuntimeBusy, RuntimeLease, runtime_busy
from core.secure_storage import _validate_private_file_fd, SecureStorageUnsafeError
from core.storage_permissions import inspect_tokens_parent, narrow_tokens_parent, DIR_FLAGS
from twitch.public_token_storage import open_public_token_directory_at, PublicTokenStorage
from services.comment_overlay import CommentOverlay

ROOT = Path(__file__).resolve().parents[1]
TTY_URL = "https://www.twitch.tv/activate"


class ControlError(RuntimeError):
    pass


def saved_status(root):
    """Historical notification only. Never read or display saved token contents."""
    result = dict(saved=False, login=None, storage_error=False, needs_review=False,
                  storage_message="", repair_mode=None)
    rootfd = directory = fd = None
    location = "プロジェクトフォルダー"
    try:
        rootfd = os.open(root, DIR_FLAGS)
        location = "tokens/public（0700）"
        directory = open_public_token_directory_at(rootfd, create=False)
        if directory is None:
            return result
        location = "tokens/public/user_token.json（0600）"
        try:
            fd = os.open("user_token.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                         dir_fd=directory)
        except FileNotFoundError:
            return result
        info = _validate_private_file_fd(fd)
        if info.st_size <= 0:
            raise ValueError
        result["saved"] = True
        location = "tokens/public/auth_status.json（0600）"
        status = PublicTokenStorage(directory).load_auth_status()
        if status is not None:
            login = status.login
            if login and re.fullmatch(r"[A-Za-z0-9_]{1,25}", login):
                result["login"] = login
            result["needs_review"] = bool(status.reauthentication_required or status.persistence_pending
                                          or status.state.value == "blocked")
    except Exception:
        result["storage_error"] = True
        if rootfd is not None and directory is None:
            message, mode = inspect_tokens_parent(rootfd)
            result["repair_mode"] = mode
        else:
            message = ""
        result["storage_message"] = message or f"{location} の所有者・権限・保存状態を確認してください。"
    finally:
        for item in (fd, directory, rootfd):
            if item is not None:
                os.close(item)
    return result


class PublicControl:
    def __init__(self, root=ROOT):
        self.root = root
        self.overlay = CommentOverlay()
        self._lock = threading.Lock()
        self._thread = None
        self._lease = None
        self._loop = self._task = self._retry = None
        self._phase = "idle"
        self._message = ""
        self._code = None
        self._deadline = 0
        self._receiving = False
        self._music_state = None
        self._music_overlay_state = None
        self._music_permission = None
        self._audio_backend = None
        self._alerts = None
        self._dictionary = None
        self._alert_states = {}
        self._login = None
        self._cancel = False
        self._closing = False
        self._fenced = False

    def state(self):
        with self._lock:
            phase = self._phase
            remaining = max(0, int(self._deadline - time.monotonic()))
            view = dict(phase=phase, message=self._message, receiving=self._receiving,
                        login_live=self._login, code=self._code if remaining else None,
                        music_state=self._music_state, music_permission=self._music_permission,
                        music_overlay_state=self._music_overlay_state, alert_states=dict(self._alert_states),
                        seconds=remaining if self._code else 0, fenced=self._fenced)
            owner = self._lease is not None
        overlay = self.overlay.snapshot()
        view.update(overlay_running=overlay["running"], overlay_synchronized=overlay["synchronized"],
                    alert_history=self.overlay.alert_history())
        saved = saved_status(self.root)
        try:
            external = not owner and runtime_busy(self.root)
        except Exception:
            saved["storage_error"] = True
            saved["storage_message"] = saved["storage_message"] or "起動ロック（.avb-runtime.lock）の保存先・権限を確認してください。"
            external = False
        return {**saved, **view, "external": external}

    def audio_level(self):
        # Separate from auth status polling: never read token/disk data at meter rate.
        with self._lock:
            backend = self._audio_backend if self._phase == "running" else None
        level = backend.level_snapshot() if backend is not None else None
        return {"available": level is not None, "level": level if level is not None else 0.0}

    def apply_dictionary(self, snapshot):
        """Publish a complete validated mapping, without restarting Twitch or audio."""
        if snapshot.errors:
            return "invalid"
        with self._lock:
            if self._phase == "running" and self._dictionary is not None:
                self._dictionary.install(snapshot.entries)
                return "live"
            if self._phase != "idle" or self._lease is not None:
                return "restart"
            try:
                return "restart" if runtime_busy(self.root) else "next"
            except Exception:
                return "restart"

    def preview_dictionary(self, text):
        with self._lock:
            manager = self._dictionary if self._phase == "running" else None
        return manager.process_result(text) if manager is not None else None

    def test_alert(self, event):
        with self._lock:
            if self._phase != "running" or self._alerts is None or self._loop is None:
                raise ControlError("先に読み上げを開始してください。")
            coroutine = self._alerts.test(event)
            try:
                future = asyncio.run_coroutine_threadsafe(coroutine, self._loop)
            except RuntimeError:
                coroutine.close()
                raise ControlError("読み上げを開始し直してください。") from None
        try:
            if not future.result(timeout=2):
                raise ControlError("通知を表示できませんでした。")
        except FutureTimeout:
            future.cancel()
            raise ControlError("通知の結果を確認できません。") from None
        return True

    def repair_permissions(self, expected_mode):
        # Confirmation is checked by the Web API before arriving here.
        with self._lock:
            if self._closing or self._fenced or self._lease is not None:
                raise ControlError("別の操作が進行中です。")
            if Path.cwd() != self.root:
                raise ControlError("プロジェクト直下からWeb UIを起動してください。")
            try:
                with RuntimeLease(self.root):
                    rootfd = os.open(self.root, DIR_FLAGS)
                    try:
                        mode = narrow_tokens_parent(rootfd, expected_mode)
                    finally:
                        os.close(rootfd)
            except (RuntimeBusy, SecureStorageUnsafeError) as exc:
                raise ControlError(str(exc)) from None
            except OSError:
                raise ControlError("認証保存先の状態を確認してください。") from None
            self._message = f"tokens/ の権限を {mode:04o} に変更しました。認証を続けてください。"

    def launch(self, action):
        from core.config import public_client_id
        if action not in ("authorize", "authorize_music", "authorize_alerts", "authorize_all", "start", "disconnect"):
            raise ControlError("操作を確認してください。")
        with self._lock:
            if self._closing or self._fenced or self._lease is not None:
                raise ControlError("別の操作が進行中です。")
            if Path.cwd() != self.root:
                raise ControlError("プロジェクト直下からWeb UIを起動してください。")
            if action != "disconnect":
                public_client_id()  # missing ID must not claim an operation started
            try:
                lease = RuntimeLease(self.root)
            except RuntimeBusy as e:
                raise ControlError(str(e)) from None
            except Exception:
                raise ControlError("起動ロックの保存先を確認してください。") from None
            self._lease = lease
            self._phase = {"authorize": "authorizing", "authorize_music": "authorizing", "authorize_alerts": "authorizing", "authorize_all": "authorizing", "start": "starting", "disconnect": "disconnecting"}[action]
            self._message = ""
            self._cancel = False
            self._code = None
            self._login = None
            self._receiving = False
            self._music_state = self._music_permission = self._music_overlay_state = None
            self._alert_states = {}
            self._thread = threading.Thread(target=self._run, args=(action,), name="AVB-WebControl")
            try:
                self._thread.start()
            except BaseException:
                lease.close()
                self._lease = self._thread = None
                self._phase = "idle"
                raise

    def stop(self):
        with self._lock:
            if self._phase not in ("authorizing", "starting", "running") or self._cancel:
                return False
            self._cancel = True
            self._code = None
            self._phase = "stopping"
            if self._loop is not None and self._task is not None:
                self._loop.call_soon_threadsafe(self._cancel_task, self._task)
            return True

    def _cancel_task(self, task):
        # Only cancel the operation, never its cleanup. Callback runs on owner loop.
        with self._lock:
            if self._task is task and not task.done():
                task.cancel()

    def retry_save(self):
        with self._lock:
            if self._phase != "save_pending" or self._retry is None:
                return False
            self._loop.call_soon_threadsafe(self._retry.set)
            return True

    def _prompt(self, prompt):
        if (prompt.verification_uri != TTY_URL or not re.fullmatch(r"[A-Za-z0-9-]{1,64}",prompt.user_code)
                or prompt.expires_in <= 0):
            raise ControlError("認証案内を表示できません。")
        with self._lock:
            if self._cancel:
                return
            self._code = prompt.user_code
            self._deadline = time.monotonic() + prompt.expires_in

    async def _wait_retry(self, client):
        event = asyncio.Event()
        with self._lock:
            self._phase = "save_pending"
            self._message = "認証情報を保持しています。保存先と権限を確認して保存のみ再試行してください。"
            self._retry = event
        try:
            while not event.is_set():
                with self._lock:
                    closing = self._closing
                if closing:
                    await client.confirm_save_terminal()
                    return
                try:
                    await asyncio.wait_for(event.wait(), 1)
                except TimeoutError:
                    pass
        finally:
            with self._lock:
                self._retry = None
                self._phase = "stopping"

    async def _operation(self, action, holder):
        from core.config import load_public_config, public_client_id
        from twitch.public_chat import PublicChatClient
        if action == "start":
            from core.application import Application
            config = load_public_config()
            self.overlay.configure(config.obs_overlay)
            application = Application(config, overlay=self.overlay)
            client = application.client
            holder.append(application)
        else:
            client = PublicChatClient(None if action == "disconnect" else public_client_id(),
                                      logging.getLogger("AivisVoiceBridge.WebAuth"), None,
                                      login=action in ("authorize", "authorize_music", "authorize_alerts", "authorize_all"),
                                      authorize_music=action in ("authorize_music", "authorize_all"),
                                      authorize_alerts=action in ("authorize_alerts", "authorize_all"))
            holder.append(client)
        client.save_retry_prompt = lambda: self._wait_retry(client)
        if action in ("authorize", "authorize_music", "authorize_alerts", "authorize_all"):
            await client.prepare(on_prompt=self._prompt)
        elif action == "disconnect":
            await client.disconnect_saved_local()
        else:
            await application.start()
            from audio.persistent_output import PersistentAudioOutput
            backend = application.audio.output_backend
            with self._lock:
                if not self._cancel:
                    self._audio_backend = backend if isinstance(backend, PersistentAudioOutput) else None
                    self._alerts = application.alerts
                    self._dictionary = application.dictionary
                    self._phase = "running"
            task = asyncio.create_task(application.wait())
            try:
                while not task.done():
                    live = client.connection_snapshot()
                    status = client._manager.get_status()
                    music_permission = client.music_permission()
                    alert_states = client.alert_status()
                    music_state = application.music.state if application.music is not None else "disabled"
                    music_overlay_state = application.music.overlay_state if application.music is not None else "disabled"
                    with self._lock:
                        self._receiving = bool(live)
                        self._login = status.login
                        self._music_permission = music_permission
                        self._alert_states = alert_states
                        self._music_state = music_state
                        self._music_overlay_state = music_overlay_state
                    await asyncio.wait({task}, timeout=0.5)
                await task
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

    async def _drive(self, action):
        from core.config import TwitchConfigurationError
        from twitch.twitch_client import TwitchAuthenticationError
        holder = []
        loop = asyncio.get_running_loop()
        task = asyncio.create_task(self._operation(action, holder))
        with self._lock:
            self._loop, self._task = loop, task
            if self._cancel:
                task.cancel()
        message = ""
        try:
            await task
            message = {"authorize": "Twitch認証を確認し保存しました。",
                       "authorize_music": "Twitch認証と楽曲投稿権限を確認し保存しました。",
                       "authorize_alerts": "Twitch認証と配信イベント権限を確認し保存しました。",
                       "authorize_all": "Twitch認証・楽曲投稿・配信イベント権限を確認し保存しました。",
                       "disconnect": "このPCの新しい認証情報を解除しました。",
                       "start": "読み上げを終了しました。"}[action]
        except asyncio.CancelledError:
            message = "操作を終了しました。"
        except (TwitchConfigurationError, TwitchAuthenticationError, ControlError) as exc:
            message = str(exc)
        except Exception:
            message = "操作に失敗しました。保存先、音声設定、接続状態を確認してください。"
        finally:
            with self._lock:
                self._task = None
                self._code = None
                self._receiving = False
                self._music_permission = self._music_state = self._music_overlay_state = None
                self._audio_backend = None
                self._alerts = None
                self._dictionary = None
                self._alert_states = {}
                self._login = None
                self._phase = "stopping"
            self.overlay.end()
            if holder:
                try:
                    await holder[0].stop()
                except Exception:
                    with self._lock:
                        self._fenced = True
                    message = "停止処理が完了していません。端末の状態を確認し、Web UIを終了してください。"
            with self._lock:
                self._message = message

    def _run(self, action):
        try:
            asyncio.run(self._drive(action))
        except BaseException:
            with self._lock:
                self._fenced = True
                self._message = "内部処理が終了しました。Web UIを終了して状態を確認してください。"
        finally:
            with self._lock:
                if not self._fenced:
                    self._lease.close()
                    self._lease = None
                self._loop = self._task = self._retry = None
                self._code = None
                self._receiving = False
                self._phase = "blocked" if self._fenced else "idle"

    def prepare_quit(self):
        """Keep the Web UI available until an active operation can stop safely."""
        with self._lock:
            if self._fenced or self._phase == "save_pending":
                return "blocked"
            if self._lease is not None or self._phase != "idle":
                return "pending"
            self._closing = True
            return "ready"

    def request_shutdown(self):
        with self._lock:
            self._closing = True
        self.stop()

    def shutdown(self):
        self.request_shutdown()
        with self._lock:
            worker = self._thread
        if worker is not None:
            worker.join()
        with self._lock:
            if self._lease is not None and not self._fenced:
                self._lease.close()
                self._lease = None
