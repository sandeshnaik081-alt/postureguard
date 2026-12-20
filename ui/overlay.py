"""Lightweight click-through, transparent, always-on-top screen-edge vignette (tkinter)."""

from __future__ import annotations

import ctypes
import logging
import math
import sys
import time
from typing import Optional

from config import AppConfig
from core.state import SharedState

logger = logging.getLogger(__name__)

# Windows extended window style flags
GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080   # Hide from taskbar & Alt+Tab
WS_EX_NOACTIVATE = 0x08000000   # Never steal keyboard focus

TRANSPARENT_KEY = "#010101"

# Alert palette (RGB tuples)
PALETTE = {
    "amber": (245, 158, 11),   # SLOUCH exceeded debounce or warning
    "red": (239, 68, 68),      # TOO_CLOSE / severe sustained alert
    "cyan": (34, 211, 238),    # 45-min eye-break reminder (20-20-20)
}


def _hex(rgb: tuple[int, int, int]) -> str:
    return f"#{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}"


def _blend(fg: tuple[int, int, int], bg: tuple[int, int, int], t: float) -> str:
    """Linearly interpolate fg -> bg with t in [0, 1]."""
    r = int(fg[0] + (bg[0] - fg[0]) * t)
    g = int(fg[1] + (bg[1] - fg[1]) * t)
    b = int(fg[2] + (bg[2] - fg[2]) * t)
    return _hex((max(0, min(255, r)), max(0, min(255, g)), max(0, min(255, b))))


def _apply_windows_clickthrough(hwnd: int) -> None:
    """Configure an HWND as click-through, layered, tool-window, non-activating on Windows."""
    if sys.platform != "win32" or not hwnd:
        return
    try:
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        is_64 = sys.maxsize > 2**32
        long_ptr = ctypes.c_ssize_t if is_64 else ctypes.c_long

        get_long = user32.GetWindowLongPtrW if is_64 else user32.GetWindowLongW
        set_long = user32.SetWindowLongPtrW if is_64 else user32.SetWindowLongW
        get_long.argtypes = [wintypes.HWND, ctypes.c_int]
        get_long.restype = long_ptr
        set_long.argtypes = [wintypes.HWND, ctypes.c_int, long_ptr]
        set_long.restype = long_ptr

        ex_style = int(get_long(wintypes.HWND(hwnd), GWL_EXSTYLE))
        new_style = ex_style | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
        set_long(wintypes.HWND(hwnd), GWL_EXSTYLE, long_ptr(new_style))
    except Exception as exc:
        logger.warning("Could not apply WS_EX_TRANSPARENT click-through style: %s", exc)


