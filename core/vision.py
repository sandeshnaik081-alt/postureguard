"""Edge-CV posture detection engine using OpenCV + MediaPipe Pose (lite, ~4 FPS)."""

from __future__ import annotations

import logging
import math
import statistics
import sys
import threading
import time
from typing import Any, Callable, Optional

from config import AppConfig
from core.database import PostureDatabase
from core.state import CalibrationBaseline, FrameMetrics, PostureState, SharedState

logger = logging.getLogger(__name__)


# MediaPipe Pose landmark indices (avoids importing mediapipe at module-import time for testability)
LEFT_EAR_IDX = 7
RIGHT_EAR_IDX = 8
LEFT_SHOULDER_IDX = 11
RIGHT_SHOULDER_IDX = 12


def compute_metrics_from_landmarks(
    landmarks: list[Any],
    frame_width: int,
    frame_height: int,
    min_visibility: float = 0.55,
) -> Optional[FrameMetrics]:
    """
    Compute aspect-ratio-corrected posture metrics from MediaPipe Pose landmarks.
    Returns None when the user is not sufficiently visible (AWAY).
    """
    if not landmarks or len(landmarks) <= RIGHT_SHOULDER_IDX:
        return None

    left_shoulder = landmarks[LEFT_SHOULDER_IDX]
    right_shoulder = landmarks[RIGHT_SHOULDER_IDX]
    left_ear = landmarks[LEFT_EAR_IDX]
    right_ear = landmarks[RIGHT_EAR_IDX]

    # Both shoulders must be clearly visible
    if (
        left_shoulder.visibility < min_visibility
        or right_shoulder.visibility < min_visibility
    ):
        return None

    # Use both ears if visible; gracefully fall back to one ear if head is turned slightly
    visible_ears = [e for e in (left_ear, right_ear) if e.visibility >= min_visibility]
    if not visible_ears:
        return None

    aspect = (frame_width / frame_height) if frame_height > 0 else (4.0 / 3.0)

    # Aspect-corrected shoulder coordinates
    ls_x, ls_y = left_shoulder.x * aspect, left_shoulder.y
    rs_x, rs_y = right_shoulder.x * aspect, right_shoulder.y

    dx = rs_x - ls_x
    dy = rs_y - ls_y
    shoulder_width = math.hypot(dx, dy)
    if shoulder_width < 1e-4:
        return None

    shoulder_mid_y = (ls_y + rs_y) * 0.5
    ear_mid_y = sum(e.y for e in visible_ears) / len(visible_ears)

    # Vertical ear-to-shoulder drop normalized by shoulder width (positive = head above shoulders)
    ear_shoulder_ratio = (shoulder_mid_y - ear_mid_y) / shoulder_width

    # Deviation of shoulder line from horizontal (0..90 degrees)
    raw_angle = abs(math.degrees(math.atan2(abs(dy), max(abs(dx), 1e-6))))
    shoulder_tilt_deg = min(raw_angle, 90.0)

    avg_vis = (
        left_shoulder.visibility
        + right_shoulder.visibility
        + sum(e.visibility for e in visible_ears)
    ) / (2 + len(visible_ears))

    return FrameMetrics(
        shoulder_width=shoulder_width,
        ear_shoulder_ratio=ear_shoulder_ratio,
        shoulder_tilt_deg=shoulder_tilt_deg,
        visibility=avg_vis,
    )


def classify_posture(
    metrics: Optional[FrameMetrics],
    baseline: CalibrationBaseline,
    config: AppConfig,
) -> PostureState:
    """Classify the current frame against the calibrated upright baseline."""
    if metrics is None:
        return PostureState.AWAY

    if metrics.shoulder_width > baseline.shoulder_width * config.too_close_shoulder_ratio:
        return PostureState.TOO_CLOSE

    ear_drop_slouch = (
        metrics.ear_shoulder_ratio < baseline.ear_shoulder_ratio * config.slouch_ear_ratio_factor
    )
    tilt_slouch = (
        abs(metrics.shoulder_tilt_deg - baseline.shoulder_tilt_deg)
        > config.max_shoulder_tilt_delta_deg
    )
    if ear_drop_slouch or tilt_slouch:
        return PostureState.SLOUCH

    return PostureState.GOOD


