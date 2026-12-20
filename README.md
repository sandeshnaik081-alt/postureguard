# PostureGuard — Edge-CV Desk Posture & Screen-Time Tracker

A pure-software, local-first posture & screen-time tracker powered by your standard built-in or USB webcam — zero external hardware or sensors required.

## Instant One-Click Web App (No Install)

- **Open in Browser:** https://sandeshnaik081-alt.github.io/postureguard/
- **Full-screen Live Desk Indicator:** https://sandeshnaik081-alt.github.io/postureguard/?view=live

Runs 100% locally in your browser using MediaPipe Pose Lite WebAssembly, 3s calibration, 15s debounce, 45-min eye-break timer, Web Audio soft chimes, in-tab edge vignette alerts, Chart.js hourly breakdown (`localStorage`), and a Demo Mode simulator.

## One-Click Start on Windows 11 (Full Desktop App)

> **Adds:** Windows system tray icon (`pystray`), global click-through screen-edge overlay floating over *all* apps (`tkinter`), SQLite `data/posture.db`, and local Wi-Fi phone `/live` sync.

> **Requirement:** Python **3.10, 3.11, or 3.12 (64-bit)** installed with *"Add python.exe to PATH"* checked. (MediaPipe `0.10.21` is pinned to preserve `mp.solutions.pose`.)

1. **Double-click `setup_and_run.bat`**
   - Automatically finds Python 3.10–3.12, creates `.venv`, installs dependencies (first run only), starts the tracker, and opens `http://localhost:5000/`.
   - **Sit upright for 3 seconds** right after launch while the amber tray icon calibrates your baseline.
2. **Optional — Silent one-click icon & auto-start:**
   - Double-click `install_shortcuts.bat` to place a **PostureGuard** shortcut on your Desktop (runs silently via `PostureGuard.vbs` / `pythonw.exe` with no console window) and optionally add it to Windows Startup.

## Using `/live` on Your Phone (Same Wi-Fi)

1. Copy the **Wireless Desk Indicator** URL shown at the bottom of `http://localhost:5000/` (e.g., `http://192.168.1.42:5000/live`).
2. Open it in Safari or Chrome on your phone while connected to the same Wi-Fi network.
3. Tap **Add to Home Screen** for a full-screen, wake-locked desk indicator with a working **Snooze (5 min)** button.
4. If Windows Defender Firewall blocks LAN connections, run once in an elevated PowerShell:
   ```powershell
   New-NetFirewallRule -DisplayName "PostureGuard LAN 5000" -Direction Inbound -Protocol TCP -LocalPort 5000 -Action Allow -Profile Private
   ```

## Manual Install (Alternative)

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python main.py
```

## Architecture

- `config.py` — Centralized dataclass for thresholds, FPS (~4 FPS), timers (15s debounce, 20s away reset, 45m eye break), and camera index.
- `core/vision.py` — OpenCV (`cv2.CAP_DSHOW`) + MediaPipe Pose (`model_complexity=0`) with 3s median baseline calibration.
- `core/state.py` — Thread-safe shared state coordinating CV, tray, overlay, audio, and Flask.
- `core/database.py` — Local SQLite (`data/posture.db`, WAL mode) with daily posture score, streak, and hourly breakdown queries.
- `ui/tray.py` — Dynamic `pystray` + `Pillow` system tray icon (Green/Amber/Red/Gray/Cyan) with Pause/Resume, Snooze, Recalibrate, Open Dashboard, and Quit.
- `ui/overlay.py` — Click-through, transparent, always-on-top `tkinter` screen-edge vignette (64-bit Win32 `WS_EX_TRANSPARENT`).
- `ui/audio.py` — Non-blocking soft harmonic `winsound` chimes with cooldown protection.
- `web/app.py` — Flask dashboard (`/`) with Chart.js hourly breakdown and dark-mode wireless indicator (`/live`) with graceful Werkzeug shutdown.
- `main.py` — DPI-aware orchestrator running Tkinter on the main thread with clean shutdown on tray Quit or Ctrl+C.

## Packaging as a Standalone `.exe` (Optional)

```powershell
.venv\Scripts\pip install pyinstaller
.venv\Scripts\pyinstaller --noconsole --name PostureGuard --add-data "web/templates;web/templates" --collect-all mediapipe main.py
```
