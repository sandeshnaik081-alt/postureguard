"""Thread-safe shared application state coordinating CV, Tray, Overlay, and Flask."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, asdict
from enum import Enum
from typing import Any, Optional


class PostureState(str, Enum):
    GOOD = "GOOD"
    SLOUCH = "SLOUCH"
    TOO_CLOSE = "TOO_CLOSE"
    AWAY = "AWAY"


@dataclass(frozen=True)
class CalibrationBaseline:
    shoulder_width: float
    ear_shoulder_ratio: float
    shoulder_tilt_deg: float
    sample_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "shoulder_width": round(self.shoulder_width, 4),
            "ear_shoulder_ratio": round(self.ear_shoulder_ratio, 4),
            "shoulder_tilt_deg": round(self.shoulder_tilt_deg, 2),
            "sample_count": self.sample_count,
        }


@dataclass(frozen=True)
class FrameMetrics:
    shoulder_width: float = 0.0
    ear_shoulder_ratio: float = 0.0
    shoulder_tilt_deg: float = 0.0
    visibility: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {k: round(v, 4) for k, v in asdict(self).items()}


class SharedState:
    """Thread-safe container for live posture status, timers, and control flags."""

    def __init__(
        self,
        debounce_sec: float = 15.0,
        away_reset_sec: float = 20.0,
        eye_break_interval_sec: float = 45 * 60,
        lan_url: str = "http://localhost:5000/live",
    ) -> None:
        self._lock = threading.RLock()
        self.stop_event = threading.Event()

        self._debounce_sec = debounce_sec
        self._away_reset_sec = away_reset_sec
        self._eye_break_interval_sec = eye_break_interval_sec
        self._lan_url = lan_url

        # Posture & calibration
        self._state: PostureState = PostureState.AWAY
        self._baseline: Optional[CalibrationBaseline] = None
        self._metrics: FrameMetrics = FrameMetrics()
        self._calibrating: bool = True
        self._calibration_progress: float = 0.0
        self._recalibrate_requested: bool = False
        self._camera_error: Optional[str] = None

        # Timers (seconds)
        self._state_duration_sec: float = 0.0
        self._poor_posture_sec: float = 0.0
        self._away_duration_sec: float = 0.0
        self._screen_time_sec: float = 0.0
        self._good_streak_sec: float = 0.0
        self._alert_active: bool = False
        self._eye_break_due: bool = False
        self._last_update_monotonic: float = time.monotonic()

        # Pause & Snooze controls
        self._paused: bool = False
        self._snooze_until_monotonic: Optional[float] = None
        self._reset_eye_break_requested: bool = False

    # ------------------------------------------------------------------
    # Control methods (called from Tray, Flask API, or main thread)
    # ------------------------------------------------------------------

    def set_paused(self, paused: bool) -> None:
        with self._lock:
            self._paused = bool(paused)
            if self._paused:
                self._alert_active = False

    def toggle_paused(self) -> bool:
        with self._lock:
            self._paused = not self._paused
            if self._paused:
                self._alert_active = False
            return self._paused

    def is_paused(self) -> bool:
        with self._lock:
            return self._paused

    def snooze(self, minutes: int = 5) -> float:
        """Silence posture/eye-break alerts for `minutes` while keeping tracking alive."""
        duration_sec = max(1, int(minutes)) * 60.0
        with self._lock:
            self._snooze_until_monotonic = time.monotonic() + duration_sec
            self._alert_active = False
            return duration_sec

    def cancel_snooze(self) -> None:
        with self._lock:
            self._snooze_until_monotonic = None

    def get_snooze_remaining_sec(self) -> float:
        with self._lock:
            return self._snooze_remaining_locked()

    def get_debounce_sec(self) -> float:
        with self._lock:
            return self._debounce_sec

    def set_debounce_sec(self, seconds: float) -> float:
        clamped = max(1.0, min(120.0, float(seconds)))
        with self._lock:
            self._debounce_sec = clamped
            return self._debounce_sec

    def get_eye_break_interval_sec(self) -> float:
        with self._lock:
            return self._eye_break_interval_sec

    def set_eye_break_interval_sec(self, seconds: float) -> float:
        clamped = max(60.0, min(180.0 * 60.0, float(seconds)))
        with self._lock:
            self._eye_break_interval_sec = clamped
            return self._eye_break_interval_sec

    def _snooze_remaining_locked(self) -> float:
        if self._snooze_until_monotonic is None:
            return 0.0
        remaining = self._snooze_until_monotonic - time.monotonic()
        if remaining <= 0:
            self._snooze_until_monotonic = None
            return 0.0
        return remaining

    def request_recalibrate(self) -> None:
        with self._lock:
            self._recalibrate_requested = True
            self._alert_active = False
            self._poor_posture_sec = 0.0

    def consume_recalibrate_request(self) -> bool:
        with self._lock:
            requested = self._recalibrate_requested
            self._recalibrate_requested = False
            return requested

    def request_eye_break_reset(self) -> None:
        with self._lock:
            self._reset_eye_break_requested = True
            self._eye_break_due = False
            self._screen_time_sec = 0.0

    def consume_eye_break_reset_request(self) -> bool:
        with self._lock:
            requested = self._reset_eye_break_requested
            self._reset_eye_break_requested = False
            return requested

    def set_lan_url(self, url: str) -> None:
        with self._lock:
            self._lan_url = url

    def set_camera_error(self, message: Optional[str]) -> None:
        with self._lock:
            self._camera_error = message

    def set_good_streak(self, seconds: float) -> None:
        with self._lock:
            self._good_streak_sec = max(0.0, seconds)

    def request_shutdown(self) -> None:
        self.stop_event.set()

    # ------------------------------------------------------------------
    # Vision engine updates
    # ------------------------------------------------------------------

    def update_calibration(
        self,
        calibrating: bool,
        progress: float,
        baseline: Optional[CalibrationBaseline] = None,
    ) -> None:
        with self._lock:
            self._calibrating = calibrating
            self._calibration_progress = max(0.0, min(1.0, progress))
            if baseline is not None:
                self._baseline = baseline
            if calibrating:
                self._alert_active = False
                self._poor_posture_sec = 0.0

    def update_tracking(
        self,
        state: PostureState,
        metrics: FrameMetrics,
        state_duration_sec: float,
        poor_posture_sec: float,
        away_duration_sec: float,
        screen_time_sec: float,
        good_streak_sec: float,
        alert_active: bool,
        eye_break_due: bool,
    ) -> None:
        with self._lock:
            snoozed = self._snooze_remaining_locked() > 0.0
            self._state = state
            self._metrics = metrics
            self._state_duration_sec = max(0.0, state_duration_sec)
            self._poor_posture_sec = max(0.0, poor_posture_sec)
            self._away_duration_sec = max(0.0, away_duration_sec)
            self._screen_time_sec = max(0.0, screen_time_sec)
            self._good_streak_sec = max(0.0, good_streak_sec)
            self._alert_active = bool(alert_active) and not self._paused and not snoozed
            self._eye_break_due = bool(eye_break_due) and not self._paused
            self._last_update_monotonic = time.monotonic()

    # ------------------------------------------------------------------
    # Snapshots for Tray, Overlay, and Web API
    # ------------------------------------------------------------------

    def snapshot(self) -> dict[str, Any]:
        """Return an immutable JSON-serializable snapshot of the live state."""
        with self._lock:
            snooze_remaining = self._snooze_remaining_locked()
            snoozed = snooze_remaining > 0.0
            paused = self._paused
            calibrating = self._calibrating
            state = self._state

            # Derive unified UI severity/color level
            if paused or snoozed:
                alert_level = "paused"
                status_color = "gray"
            elif self._camera_error:
                alert_level = "error"
                status_color = "gray"
            elif calibrating:
                alert_level = "calibrating"
                status_color = "amber"
            elif self._alert_active:
                alert_level = "alert"
                status_color = "red"
            elif state == PostureState.TOO_CLOSE:
                alert_level = "too_close"
                status_color = "red"
            elif state == PostureState.SLOUCH:
                alert_level = "warning"
                status_color = "amber"
            elif self._eye_break_due:
                alert_level = "eye_break"
                status_color = "cyan"
            elif state == PostureState.AWAY:
                alert_level = "away"
                status_color = "gray"
            else:
                alert_level = "good"
                status_color = "green"

            eye_remaining = max(0.0, self._eye_break_interval_sec - self._screen_time_sec)
            eye_progress = min(1.0, self._screen_time_sec / max(1.0, self._eye_break_interval_sec))

            return {
                "state": state.value,
                "alert_level": alert_level,
                "status_color": status_color,
                "alert_active": self._alert_active and not paused and not snoozed,
                "eye_break_due": self._eye_break_due and not paused and not snoozed,
                "paused": paused,
                "snoozed": snoozed,
                "snooze_remaining_sec": round(snooze_remaining, 1),
                "calibrating": calibrating,
                "calibration_progress": round(self._calibration_progress, 3),
                "camera_error": self._camera_error,
                "state_duration_sec": round(self._state_duration_sec, 1),
                "poor_posture_sec": round(self._poor_posture_sec, 1),
                "debounce_sec": self._debounce_sec,
                "away_duration_sec": round(self._away_duration_sec, 1),
                "away_reset_sec": self._away_reset_sec,
                "screen_time_sec": round(self._screen_time_sec, 1),
                "eye_break_interval_sec": self._eye_break_interval_sec,
                "eye_break_remaining_sec": round(eye_remaining, 1),
                "eye_break_progress": round(eye_progress, 4),
                "good_streak_sec": round(self._good_streak_sec, 1),
                "baseline": self._baseline.to_dict() if self._baseline else None,
                "metrics": self._metrics.to_dict(),
                "lan_url": self._lan_url,
                "seconds_since_update": round(max(0.0, time.monotonic() - self._last_update_monotonic), 1),
            }
