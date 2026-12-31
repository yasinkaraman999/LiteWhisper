import threading
from datetime import datetime

import numpy as np
import sounddevice as sd

import audio_cleanup
import config
import voice_activity
import wav_io

SAMPLE_RATE = 16000
CHANNELS = 1


def _write_wav(path, audio):
    with open(path, "wb") as f:
        f.write(wav_io.encode_wav(audio, SAMPLE_RATE, CHANNELS))


def _save_debug_pair(raw, cleaned):
    config.DEBUG_AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    _write_wav(config.DEBUG_AUDIO_DIR / f"{stamp}_raw.wav", raw)
    _write_wav(config.DEBUG_AUDIO_DIR / f"{stamp}_cleaned.wav", cleaned)


SILENCE_FLOOR_DB = -60.0  # quieter than this reads as no signal on the meter

# How long to wait for a stream to stop before abandoning it. Generous
# enough for a healthy driver, short enough that a wedged one cannot stall
# transcription indefinitely.
TEARDOWN_TIMEOUT_S = 3.0


def compute_level(indata):
    """Input loudness on a 0.0-1.0 dB scale for the floating meter."""
    # Loudness on a dB scale rather than raw RMS: speech sits around
    # -30 dB, so a linear meter would barely twitch while a dB one
    # swings across its whole range.
    block = indata.astype(np.float32) / 32768.0
    rms = float(np.sqrt(np.mean(block * block))) if block.size else 0.0
    db = 20.0 * np.log10(rms + 1e-9)
    return float(np.clip((db - SILENCE_FLOOR_DB) / -SILENCE_FLOOR_DB, 0.0, 1.0))


def teardown_stream(stream, timeout=TEARDOWN_TIMEOUT_S):
    """Stops and closes a PortAudio stream on a worker thread, waiting at
    most `timeout` seconds.

    macOS CoreAudio can deadlock inside AudioUnitStop when a stream backed by
    a virtual/aggregate device (Camo, BlackHole, …) is torn down while the
    HAL IO thread is busy: the stop waits on the HAL lock while the IO thread
    waits on an AudioUnit property lock, and neither returns. Called from the
    main thread that freezes the whole app mid-recording — which is exactly
    what it looked like: the microphone stayed on and nothing more happened.
    Running the teardown on a daemon thread and not waiting forever keeps the
    UI alive and lets the audio captured so far be transcribed; the stuck
    stream is abandoned. Returns True when it finished within the timeout.
    """
    done = threading.Event()

    def run():
        try:
            # abort() rather than stop(): Pa_StopStream waits for pending
            # buffers and for the HAL IO loop, which is what participates in
            # the macOS deadlock above. Everything worth keeping has already
            # been copied out of the callback by the time teardown runs.
            stream.abort(ignore_errors=True)
        except Exception:
            pass
        finally:
            try:
                stream.close()
            except Exception:
                pass
            done.set()

    threading.Thread(target=run, name="audio-teardown", daemon=True).start()
    return done.wait(timeout)


def resolve_input_device(configured):
    """Validates the configured sounddevice index before it is opened.

    The saved `input_device` is a positional index, and those indices shift
    whenever the set of attached devices changes — a USB/virtual mic being
    plugged in or removed moves everything after it. A stale index can end
    up naming an output-only device (the built-in speaker, say), and
    PortAudio then rejects the stream with "Invalid number of channels", so
    recording never starts and every entry point (hotkey, live dictation,
    chat mic) appears dead. Fall back to the system default input instead of
    failing.
    """
    if configured is None:
        return None
    if not isinstance(configured, int) or isinstance(configured, bool):
        return None
    try:
        info = sd.query_devices()[configured]
    except Exception:
        return None
    if int(info.get("max_input_channels") or 0) < 1:
        return None
    return configured


class AudioRecorder:
    def __init__(self):
        self._lock = threading.Lock()
        self._frames = []
        self._stream = None
        self._active_flag = None
        self._recording = False
        self._level = 0.0
        # Whether the most recently stopped recording contained actual
        # speech, per voice_activity.has_speech(). Callers check this before
        # sending audio off to a transcriber, so a recording that captured
        # nothing but silence never costs an API call.
        self.last_had_speech = True

    @property
    def is_recording(self):
        return self._recording

    @property
    def level(self):
        """Current input loudness, 0.0-1.0, for the recording overlay.

        A plain float read/write, which CPython makes atomic — the audio
        callback must never block on a lock.
        """
        return self._level

    def start(self):
        with self._lock:
            if self._recording:
                return

            frames = []
            # Per-stream active sentinel: if an old stream ever times out in
            # teardown_stream(), its late callbacks see active[0] == False
            # and never corrupt a subsequent recording's buffer or meter.
            active = [True]

            def callback(indata, frame_count, time_info, status):
                if not active[0]:
                    return
                frames.append(indata.copy())
                self._level = compute_level(indata)

            stream = None
            try:
                stream = sd.InputStream(
                    samplerate=SAMPLE_RATE,
                    channels=CHANNELS,
                    dtype="int16",
                    device=resolve_input_device(config.load()["input_device"]),
                    callback=callback,
                )
                stream.start()
            except Exception:
                active[0] = False
                self._recording = False
                self._level = 0.0
                if stream is not None:
                    teardown_stream(stream)
                raise

            self._frames = frames
            self._active_flag = active
            self._stream = stream
            self._level = 0.0
            self._recording = True

    def cancel(self):
        """Stop recording and throw the audio away."""
        with self._lock:
            self._recording = False
            self._level = 0.0
            if self._active_flag is not None:
                self._active_flag[0] = False
                self._active_flag = None
            stream, self._stream = self._stream, None
            if stream is not None:
                teardown_stream(stream)
            self._frames = []

    def stop(self):
        with self._lock:
            self._recording = False
            self._level = 0.0
            active, self._active_flag = self._active_flag, None
            stream, self._stream = self._stream, None
            if stream is not None:
                teardown_stream(stream)
            if active is not None:
                active[0] = False
            # Snapshot only after the stream is down: the callback keeps
            # appending until then, and reassigning earlier would route those
            # final frames into a list nothing reads.
            frames = list(self._frames)
            self._frames = []

        if not frames:
            self.last_had_speech = False
            return None

        cfg = config.load()
        raw = np.concatenate(frames, axis=0).flatten()

        self.last_had_speech = (
            voice_activity.has_speech(raw, SAMPLE_RATE) if cfg["vad_enabled"] else True
        )

        cleaned = audio_cleanup.clean(
            raw, SAMPLE_RATE, noise_reduction_strength=cfg["noise_reduction_strength"]
        )

        if cfg["debug_save_audio"]:
            _save_debug_pair(raw, cleaned)

        return wav_io.encode_wav(cleaned, SAMPLE_RATE, CHANNELS)