class PostureVisionEngine:
    """Background worker capturing webcam frames and running low-FPS MediaPipe Pose."""

    def __init__(
        self,
        config: AppConfig,
        shared_state: SharedState,
        database: PostureDatabase,
        on_posture_alert: Optional[Callable[[], None]] = None,
        on_eye_break_alert: Optional[Callable[[], None]] = None,
    ) -> None:
        self.config = config
        self.state = shared_state
        self.db = database
        self.on_posture_alert = on_posture_alert
        self.on_eye_break_alert = on_eye_break_alert
        self._thread: Optional[threading.Thread] = None

        # Active episode tracking for SQLite heartbeat updates
        self._active_event_id: Optional[int] = None
        self._active_event_state: Optional[PostureState] = None
        self._active_event_start: float = 0.0
        self._last_db_flush: float = 0.0

    def start(self) -> None:
        """Start the vision processing daemon thread."""
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._run, name="CVEngineThread", daemon=True)
        self._thread.start()

    def join(self, timeout: float = 3.0) -> None:
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=timeout)

    def _open_camera(self, cv2: Any) -> Any:
        """Open the webcam using DirectShow on Windows 11 for fast startup."""
        if sys.platform == "win32":
            cap = cv2.VideoCapture(self.config.camera_index, cv2.CAP_DSHOW)
            if not cap.isOpened():
                logger.warning("CAP_DSHOW failed; retrying default OpenCV backend.")
                cap.release()
                cap = cv2.VideoCapture(self.config.camera_index)
        else:
            cap = cv2.VideoCapture(self.config.camera_index)

        if cap.isOpened():
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.config.frame_width)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.config.frame_height)
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        return cap

    def _flush_episode(self, now: float, force_new_state: Optional[PostureState] = None) -> None:
        """Persist ongoing posture episode duration and rotate rows on state change."""
        if self._active_event_id is not None:
            elapsed = max(0.0, now - self._active_event_start)
            try:
                self.db.update_event_duration(self._active_event_id, elapsed)
            except Exception as exc:
                logger.error("Failed updating SQLite event duration: %s", exc)
            self._last_db_flush = now

        if force_new_state is not None:
            try:
                self._active_event_id = self.db.log_event(force_new_state.value, 0.0)
                self._active_event_state = force_new_state
                self._active_event_start = now
                self._last_db_flush = now
            except Exception as exc:
                logger.error("Failed logging new SQLite posture event: %s", exc)
                self._active_event_id = None

    def _close_episode(self, now: float) -> None:
        """Finalize the currently open episode without starting a new one."""
        if self._active_event_id is not None:
            elapsed = max(0.0, now - self._active_event_start)
            try:
                self.db.update_event_duration(self._active_event_id, elapsed)
            except Exception as exc:
                logger.error("Failed closing SQLite event: %s", exc)
        self._active_event_id = None
        self._active_event_state = None

    def _run_calibration(self, cv2: Any, cap: Any, pose: Any) -> Optional[CalibrationBaseline]:
        """Collect ~3 seconds of upright posture samples and store median baseline."""
        logger.info("Starting %.1fs upright posture calibration...", self.config.calibration_duration_sec)
        self.state.update_calibration(calibrating=True, progress=0.0)

        samples: list[FrameMetrics] = []
        cal_start: Optional[float] = None
        overall_start = time.monotonic()

        while not self.state.stop_event.is_set():
            if self.state.is_paused():
                self.state.stop_event.wait(0.2)
                continue

            now = time.monotonic()
            ok, frame = cap.read()
            if not ok or frame is None:
                self.state.stop_event.wait(0.1)
                continue

            h, w = frame.shape[:2]
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            rgb.flags.writeable = False
            results = pose.process(rgb)

            metrics: Optional[FrameMetrics] = None
            if results.pose_landmarks:
                metrics = compute_metrics_from_landmarks(
                    results.pose_landmarks.landmark,
                    frame_width=w,
                    frame_height=h,
                    min_visibility=self.config.min_visibility,
                )

            if metrics is not None:
                if cal_start is None:
                    cal_start = now
                samples.append(metrics)
                progress = min(1.0, (now - cal_start) / self.config.calibration_duration_sec)
                self.state.update_calibration(calibrating=True, progress=progress)

                if (
                    now - cal_start >= self.config.calibration_duration_sec
                    and len(samples) >= self.config.min_calibration_samples
                ):
                    break
            elif cal_start is None:
                self.state.update_calibration(calibrating=True, progress=0.0)

            if now - overall_start >= self.config.calibration_timeout_sec and samples:
                logger.warning("Calibration timed out with %d sample(s); proceeding.", len(samples))
                break

            # Allow another recalibration request to cleanly restart timer
            if self.state.consume_recalibrate_request():
                samples.clear()
                cal_start = None
                overall_start = now

            elapsed = time.monotonic() - now
            self.state.stop_event.wait(max(0.0, self.config.calibration_interval_sec - elapsed))

        if not samples:
            return None

        baseline = CalibrationBaseline(
            shoulder_width=statistics.median(s.shoulder_width for s in samples),
            ear_shoulder_ratio=statistics.median(s.ear_shoulder_ratio for s in samples),
            shoulder_tilt_deg=statistics.median(s.shoulder_tilt_deg for s in samples),
            sample_count=len(samples),
        )
        self.state.update_calibration(calibrating=False, progress=1.0, baseline=baseline)
        logger.info("Calibration complete: %s", baseline.to_dict())
        return baseline

    def _run(self) -> None:
        try:
            import cv2
            import mediapipe as mp
        except ImportError as exc:
            msg = f"Missing CV dependency: {exc}. Run: pip install -r requirements.txt"
            logger.error(msg)
            self.state.set_camera_error(msg)
            return

        if not hasattr(mp, "solutions"):
            msg = (
                "Incompatible MediaPipe version (missing mp.solutions). "
                "Install mediapipe==0.10.21 on Python 3.10-3.12."
            )
            logger.error(msg)
            self.state.set_camera_error(msg)
            return

        cap = self._open_camera(cv2)
        if not cap.isOpened():
            msg = f"Unable to open webcam index {self.config.camera_index}. Close other camera apps and retry."
            logger.error(msg)
            self.state.set_camera_error(msg)
            return

        self.state.set_camera_error(None)
        mp_pose = mp.solutions.pose
        pose = mp_pose.Pose(
            static_image_mode=False,
            model_complexity=self.config.model_complexity,
            smooth_landmarks=True,
            enable_segmentation=False,
            min_detection_confidence=self.config.min_detection_confidence,
            min_tracking_confidence=self.config.min_tracking_confidence,
        )

        # Runtime state timers
        baseline: Optional[CalibrationBaseline] = None
        last_state: PostureState = PostureState.AWAY
        state_duration_sec = 0.0
        poor_posture_sec = 0.0
        away_duration_sec = 0.0
        screen_time_sec = 0.0
        good_streak_sec = self.db.get_current_good_streak()
        eye_break_due = False
        prev_alert_active = False
        prev_eye_break_due = False
        was_paused = False
        last_tick = time.monotonic()

        try:
            while not self.state.stop_event.is_set():
                # Handle calibration or recalibration
                if baseline is None or self.state.consume_recalibrate_request():
                    self._close_episode(time.monotonic())
                    new_baseline = self._run_calibration(cv2, cap, pose)
                    if new_baseline is not None:
                        baseline = new_baseline
                        poor_posture_sec = 0.0
                        state_duration_sec = 0.0
                        last_state = PostureState.GOOD
                        last_tick = time.monotonic()
                    elif not self.state.stop_event.is_set():
                        self.state.stop_event.wait(0.5)
                    continue

                # Idle cleanly when paused to cut CPU usage to ~0%
                if self.state.is_paused():
                    if not was_paused:
                        self._close_episode(time.monotonic())
                        was_paused = True
                    poor_posture_sec = 0.0
                    prev_alert_active = False
                    last_tick = time.monotonic()
                    self.state.stop_event.wait(0.25)
                    continue

                if was_paused:
                    was_paused = False
                    last_tick = time.monotonic()
                    self._flush_episode(last_tick, force_new_state=last_state)

                if self.state.consume_eye_break_reset_request():
                    screen_time_sec = 0.0
                    eye_break_due = False
                    prev_eye_break_due = False

                tick_start = time.monotonic()
                dt = min(max(0.0, tick_start - last_tick), 2.0)  # Clamp huge stalls (e.g. sleep/wake)
                last_tick = tick_start

                # Keep DSHOW frame fresh by reading the latest frame
                ok, frame = cap.read()
                if not ok or frame is None:
                    self.state.stop_event.wait(self.config.frame_interval_sec)
                    continue

                h, w = frame.shape[:2]
                rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                rgb.flags.writeable = False
                results = pose.process(rgb)

                metrics: Optional[FrameMetrics] = None
                if results.pose_landmarks:
                    metrics = compute_metrics_from_landmarks(
                        results.pose_landmarks.landmark,
                        frame_width=w,
                        frame_height=h,
                        min_visibility=self.config.min_visibility,
                    )

                current_state = classify_posture(metrics, baseline, self.config)

                # Update state transition & SQLite episode
                if current_state != last_state:
                    self._flush_episode(tick_start, force_new_state=current_state)
                    last_state = current_state
                    state_duration_sec = 0.0
                else:
                    state_duration_sec += dt
                    if self._active_event_id is None:
                        self._flush_episode(tick_start, force_new_state=current_state)
                    elif tick_start - self._last_db_flush >= self.config.db_heartbeat_sec:
                        self._flush_episode(tick_start)

                # Update debounce, away, screen-time, and good streak timers
                if current_state == PostureState.AWAY:
                    away_duration_sec += dt
                    poor_posture_sec = 0.0
                    if away_duration_sec >= self.config.away_reset_sec:
                        screen_time_sec = 0.0
                        eye_break_due = False
                        prev_eye_break_due = False
                else:
                    away_duration_sec = 0.0
                    screen_time_sec += dt

                    if current_state == PostureState.GOOD:
                        poor_posture_sec = 0.0
                        good_streak_sec += dt
                    else:  # SLOUCH or TOO_CLOSE
                        poor_posture_sec += dt
                        good_streak_sec = 0.0

                if screen_time_sec >= self.config.eye_break_interval_sec:
                    eye_break_due = True

                snoozed = self.state.get_snooze_remaining_sec() > 0.0
                alert_active = (
                    poor_posture_sec >= self.config.poor_posture_debounce_sec and not snoozed
                )

                # Trigger non-blocking soft chimes on transition (audio module enforces cooldown)
                if alert_active and not prev_alert_active and self.on_posture_alert:
                    self.on_posture_alert()
                prev_alert_active = alert_active

                if eye_break_due and not prev_eye_break_due and not snoozed and self.on_eye_break_alert:
                    self.on_eye_break_alert()
                prev_eye_break_due = eye_break_due and not snoozed

                self.state.update_tracking(
                    state=current_state,
                    metrics=metrics or FrameMetrics(),
                    state_duration_sec=state_duration_sec,
                    poor_posture_sec=poor_posture_sec,
                    away_duration_sec=away_duration_sec,
                    screen_time_sec=screen_time_sec,
                    good_streak_sec=good_streak_sec,
                    alert_active=alert_active,
                    eye_break_due=eye_break_due,
                )

                # Maintain ~4 FPS low-CPU cadence while responding immediately to shutdown
                loop_elapsed = time.monotonic() - tick_start
                self.state.stop_event.wait(max(0.0, self.config.frame_interval_sec - loop_elapsed))
        finally:
            self._close_episode(time.monotonic())
            try:
                pose.close()
            except Exception:
                pass
            try:
                cap.release()
            except Exception:
                pass
            logger.info("Vision engine shut down cleanly.")
