"""Centralized configuration for the Edge-CV Desk Posture & Screen-Time Tracker."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent


@dataclass(frozen=True)
class AppConfig:
    """Single source of truth for thresholds, FPS, timers, and runtime settings."""

    # --- Camera & Vision Loop ---
    camera_index: int = 0
    frame_width: int = 640
    frame_height: int = 480
    target_fps: float = 4.0                # Low-CPU inference rate (~4 FPS)
    calibration_fps: float = 8.0           # Slightly faster sampling during 3s startup
    min_visibility: float = 0.55           # Landmark confidence cutoff for AWAY detection
    model_complexity: int = 0              # MediaPipe Pose lightweight model (0 = lite)
    min_detection_confidence: float = 0.5
    min_tracking_confidence: float = 0.5

    # --- Startup Calibration ---
    calibration_duration_sec: float = 3.0
    calibration_timeout_sec: float = 10.0  # Wait up to 10s if user steps away at startup
    min_calibration_samples: int = 5

    # --- Posture Classification Thresholds (relative to calibrated upright baseline) ---
    too_close_shoulder_ratio: float = 1.22  # Shoulder width > +22% => TOO_CLOSE
    slouch_ear_ratio_factor: float = 0.82   # Ear-to-shoulder ratio < 82% => SLOUCH
    max_shoulder_tilt_delta_deg: float = 10.0  # Tilt delta > 10 deg => SLOUCH

    # --- Debounce, Screen-Time & Break Timers ---
    poor_posture_debounce_sec: float = 15.0  # Continuous SLOUCH/TOO_CLOSE before alert
    away_reset_sec: float = 20.0             # Continuous AWAY before screen-time resets
    eye_break_interval_sec: float = 45 * 60  # 45 minutes (20-20-20 reminder)
    default_snooze_minutes: int = 5

    # --- Alerts (Overlay & Audio) ---
    audio_enabled: bool = True
    audio_cooldown_sec: float = 45.0         # Minimum gap between posture alert chimes
    eye_break_audio_cooldown_sec: float = 180.0
    overlay_enabled: bool = True
    overlay_border_width_px: int = 26        # Soft glowing vignette thickness on screen edges
    overlay_poll_ms: int = 120               # Tkinter UI refresh cadence (ms)
    overlay_max_alpha: float = 0.62

    # --- Persistence (SQLite) ---
    db_path: Path = field(default_factory=lambda: BASE_DIR / "data" / "posture.db")
    db_heartbeat_sec: float = 10.0           # Periodically flush active episode duration
    min_event_duration_for_chart_sec: float = 2.0  # Ignore sub-2s sensor blips in hourly chart

    # --- Local Web Dashboard (Flask) ---
    web_host: str = "0.0.0.0"
    web_port: int = 5000
    app_name: str = "PostureGuard"

    @property
    def frame_interval_sec(self) -> float:
        return 1.0 / max(self.target_fps, 0.5)

    @property
    def calibration_interval_sec(self) -> float:
        return 1.0 / max(self.calibration_fps, 1.0)