class ScreenEdgeOverlay:
    """
    Runs on the main thread (required by Tkinter on Windows).
    Draws a soft, pulsing colored border around the primary screen edges without
    blocking mouse clicks or stealing keyboard focus.
    """

    def __init__(self, config: AppConfig, shared_state: SharedState) -> None:
        self.config = config
        self.state = shared_state
        self._root = None
        self._canvas = None
        self._hwnd: int = 0
        self._visible: bool = False
        self._active_color_key: Optional[str] = None
        self._width: int = 0
        self._height: int = 0

    def run_mainloop(self) -> None:
        """Create the overlay window and block on Tkinter's mainloop until shutdown."""
        if not self.config.overlay_enabled:
            self._run_headless_wait()
            return

        try:
            import tkinter as tk
        except ImportError as exc:
            logger.warning("Tkinter unavailable (%s); running without screen-edge overlay.", exc)
            self._run_headless_wait()
            return

        root = tk.Tk()
        self._root = root
        root.title("PostureGuard Overlay")
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.config(bg=TRANSPARENT_KEY)

        self._width = root.winfo_screenwidth()
        self._height = root.winfo_screenheight()
        root.geometry(f"{self._width}x{self._height}+0+0")

        if sys.platform == "win32":
            root.attributes("-transparentcolor", TRANSPARENT_KEY)
        root.attributes("-alpha", 0.0)

        canvas = tk.Canvas(
            root,
            width=self._width,
            height=self._height,
            bg=TRANSPARENT_KEY,
            highlightthickness=0,
            bd=0,
        )
        canvas.pack(fill="both", expand=True)
        self._canvas = canvas

        root.update_idletasks()
        if sys.platform == "win32":
            from ctypes import wintypes

            get_parent = ctypes.windll.user32.GetParent
            get_parent.argtypes = [wintypes.HWND]
            get_parent.restype = wintypes.HWND
            parent_hwnd = int(get_parent(wintypes.HWND(root.winfo_id())) or 0)
            self._hwnd = parent_hwnd or root.winfo_id()
            _apply_windows_clickthrough(self._hwnd)

        # Start hidden so zero compositor work happens while posture is GOOD
        root.withdraw()
        self._visible = False

        root.after(self.config.overlay_poll_ms, self._tick)
        try:
            root.mainloop()
        finally:
            try:
                root.destroy()
            except Exception:
                pass
            logger.info("Screen-edge overlay stopped cleanly.")

    def _run_headless_wait(self) -> None:
        """Fallback main-thread wait loop when overlay is disabled or tkinter missing."""
        while not self.state.stop_event.is_set():
            self.state.stop_event.wait(0.25)

    def _draw_vignette(self, color_key: str) -> None:
        """Render concentric stepped border rings to emulate a smooth screen-edge glow."""
        if self._canvas is None:
            return
        canvas = self._canvas
        canvas.delete("all")

        base_rgb = PALETTE.get(color_key, PALETTE["amber"])
        dark_edge = (max(0, base_rgb[0] // 5), max(0, base_rgb[1] // 5), max(0, base_rgb[2] // 5))
        rings = max(6, min(14, self.config.overlay_border_width_px // 2))
        step = max(2, self.config.overlay_border_width_px // rings)

        for i in range(rings):
            inset = i * step
            # Brightest near outer bezel, fading smoothly toward interior edge
            t = (i / max(1, rings - 1)) ** 1.35
            stroke = _blend(base_rgb, dark_edge, t * 0.78)
            canvas.create_rectangle(
                inset,
                inset,
                self._width - 1 - inset,
                self._height - 1 - inset,
                outline=stroke,
                width=step + 1,
            )

    def _show(self, color_key: str) -> None:
        if self._root is None:
            return
        if self._active_color_key != color_key:
            self._draw_vignette(color_key)
            self._active_color_key = color_key
        if not self._visible:
            self._root.deiconify()
            self._root.lift()
            self._root.attributes("-topmost", True)
            if sys.platform == "win32" and self._hwnd:
                _apply_windows_clickthrough(self._hwnd)
            self._visible = True

    def _hide(self) -> None:
        if self._root is None or not self._visible:
            return
        self._root.attributes("-alpha", 0.0)
        self._root.withdraw()
        self._visible = False

    def _tick(self) -> None:
        if self._root is None:
            return
        if self.state.stop_event.is_set():
            self._hide()
            self._root.quit()
            return

        snap = self.state.snapshot()
        desired_color: Optional[str] = None

        if not snap["paused"] and not snap["snoozed"] and not snap["calibrating"]:
            if snap["alert_active"]:
                desired_color = "red" if snap["state"] == "TOO_CLOSE" else "amber"
            elif snap["eye_break_due"]:
                desired_color = "cyan"

        if desired_color is None:
            self._hide()
        else:
            self._show(desired_color)
            # Gentle sinusoidal breathing pulse
            speed = 2.6 if desired_color == "red" else (1.9 if desired_color == "amber" else 1.2)
            wave = (math.sin(time.monotonic() * speed) + 1.0) * 0.5
            max_a = self.config.overlay_max_alpha
            min_a = max_a * 0.42
            alpha = min_a + (max_a - min_a) * wave
            self._root.attributes("-alpha", round(alpha, 3))

        self._root.after(self.config.overlay_poll_ms, self._tick)
