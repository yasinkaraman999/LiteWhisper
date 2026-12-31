"""Live dictation: types what you say, word by word, into whatever field
currently has keyboard focus, as you speak.

Neither faster-whisper nor OpenRouter's transcription endpoint streams
tokens — both take a full audio blob and hand back a full transcript. Live
typing is simulated the way tools like Superwhisper do it: repeatedly
re-transcribe the growing buffer for the utterance currently being spoken,
and keep the on-screen text in sync with each new result by backspacing the
part that changed and typing the new tail (`_apply_diff`). Once a pause is
long enough, the utterance is "committed" — one last correction pass, then
it is never touched again — and a fresh utterance starts. That bounds any
mis-correction to the last few words rather than the whole dictation.
"""

import threading
import time

import numpy as np
import sounddevice as sd
from AppKit import NSWorkspace
from Foundation import NSThread
from PyObjCTools import AppHelper
from pynput.keyboard import Controller, Key

import api_errors
import app_safety
import config
import mic_lock
import voice_activity
import wav_io
from audio_recorder import compute_level, resolve_input_device, teardown_stream
from transcriber import get_transcriber

SAMPLE_RATE = 16000
CHANNELS = 1
OWNER = "live"

POLL_INTERVAL_S = 0.2
REFRESH_INTERVAL_S = 0.9
COMMIT_SILENCE_MS = 700

# Live refreshes only ever carry one utterance, so waiting as long as a batch
# transcription does would leave nothing being typed for half a minute and
# read as a freeze. Short bounds keep the session visibly alive; a failure is
# reported (throttled) instead of silently typing nothing.
LIVE_TIMEOUT_S = (5, 15)
ERROR_NOTIFY_INTERVAL_S = 30.0
MIN_UTTERANCE_SAMPLES = int(SAMPLE_RATE * 0.3)


def _frontmost_app_id():
    """Fetch the frontmost app bundle id safely on the main thread."""
    if NSThread.isMainThread():
        app = NSWorkspace.sharedWorkspace().frontmostApplication()
        return app.bundleIdentifier() if app is not None else None

    done = threading.Event()
    result = [None]

    def fetch():
        try:
            app = NSWorkspace.sharedWorkspace().frontmostApplication()
            result[0] = app.bundleIdentifier() if app is not None else None
        except Exception:
            result[0] = None
        finally:
            done.set()

    AppHelper.callAfter(fetch)
    done.wait(timeout=0.5)
    return result[0]


def _common_prefix_len(a, b):
    n = min(len(a), len(b))
    i = 0
    while i < n and a[i] == b[i]:
        i += 1
    return i


