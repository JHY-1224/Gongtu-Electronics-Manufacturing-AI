"""Reject unmistakable non-speech and reproduction of ASR instructions."""

from __future__ import annotations

import re
import wave
from difflib import SequenceMatcher
from pathlib import Path


def audio_rejection(path: Path) -> str | None:
    """Identify silence or sustained broadband stationary noise in 16 kHz PCM.

    This deliberately requires very strong non-speech evidence. Quiet or noisy
    speech continues through ASR; this is not a general speech/speaker detector.
    """
    import numpy as np

    with wave.open(str(path), "rb") as audio:
        if (audio.getnchannels(), audio.getframerate(), audio.getsampwidth()) != (1, 16000, 2):
            raise ValueError("Expected mono 16 kHz signed PCM16")
        samples = np.frombuffer(audio.readframes(audio.getnframes()), dtype="<i2").astype(np.float64) / 32768
    if not samples.size or not np.any(samples):
        return "silence"
    frame_size, hop = 400, 160
    if len(samples) < frame_size:
        return None
    frames = np.lib.stride_tricks.sliding_window_view(samples, frame_size)[::hop]
    rms = np.sqrt(np.mean(frames ** 2, axis=1))
    active = frames[rms > max(1e-6, np.percentile(rms, 90) * 0.1)]
    if len(active) < 20:
        return None
    power = np.abs(np.fft.rfft(active * np.hanning(frame_size), n=512, axis=1)) ** 2
    power = power[:, 3:250] + 1e-12  # Ignore DC and the Nyquist edge.
    flatness = np.exp(np.log(power).mean(axis=1)) / power.mean(axis=1)
    # Natural speech contains considerably more spectral structure than
    # sustained broad-spectrum noise. Require nearly every active frame to
    # have a flat spectrum, and relatively stationary frame energy.
    active_rms = np.sqrt(np.mean(active ** 2, axis=1))
    low, high = np.percentile(active_rms, [10, 90])
    if np.mean(flatness > 0.33) >= 0.95 and low > 0 and high / low < 2:
        return "stationary_broadband_noise"
    return None


def _compact(text: str) -> str:
    return re.sub(r"[^\w\u3400-\u9fff]", "", text.casefold())


def prompt_echo(text: str, *contexts: str) -> bool:
    """Detect long literal portions of the supplied instruction or hotwords."""
    observed = _compact(text)
    if len(observed) < 40:
        return False
    for context in contexts:
        prompt = _compact(context)
        if not prompt:
            continue
        match = SequenceMatcher(None, observed, prompt, autojunk=False)
        blocks = match.get_matching_blocks()
        longest = max(block.size for block in blocks)
        shared = sum(block.size for block in blocks if block.size >= 8)
        # Short real mentions of domain vocabulary must not be rejected.
        if longest >= 60 or (longest >= 28 and shared / len(observed) >= 0.65):
            return True
    return False
