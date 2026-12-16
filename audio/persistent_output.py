"""常駐音声プレイヤーの子プロセスと音量情報を管理する。"""

import asyncio
import math
import multiprocessing
import queue
import uuid
import time

from audio.audio_output import AudioOutput
from audio.persistent_player import run_persistent_player


class PersistentAudioOutput(AudioOutput):
    START_TIMEOUT = 10.0
    STOP_TIMEOUT = 5.0

    def __init__(self, app_name: str, logger=None):
        self.app_name = app_name
        self.logger = logger
        self._context = multiprocessing.get_context("spawn")
        self._command_queue = self._event_queue = self._process = None
        self._level = None
        self._started = False
        self._output_lock = asyncio.Lock()

    def _info(self, message):
        if self.logger:
            self.logger.info(message)
        else:
            print(message)

    def level_snapshot(self):
        """Local UI only: None when unavailable, otherwise the approximate level."""
        process, level = self._process, self._level
        if not self._started or process is None or level is None:
            return None
        try:
            if not process.is_alive():
                return None
        except ValueError:
            return None
        lock = level.get_lock()
        if not lock.acquire(False):
            return None
        try:
            value = float(level.value)
            return max(0.0, min(1.0, value)) if math.isfinite(value) else None
        finally:
            lock.release()

    async def start(self):
        if self._started:
            return
        if self._process is not None:
            raise RuntimeError("以前の常駐音声プレイヤーが終了していません。")
        try:
            self._command_queue = self._context.Queue()
            self._event_queue = self._context.Queue()
            self._level = self._context.Value("d", 0.0)
            self._process = self._context.Process(
                target=run_persistent_player,
                args=(self._command_queue, self._event_queue, self.app_name, self._level),
                name="AivisVoiceBridgeAudioPlayer",
            )
            self._process.start()
            deadline = asyncio.get_running_loop().time() + self.START_TIMEOUT
            while True:
                if not self._process.is_alive():
                    raise RuntimeError("常駐音声プレイヤーが起動途中に終了しました。")
                if asyncio.get_running_loop().time() >= deadline:
                    raise RuntimeError("常駐音声プレイヤーの起動がタイムアウトしました。")
                try:
                    event = await asyncio.to_thread(self._event_queue.get, True, 0.1)
                    break
                except queue.Empty:
                    continue
            if event.get("type") == "error":
                raise RuntimeError("常駐音声プレイヤーの起動に失敗しました: " + event.get("message", ""))
            if event.get("type") != "ready":
                raise RuntimeError("常駐音声プレイヤーから不明な起動応答を受信しました。")
            self._started = True
        except BaseException:
            await self._finish_process(graceful=False)
            raise
        self._info("PersistentAudioOutput started: " + event.get("device", "unknown"))

    async def stop(self):
        if self._process is None:
            return
        self._started = False
        await self._finish_process(graceful=True)
        self._info("PersistentAudioOutput stopped")

    async def output(self, wav: bytes, *, on_started=None):
        if not self._started:
            raise RuntimeError("PersistentAudioOutput is not started")
        async with self._output_lock:
            if not self._started or self._process is None:
                raise RuntimeError("PersistentAudioOutput is not started")
            item_id = uuid.uuid4().hex
            self._command_queue.put({"type": "play", "id": item_id, "wav": wav})
            notified = False
            while True:
                if self._process is None or not self._process.is_alive():
                    raise RuntimeError("常駐音声プレイヤーが予期せず終了しました。")
                try:
                    event = await asyncio.to_thread(self._event_queue.get, True, 0.1)
                except queue.Empty:
                    continue
                ty = event.get("type")
                if event.get("id") == item_id and ty in ("started", "completed"):
                    if on_started is not None:
                        when = event.get("when")
                        if isinstance(when, (int, float)) and math.isfinite(when):
                            await asyncio.sleep(max(0.0, min(5.0, when - time.monotonic())))
                    if ty == "completed":
                        return
                    if on_started is not None and not notified:
                        notified = True
                        on_started()
                if ty == "playback_error" and event.get("id") == item_id:
                    raise RuntimeError("音声再生に失敗しました: " + event.get("message", ""))
                if ty == "error":
                    raise RuntimeError("常駐音声プレイヤーでエラーが発生しました: " + event.get("message", ""))

    async def _finish_process(self, *, graceful):
        self._started = False
        process = self._process
        if process is not None and process.pid is not None:
            if process.is_alive() and graceful:
                self._command_queue.put({"type": "stop"})
                await asyncio.to_thread(process.join, self.STOP_TIMEOUT)
            if process.is_alive():
                process.terminate()
                await asyncio.to_thread(process.join, self.STOP_TIMEOUT)
            if process.is_alive():
                process.kill()
                await asyncio.to_thread(process.join, self.STOP_TIMEOUT)
            if process.is_alive():
                # Retain the handle so a failed shutdown cannot be mistaken for success.
                raise RuntimeError("常駐音声プレイヤーを終了できませんでした。")
        # Once the child is gone, no consumer remains. Do not block forever
        # flushing queued commands (e.g. cancellation during a large WAV).
        for q in (self._command_queue, self._event_queue):
            if q is not None:
                q.cancel_join_thread()
                q.close()
        self._command_queue = self._event_queue = self._process = None
        self._level = None
