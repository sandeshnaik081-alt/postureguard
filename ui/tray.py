"""Windows 11 system tray controller (`pystray` + `Pillow`) with dynamic status icon."""

from __future__ import annotations

import logging
import threading
import webbrowser
from typing import Any, Callable, Optional

from PIL import Image, ImageDraw

from config import AppConfig
from core.state import SharedState

logger = logging.getLogger(__name__)

# Color mapping matching user specification:
# Green = GOOD, Amber = SLOUCH/WARNING, Red = ALERT/TOO_CLOSE, Gray = AWAY/PAUSED, Cyan = EYE BREAK
TRAY_COLORS: dict[str, tuple[str, str]] = {
    "green": ("#22c55e", "#15803d"),
    "amber": ("#f59e0b", "#b45309"),
    "red": ("#ef4444", "#b91c1c"),
    "gray": ("#6b7280", "#374151"),
    "cyan": ("#06b6d4", "#0e7490"),
}


def _create_icon_image(color_key: str, size: int = 64) -> Image.Image:
    """Render a crisp, supersampled circular tray icon with subtle ring depth."""
    scale = 4
    hi = size * scale
    img = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    fill_hex, border_hex = TRAY_COLORS.get(color_key, TRAY_COLORS["gray"])
    pad = int(hi * 0.08)
    stroke = max(2, int(hi * 0.08))

    # Outer status ring
    draw.ellipse((pad, pad, hi - pad, hi - pad), fill=fill_hex, outline=border_hex, width=stroke)

    # Minimal inner posture-dot motif (head + shoulders silhouette) for instant recognition
    cx = hi // 2
    head_r = int(hi * 0.13)
    head_cy = int(hi * 0.36)
    draw.ellipse(
        (cx - head_r, head_cy - head_r, cx + head_r, head_cy + head_r),
        fill="#ffffff",
    )
    sh_w = int(hi * 0.28)
    sh_top = int(hi * 0.52)
    sh_bot = int(hi * 0.80)
    draw.pieslice(
        (cx - sh_w, sh_top, cx + sh_w, sh_bot),
        start=180,
        end=360,
        fill="#ffffff",
    )

    return img.resize((size, size), Image.Resampling.LANCZOS)


def _format_tooltip(app_name: str, snap: dict[str, Any]) -> str:
    """Format a concise tooltip (<= 127 chars for Windows NOTIFYICONDATAW limit)."""
    if snap["paused"]:
        text = f"{app_name} — Paused"
    elif snap["snoozed"]:
        mins = max(1, int(round(snap["snooze_remaining_sec"] / 60.0)))
        text = f"{app_name} — Snoozed ({mins}m left)"
    elif snap["camera_error"]:
        text = f"{app_name} — Camera Error"
    elif snap["calibrating"]:
        pct = int(snap["calibration_progress"] * 100)
        text = f"{app_name} — Calibrating ({pct}%)"
    elif snap["alert_active"]:
        text = f"{app_name} — ALERT: {snap['state'].replace('_', ' ')}"
    elif snap["eye_break_due"]:
        text = f"{app_name} — Eye break due (20-20-20)"
    else:
        rem_min = int(snap["eye_break_remaining_sec"] // 60)
        text = f"{app_name} — {snap['state'].replace('_', ' ')} | Break in {rem_min}m"
    return text[:127]


class SystemTrayController:
    """Manages the Windows system tray icon and menu on a dedicated daemon thread."""

    def __init__(
        self,
        config: AppConfig,
        shared_state: SharedState,
        on_quit: Callable[[], None],
    ) -> None:
        self.config = config
        self.state = shared_state
        self.on_quit = on_quit
        self._icon: Any = None
        self._thread: Optional[threading.Thread] = None
        self._icon_cache: dict[str, Image.Image] = {
            key: _create_icon_image(key) for key in TRAY_COLORS
        }
        self._last_color_key: str = "gray"
        self._last_title: str = ""
        self._last_paused: bool = False

    def start(self) -> None:
        """Launch `pystray` icon and status updater threads."""
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._run_tray, name="SystemTrayThread", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Stop the tray icon gracefully."""
        if self._icon is not None:
            try:
                self._icon.stop()
            except Exception as exc:
                logger.debug("Tray stop error: %s", exc)

    def _run_tray(self) -> None:
        try:
            import pystray
        except ImportError as exc:
            logger.error("pystray is required for system tray icon: %s", exc)
            return

        def status_label(_item: Any) -> str:
            snap = self.state.snapshot()
            if snap["paused"]:
                return "Status: PAUSED"
            if snap["snoozed"]:
                m = max(1, int(round(snap["snooze_remaining_sec"] / 60.0)))
                return f"Status: SNOOZED ({m}m)"
            if snap["calibrating"]:
                return f"Status: CALIBRATING ({int(snap['calibration_progress'] * 100)}%)"
            return f"Status: {snap['state'].replace('_', ' ')}"

        def pause_label(_item: Any) -> str:
            return "Resume Tracking" if self.state.is_paused() else "Pause Tracking"

        def on_toggle_pause(icon: Any, _item: Any) -> None:
            self.state.toggle_paused()
            icon.update_menu()

        def on_snooze(icon: Any, _item: Any) -> None:
            self.state.snooze(self.config.default_snooze_minutes)
            icon.update_menu()

        def on_recalibrate(_icon: Any, _item: Any) -> None:
            self.state.set_paused(False)
            self.state.request_recalibrate()

        def on_open_dashboard(_icon: Any, _item: Any) -> None:
            webbrowser.open(f"http://localhost:{self.config.web_port}/")

        def on_open_live(_icon: Any, _item: Any) -> None:
            webbrowser.open(f"http://localhost:{self.config.web_port}/live")

        def on_quit_clicked(icon: Any, _item: Any) -> None:
            self.on_quit()
            icon.stop()

        menu = pystray.Menu(
            pystray.MenuItem(status_label, None, enabled=False),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(pause_label, on_toggle_pause),
            pystray.MenuItem(f"Snooze ({self.config.default_snooze_minutes} min)", on_snooze),
            pystray.MenuItem("Recalibrate (3s)", on_recalibrate),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Open Dashboard", on_open_dashboard, default=True),
            pystray.MenuItem("Open Mobile /live View", on_open_live),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit", on_quit_clicked),
        )

        self._icon = pystray.Icon(
            name=self.config.app_name,
            icon=self._icon_cache["gray"],
            title=f"{self.config.app_name} — Starting...",
            menu=menu,
        )

        updater = threading.Thread(target=self._updater_loop, name="TrayUpdaterThread", daemon=True)
        updater.start()

        try:
            self._icon.run()
        except Exception as exc:
            logger.error("System tray crashed: %s", exc)

    def _updater_loop(self) -> None:
        while not self.state.stop_event.is_set():
            if self._icon is not None:
                snap = self.state.snapshot()
                color_key = snap["status_color"]
                title = _format_tooltip(self.config.app_name, snap)

                try:
                    if color_key != self._last_color_key:
                        self._icon.icon = self._icon_cache.get(color_key, self._icon_cache["gray"])
                        self._last_color_key = color_key
                    if title != self._last_title:
                        self._icon.title = title
                        self._last_title = title
                    if snap["paused"] != self._last_paused:
                        self._last_paused = snap["paused"]
                        self._icon.update_menu()
                except Exception as exc:
                    logger.debug("Tray update skipped: %s", exc)

            self.state.stop_event.wait(0.5)
