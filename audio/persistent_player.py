"""GUIから独立した常駐音声プレイヤー。子プロセスのみで音声を出力する。"""

import io
import json
import os
import queue
import signal
import wave
import time
import math

import numpy as np

SAMPLE_RATE = 48000
CHANNELS = 2
BLOCK_SIZE = 1024
APP_ID = "io.github.tobiishundei.AivisVoiceBridge"


def run_persistent_player(command_queue, event_queue, app_name: str, level_value):
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    PersistentPlayer(command_queue, event_queue, app_name, level_value).run()


class PersistentPlayer:
    def __init__(self, command_queue, event_queue, app_name, level_value):
        self.command_queue = command_queue
        self.event_queue = event_queue
        self.app_name = app_name
        self.level_value = level_value
        self.stream = None
        self.current_item = None
        self.current_position = 0
        self.playback_queue = queue.Queue()
        self.playback_events = queue.Queue()
        self.level = 0.0
        self.running = True

    def run(self):
        try:
            device = self._start_audio_stream()
            self.event_queue.put({"type": "ready", "device": device})
            while self.running:
                if not self.stream.active:
                    raise RuntimeError("常駐音声ストリームが停止しました。")
                self._publish_level()
                self._send_completed_events()
                try:
                    command = self.command_queue.get(timeout=0.02)
                except queue.Empty:
                    continue
                if command.get("type") == "play":
                    self._handle_play_command(command)
                elif command.get("type") == "stop":
                    self.running = False
        except Exception as exc:
            self.event_queue.put({"type": "error", "message": str(exc)})
        finally:
            self._shutdown()

    def _start_audio_stream(self):
        # Only the audio subprocess receives these settings; set them before
        # PortAudio loads ALSA. The actual executable remains Python.
        props = json.dumps({
            "application.name": self.app_name,
            "application.id": APP_ID,
            "node.name": self.app_name,
            "node.description": self.app_name,
            "media.name": self.app_name,
        }, ensure_ascii=False, separators=(",", ":"))
        os.environ["PIPEWIRE_ALSA"] = props
        os.environ["PIPEWIRE_PROPS"] = props
        import sounddevice as sd

        self.stream = sd.OutputStream(
            samplerate=SAMPLE_RATE, channels=CHANNELS, dtype="float32",
            blocksize=BLOCK_SIZE, callback=self._audio_callback,
        )
        self.stream.start()
        return sd.query_devices(kind="output")["name"]

    def _publish_level(self):
        # Never take an interprocess lock in the real-time audio callback.
        # A busy or abandoned shared lock must not block playback or shutdown.
        lock = self.level_value.get_lock()
        if lock.acquire(False):
            try:
                self.level_value.value = self.level
            finally:
                lock.release()

    def _handle_play_command(self, command):
        item_id = command["id"]
        try:
            samples = self._decode_wav(command["wav"])
        except Exception as exc:
            self.event_queue.put({"type": "playback_error", "id": item_id,
                                  "message": str(exc)})
            return
        self.playback_queue.put({"id": item_id, "samples": samples})

    def _send_completed_events(self):
        while True:
            try:
                event = self.playback_events.get_nowait()
            except queue.Empty:
                break
            self.event_queue.put(event)

    def _audio_callback(
        self,
        outdata,
        frames,
        time_info,
        status,
    ):
        """
        PortAudioから呼び出される音声出力処理。
        """
        outdata.fill(0)

        written = 0

        while written < frames:
            if self.current_item is None:
                try:
                    self.current_item = (
                        self.playback_queue.get_nowait()
                    )
                    self.current_position = 0

                except queue.Empty:
                    break

            samples = self.current_item[
                "samples"
            ]

            remaining = (
                len(samples)
                - self.current_position
            )

            if remaining <= 0:
                self._complete_current_item(time_info, written)
                continue

            count = min(
                frames - written,
                remaining,
            )

            start = self.current_position
            end = start + count

            if start == 0:
                self.playback_events.put({"type": "started", "id": self.current_item["id"],
                                          "when": self._sample_deadline(time_info, written)})
            outdata[
                written:written + count
            ] = samples[start:end]

            written += count
            self.current_position = end

            if self.current_position >= len(
                samples
            ):
                self._complete_current_item(time_info, written)

        level = float(
            np.sqrt(
                np.mean(
                    np.square(outdata)
                )
            )
        )

        self.level = min(
            level * 5.0,
            1.0,
        )

    @staticmethod
    def _sample_deadline(time_info, offset):
        # PortAudio's DAC timestamp estimates when the block reaches the output.
        # Convert the clock delta to the shared system monotonic clock.
        try:
            delay = float(time_info.outputBufferDacTime - time_info.currentTime)
            if not math.isfinite(delay) or not 0 <= delay <= 5:
                delay = 0.0
        except (AttributeError, TypeError, ValueError):
            delay = 0.0
        return time.monotonic() + delay + offset / SAMPLE_RATE

    def _complete_current_item(self, time_info, offset):
        """
        現在の再生項目を完了状態にする。
        """
        if self.current_item is None:
            return

        self.playback_events.put({"type": "completed", "id": self.current_item["id"],
                                  "when": self._sample_deadline(time_info, offset)})

        self.current_item = None
        self.current_position = 0

    def _decode_wav(
        self,
        wav_data: bytes,
    ) -> np.ndarray:
        """
        WAVデータを48kHz・ステレオ・float32へ変換する。
        """
        with wave.open(
            io.BytesIO(wav_data),
            "rb",
        ) as wav_file:
            channels = wav_file.getnchannels()
            sample_width = (
                wav_file.getsampwidth()
            )
            sample_rate = (
                wav_file.getframerate()
            )
            frame_count = (
                wav_file.getnframes()
            )

            raw = wav_file.readframes(
                frame_count
            )

        if sample_width != 2:
            raise RuntimeError(
                "現在対応しているWAV形式は"
                "16bit PCMのみです。"
            )

        samples = np.frombuffer(
            raw,
            dtype="<i2",
        ).astype(np.float32)

        samples /= 32768.0

        if channels > 1:
            samples = samples.reshape(
                -1,
                channels,
            )
        else:
            samples = samples.reshape(
                -1,
                1,
            )

        samples = self._convert_channels(
            samples
        )

        if sample_rate != SAMPLE_RATE:
            samples = self._resample(
                samples,
                sample_rate,
                SAMPLE_RATE,
            )

        return np.ascontiguousarray(
            samples,
            dtype=np.float32,
        )

    def _convert_channels(
        self,
        samples: np.ndarray,
    ) -> np.ndarray:
        """
        音声をステレオへ変換する。
        """
        channels = samples.shape[1]

        if channels == CHANNELS:
            return samples

        if channels == 1:
            return np.repeat(
                samples,
                CHANNELS,
                axis=1,
            )

        mono = np.mean(
            samples,
            axis=1,
            keepdims=True,
        )

        return np.repeat(
            mono,
            CHANNELS,
            axis=1,
        )

    def _resample(
        self,
        samples: np.ndarray,
        source_rate: int,
        target_rate: int,
    ) -> np.ndarray:
        """
        線形補間でサンプリングレートを変換する。
        """
        source_length = len(samples)

        if source_length == 0:
            return samples

        target_length = round(
            source_length
            * target_rate
            / source_rate
        )

        source_positions = np.linspace(
            0.0,
            1.0,
            source_length,
            endpoint=False,
        )

        target_positions = np.linspace(
            0.0,
            1.0,
            target_length,
            endpoint=False,
        )

        result = np.empty(
            (
                target_length,
                CHANNELS,
            ),
            dtype=np.float32,
        )

        for channel in range(
            CHANNELS
        ):
            result[:, channel] = np.interp(
                target_positions,
                source_positions,
                samples[:, channel],
            )

        return result

    def _shutdown(self):
        self.running = False
        self.level = 0.0
        self._publish_level()
        if self.stream is not None:
            try:
                self.stream.stop()
            finally:
                self.stream.close()
                self.stream = None