class LiveDictation:
    def __init__(self):
        self._state_lock = threading.Lock()
        self._stream = None
        self._frames = []
        self._frames_lock = threading.Lock()
        self._active = False
        self._active_flag = None
        self._level = 0.0
        self._stop_event = threading.Event()
        self._engine_thread = None
        self._kb = Controller()
        self._transcriber = None

        self._speech_started = False
        self._last_typed = ""
        self._last_refresh_at = 0.0
        self._frontmost_app = None
        self._last_error = ""
        self._last_error_at = 0.0

    @property
    def is_active(self):
        return self._active

    @property
    def level(self):
        return self._level

    def start(self):
        """Starts a live dictation session. Returns False if the microphone
        is already in use by something else."""
        with self._state_lock:
            if self._active:
                return True
            if not mic_lock.acquire(OWNER):
                return False

            cfg = config.load()
            with self._frames_lock:
                self._frames = []
            self._speech_started = False
            self._last_typed = ""
            self._last_refresh_at = 0.0
            self._level = 0.0
            self._frontmost_app = _frontmost_app_id()
            self._stop_event.clear()

            active = [True]

            def callback(indata, frame_count, time_info, status):
                if not active[0]:
                    return
                with self._frames_lock:
                    self._frames.append(indata.copy())
                self._level = compute_level(indata)

            stream = None
            try:
                self._transcriber = get_transcriber(
                    engine=cfg["live_engine"],
                    model=cfg["live_model"],
                    local_model_size=cfg["live_local_model_size"],
                    api_key=cfg["openrouter_api_key"],
                    timeout=LIVE_TIMEOUT_S,
                )
                stream = sd.InputStream(
                    samplerate=SAMPLE_RATE,
                    channels=CHANNELS,
                    dtype="int16",
                    device=resolve_input_device(cfg["input_device"]),
                    callback=callback,
                )
                stream.start()
            except Exception:
                # A failed open must not leave the process-wide mic lock held —
                # otherwise every later recording (hotkey, live, chat) reports
                # "Microphone is busy" until the app is restarted.
                active[0] = False
                if stream is not None:
                    teardown_stream(stream)
                self._stream = None
                self._active_flag = None
                self._level = 0.0
                mic_lock.release(OWNER)
                return False

            self._stream = stream
            self._active_flag = active
            self._active = True

            self._engine_thread = threading.Thread(
                target=self._engine_loop, name="live-dictation", daemon=True
            )
            self._engine_thread.start()
            return True

    def stop(self):
        """Commits whatever is left of the current utterance, then ends the
        session."""
        with self._state_lock:
            if not self._active:
                return
            self._teardown_stream()
        try:
            self._flush_pending_utterance()
        finally:
            mic_lock.release(OWNER)

    def cancel(self):
        """Esc: drops the not-yet-committed tail of the current utterance —
        already-committed text is left exactly as typed."""
        with self._state_lock:
            if not self._active:
                return
            self._teardown_stream()
        try:
            if self._last_typed:
                self._backspace(len(self._last_typed))
                self._last_typed = ""
        finally:
            mic_lock.release(OWNER)

    # ------------------------------------------------------------- capture

    def _teardown_stream(self):
        self._active = False
        self._level = 0.0
        self._stop_event.set()
        if self._engine_thread is not None:
            self._engine_thread.join(timeout=2.0)
            self._engine_thread = None
        active, self._active_flag = self._active_flag, None
        stream, self._stream = self._stream, None
        if stream is not None:
            teardown_stream(stream)
        if active is not None:
            active[0] = False

    def _snapshot(self):
        with self._frames_lock:
            frames = list(self._frames)
        if not frames:
            return None, 0
        return np.concatenate(frames, axis=0).flatten(), len(frames)

    def _discard_frames(self, count):
        """Drop already-processed audio chunks so long sessions never grow
        unboundedly or pay O(N^2) concatenation cost on every tick."""
        if count <= 0:
            return
        with self._frames_lock:
            del self._frames[:count]

    # --------------------------------------------------------------- loop

    def _engine_loop(self):
        while not self._stop_event.is_set():
            time.sleep(POLL_INTERVAL_S)
            try:
                self._tick()
            except Exception:
                # A single bad tick (e.g. a transient transcription error)
                # must never kill the live session — just try again next tick.
                continue

    def _tick(self):
        utterance_audio, frame_count = self._snapshot()
        if utterance_audio is None or len(utterance_audio) < MIN_UTTERANCE_SAMPLES:
            return

        flags = voice_activity.frame_voiced_flags(utterance_audio, SAMPLE_RATE)
        if not flags:
            return

        if not self._speech_started:
            if not any(flags):
                # Still nothing but lead-in silence — discard it so the
                # buffer stays small and silence never gets transcribed.
                self._discard_frames(frame_count)
                return
            self._speech_started = True
            self._frontmost_app = _frontmost_app_id()

        current_app = _frontmost_app_id()
        if current_app != self._frontmost_app:
            # Focus moved to a different app mid-utterance: keystrokes from
            # here on would land in the wrong place. Stop touching whatever
            # was already typed and start clean for wherever focus is now.
            self._reset_utterance(frame_count, current_app)
            return

        trailing_silence_frames = 0
        for voiced in reversed(flags):
            if voiced:
                break
            trailing_silence_frames += 1
        trailing_silence_ms = trailing_silence_frames * voice_activity.FRAME_MS

        now = time.monotonic()
        if now - self._last_refresh_at >= REFRESH_INTERVAL_S:
            self._last_refresh_at = now
            self._refresh(utterance_audio)

        if trailing_silence_ms >= COMMIT_SILENCE_MS:
            self._commit(frame_count, utterance_audio)

    def _report_error(self, message):
        now = time.monotonic()
        if message == self._last_error and now - self._last_error_at < ERROR_NOTIFY_INTERVAL_S:
            return
        self._last_error = message
        self._last_error_at = now
        app_safety.notify("lite-whisper", "Live dictation", message)

    def _reset_utterance(self, consumed_frames, frontmost_app):
        self._discard_frames(consumed_frames)
        self._speech_started = False
        self._last_typed = ""
        self._frontmost_app = frontmost_app

    # ------------------------------------------------------------ typing

    def _refresh(self, utterance_audio):
        wav_bytes = wav_io.encode_wav(utterance_audio, SAMPLE_RATE, CHANNELS)
        try:
            text = self._transcriber.transcribe(wav_bytes).strip()
        except Exception as e:
            # Silently returning here is what made an offline moment look
            # like live dictation had frozen: the mic stayed on, nothing was
            # typed, and there was no sign of why.
            self._report_error(api_errors.describe(e))
            return
        self._last_error = ""
        self._last_error_at = 0.0
        if not text:
            return
        self._apply_diff(self._last_typed, text)
        self._last_typed = text

    def _commit(self, consumed_frames, utterance_audio):
        self._refresh(utterance_audio)
        if self._last_typed:
            self._kb.type(" ")
        self._reset_utterance(consumed_frames, self._frontmost_app)

    def _flush_pending_utterance(self):
        utterance_audio, frame_count = self._snapshot()
        if utterance_audio is None or not self._speech_started or len(utterance_audio) == 0:
            return
        self._commit(frame_count, utterance_audio)

    def _apply_diff(self, old_text, new_text):
        prefix_len = _common_prefix_len(old_text, new_text)
        self._backspace(len(old_text) - prefix_len)
        suffix = new_text[prefix_len:]
        if suffix:
            self._kb.type(suffix)

    def _backspace(self, count):
        for _ in range(count):
            self._kb.press(Key.backspace)
            self._kb.release(Key.backspace)
