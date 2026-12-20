"""Non-blocking soft audio chimes using Windows `winsound` with cooldown control."""

from __future__ import annotations

import io
import logging
import math
import struct
import threading
import time
import wave
from typing import Optional

logger = logging.getLogger(__name__)

try:
    import winsound  # type: ignore[import-not-found]
except ImportError:
    winsound = None


def _synthesize_soft_chime_wav(
    frequencies: tuple[float, ...],
    note_duration_sec: float = 0.28,
    volume: float = 0.16,
    sample_rate: int = 22050,
) -> bytes:
    """
    Generate a gentle harmonic sine-wave chime in memory (zero external WAV files).
    Uses a smooth exponential decay envelope so it sounds warm, not harsh like a PC beep.
    """
    frames = bytearray()
    n_samples_note = int(sample_rate * note_duration_sec)
    gap_samples = int(sample_rate * 0.04)

    for freq in frequencies:
        for i in range(n_samples_note):
            t = i / sample_rate
            attack = min(1.0, t / 0.015)
            decay = math.exp(-3.8 * t)
            # Soft fundamental + subtle octave harmonic
            sample = math.sin(2.0 * math.pi * freq * t) + 0.25 * math.sin(4.0 * math.pi * freq * t)
            value = int(max(-1.0, min(1.0, sample * volume * attack * decay)) * 32767)
            frames.extend(struct.pack("<h", value))
        frames.extend(b"\x00\x00" * gap_samples)

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(frames))
    return buf.getvalue()


class AudioNotifier:
    """Plays non-blocking soft chimes on a background thread with per-alert cooldowns."""

    def __init__(
        self,
        enabled: bool = True,
        posture_cooldown_sec: float = 45.0,
        eye_break_cooldown_sec: float = 180.0,
    ) -> None:
        self.enabled = enabled
        self.posture_cooldown_sec = float(posture_cooldown_sec)
        self.eye_break_cooldown_sec = float(eye_break_cooldown_sec)
        self._lock = threading.Lock()
        self._last_played: dict[str, float] = {}

        # Pre-generate warm, clearly audible chimes once at startup
        self._posture_wav = _synthesize_soft_chime_wav((587.33, 440.00), note_duration_sec=0.34, volume=0.36)
        self._eye_break_wav = _synthesize_soft_chime_wav((440.00, 554.37, 659.25), note_duration_sec=0.30, volume=0.32)

    def _can_play(self, category: str, cooldown_sec: float) -> bool:
        now = time.monotonic()
        with self._lock:
            last = self._last_played.get(category, -1e9)
            if now - last < cooldown_sec:
                return False
            self._last_played[category] = now
            return True

    def _play_bytes_async(self, wav_bytes: bytes, label: str) -> None:
        def _worker() -> None:
            if winsound is None:
                logger.debug("winsound unavailable on this platform; skipped '%s' chime.", label)
                return
            try:
                # Note: On Windows, SND_MEMORY cannot be combined with SND_ASYNC.
                # Running synchronously inside this daemon thread keeps the caller non-blocking.
                winsound.PlaySound(wav_bytes, winsound.SND_MEMORY)
            except Exception as exc:
                logger.warning("Failed to play '%s' chime: %s", label, exc)

        threading.Thread(target=_worker, name=f"AudioChime-{label}", daemon=True).start()

    def play_posture_alert(self) -> None:
        """Play a gentle two-tone descending chime when poor posture exceeds debounce."""
        if not self.enabled:
            return
        if self._can_play("posture", self.posture_cooldown_sec):
            self._play_bytes_async(self._posture_wav, "posture")

    def play_eye_break_reminder(self) -> None:
        """Play a soft ascending triad when 45 minutes of continuous screen-time completes."""
        if not self.enabled:
            return
        if self._can_play("eye_break", self.eye_break_cooldown_sec):
            self._play_bytes_async(self._eye_break_wav, "eye_break")
