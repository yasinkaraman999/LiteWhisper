import numpy as np
from scipy.signal import butter, filtfilt

import voice_activity

FRAME_MS = voice_activity.FRAME_MS
PADDING_MS = 150
HIGH_PASS_HZ = 80


def _to_float(audio_int16):
    return audio_int16.astype(np.float32) / 32768.0


def _to_int16(audio_float):
    return np.clip(audio_float * 32768.0, -32768, 32767).astype(np.int16)


def _high_pass(audio, sample_rate):
    nyquist = sample_rate / 2
    b, a = butter(2, HIGH_PASS_HZ / nyquist, btype="high")
    padlen = 3 * max(len(a), len(b))
    if len(audio) <= padlen:
        return audio
    return filtfilt(b, a, audio).astype(np.float32)


# Above this length, denoise in sequential in-memory slices rather than letting
# noisereduce's default chunking spin up joblib.Parallel + tempfile memmaps
# (which spawns multiprocessing.resource_tracker and relies on /var/folders).
_DENOISE_SLICE_SECONDS = 120


def _reduce_noise(audio, sample_rate, strength):
    import noisereduce

    max_samples = _DENOISE_SLICE_SECONDS * sample_rate
    if len(audio) <= max_samples:
        return noisereduce.reduce_noise(
            y=audio,
            sr=sample_rate,
            prop_decrease=strength,
            chunk_size=None,
            n_jobs=1,
        ).astype(np.float32)

    parts = []
    for start in range(0, len(audio), max_samples):
        segment = audio[start : start + max_samples]
        parts.append(
            noisereduce.reduce_noise(
                y=segment,
                sr=sample_rate,
                prop_decrease=strength,
                chunk_size=None,
                n_jobs=1,
            ).astype(np.float32)
        )
    return np.concatenate(parts)


def _trim_silence(audio, sample_rate):
    frame_len = int(sample_rate * FRAME_MS / 1000)
    if frame_len == 0 or len(audio) < frame_len:
        return audio

    n_frames = len(audio) // frame_len
    pcm = _to_int16(audio[: n_frames * frame_len])
    flags = voice_activity.frame_voiced_flags(pcm, sample_rate)
    if not flags:
        return audio

    loud = [i for i, voiced in enumerate(flags) if voiced]
    if not loud:
        return audio

    padding_frames = max(1, int(PADDING_MS / FRAME_MS))
    start_frame = max(0, loud[0] - padding_frames)
    end_frame = min(n_frames, loud[-1] + 1 + padding_frames)

    start = start_frame * frame_len
    end = min(len(audio), end_frame * frame_len)
    return audio[start:end]


def _normalize(audio):
    peak = np.abs(audio).max()
    if peak == 0:
        return audio
    return audio * (0.95 / peak)


def clean(audio_int16, sample_rate, noise_reduction_strength=0.7):
    """Cleans up recorded audio before it is sent to a transcriber.

    Applies a high-pass filter, spectral noise reduction, silence trimming
    and peak normalization. Falls back to the original untouched audio if
    any step fails or the result ends up empty, so a bad recording never
    breaks the transcription flow.

    noise_reduction_strength: 0.0 (off) to 1.0 (full noisereduce strength).
    """
    original = audio_int16
    try:
        audio = _to_float(audio_int16)
        audio = _high_pass(audio, sample_rate)

        if noise_reduction_strength <= 0:
            denoised = audio
        else:
            denoised = _reduce_noise(audio, sample_rate, noise_reduction_strength)
        if np.isnan(denoised).any() or np.isinf(denoised).any():
            # noisereduce can produce NaNs on pathological input (e.g. pure
            # digital silence, 0/0 in its spectral gate) — skip denoising
            # for this recording rather than propagate garbage samples.
            denoised = audio
        audio = denoised

        trimmed = _trim_silence(audio, sample_rate)
        if len(trimmed) > 0:
            audio = trimmed
        audio = _normalize(audio)
        return _to_int16(audio)
    except Exception:
        return original
