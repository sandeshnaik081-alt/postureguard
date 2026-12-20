"""Entry point orchestrating CV engine, SQLite, Flask dashboard, tray icon, audio, and overlay."""

from __future__ import annotations

import ctypes
import logging
import signal
import sys
import threading

from config import AppConfig
from core.database import PostureDatabase
from core.state import SharedState
from core.vision import PostureVisionEngine
from ui.audio import AudioNotifier
from ui.overlay import ScreenEdgeOverlay
from ui.tray import SystemTrayController
from web.app import WebServerThread, detect_lan_ip


def _enable_windows_dpi_awareness() -> None:
    """Ensure Tkinter screen-edge overlay covers full physical pixels on 125%-200% Windows scaling."""
    if sys.platform != "win32":
        return
    try:
        # Per-Monitor DPI Aware v2 / v1
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _configure_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(threadName)s: %(message)s",
        datefmt="%H:%M:%S",
    )


def main() -> None:
    _configure_logging()
    _enable_windows_dpi_awareness()

    logger = logging.getLogger(__name__)
    config = AppConfig()

    lan_ip = detect_lan_ip()
    lan_url = f"http://{lan_ip}:{config.web_port}/live"

    shared_state = SharedState(
        debounce_sec=config.poor_posture_debounce_sec,
        away_reset_sec=config.away_reset_sec,
        eye_break_interval_sec=config.eye_break_interval_sec,
        lan_url=lan_url,
    )
    database = PostureDatabase(
        db_path=config.db_path,
        min_chart_duration_sec=config.min_event_duration_for_chart_sec,
    )
    audio = AudioNotifier(
        enabled=config.audio_enabled,
        posture_cooldown_sec=config.audio_cooldown_sec,
        eye_break_cooldown_sec=config.eye_break_audio_cooldown_sec,
    )
    vision = PostureVisionEngine(
        config=config,
        shared_state=shared_state,
        database=database,
        on_posture_alert=audio.play_posture_alert,
        on_eye_break_alert=audio.play_eye_break_reminder,
    )
    web_server = WebServerThread(
        config=config,
        shared_state=shared_state,
        database=database,
    )

    shutdown_lock = threading.Lock()
    shutdown_started = False

    def initiate_shutdown() -> None:
        nonlocal shutdown_started
        with shutdown_lock:
            if shutdown_started:
                return
            shutdown_started = True
        logger.info("Initiating graceful shutdown...")
        shared_state.request_shutdown()
        tray.stop()

    tray = SystemTrayController(
        config=config,
        shared_state=shared_state,
        on_quit=initiate_shutdown,
    )
    overlay = ScreenEdgeOverlay(config=config, shared_state=shared_state)

    # Allow Ctrl+C in terminal to shut down cleanly as well
    def _handle_signal(_sig: int, _frame: object) -> None:
        initiate_shutdown()

    signal.signal(signal.SIGINT, _handle_signal)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_signal)

    logger.info("Starting %s...", config.app_name)
    logger.info("Desktop dashboard: http://localhost:%d/", config.web_port)
    logger.info("Mobile indicator : %s", lan_url)

    try:
        web_server.start()
        vision.start()
        tray.start()

        # Tkinter overlay MUST run on the main thread on Windows 11.
        # Blocks until Quit (tray) or Ctrl+C sets `shared_state.stop_event`.
        overlay.run_mainloop()
    finally:
        initiate_shutdown()
        vision.join(timeout=4.0)
        web_server.stop()
        logger.info("%s exited cleanly.", config.app_name)


if __name__ == "__main__":
    main()
