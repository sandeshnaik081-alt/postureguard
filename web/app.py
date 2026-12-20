"""Lightweight local-first Flask server for the desktop dashboard (/) and mobile indicator (/live)."""

from __future__ import annotations

import logging
import socket
import threading
from pathlib import Path
from typing import Any, Optional

from flask import Flask, jsonify, render_template, request
from werkzeug.serving import make_server

from config import AppConfig
from core.database import PostureDatabase
from core.state import SharedState

logger = logging.getLogger(__name__)


def detect_lan_ip() -> str:
    """Best-effort detection of the local Wi-Fi/Ethernet IPv4 address (no outbound traffic)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("10.255.255.255", 1))
        ip = sock.getsockname()[0]
    except OSError:
        ip = "127.0.0.1"
    finally:
        sock.close()
    return ip


def create_app(
    config: AppConfig,
    shared_state: SharedState,
    database: PostureDatabase,
) -> Flask:
    """Create and configure the Flask application with REST endpoints."""
    template_dir = Path(__file__).resolve().parent / "templates"
    app = Flask(__name__, template_folder=str(template_dir))
    app.config["JSON_SORT_KEYS"] = False

    # Silence noisy per-request Werkzeug access logs
    logging.getLogger("werkzeug").setLevel(logging.WARNING)

    @app.route("/")
    def dashboard() -> str:
        snap = shared_state.snapshot()
        stats = database.get_dashboard_stats(away_reset_sec=config.away_reset_sec)
        return render_template(
            "dashboard.html",
            app_name=config.app_name,
            initial_status=snap,
            initial_stats=stats,
        )

    @app.route("/live")
    def live_indicator() -> str:
        snap = shared_state.snapshot()
        return render_template(
            "live.html",
            app_name=config.app_name,
            default_snooze_minutes=config.default_snooze_minutes,
            initial_status=snap,
        )

    @app.route("/api/status", methods=["GET"])
    def api_status() -> Any:
        snap = shared_state.snapshot()
        score = database.get_daily_posture_score()
        snap["score_today_pct"] = score["score_pct"]
        return jsonify(snap)

    @app.route("/api/stats", methods=["GET"])
    def api_stats() -> Any:
        stats = database.get_dashboard_stats(away_reset_sec=config.away_reset_sec)
        snap = shared_state.snapshot()
        # Use the real-time live streak when currently tracking GOOD so timer stays smooth
        if not snap["paused"] and snap["state"] == "GOOD":
            stats["current_streak_sec"] = max(stats["current_streak_sec"], snap["good_streak_sec"])
        return jsonify(stats)

    @app.route("/api/snooze", methods=["POST"])
    def api_snooze() -> Any:
        payload = request.get_json(silent=True) or {}
        try:
            minutes = int(payload.get("minutes", config.default_snooze_minutes))
        except (TypeError, ValueError):
            minutes = config.default_snooze_minutes
        minutes = max(1, min(60, minutes))
        duration_sec = shared_state.snooze(minutes=minutes)
        return jsonify(
            {
                "ok": True,
                "snoozed": True,
                "minutes": minutes,
                "snooze_remaining_sec": round(duration_sec, 1),
            }
        )

    @app.route("/api/snooze/cancel", methods=["POST"])
    def api_cancel_snooze() -> Any:
        shared_state.cancel_snooze()
        return jsonify({"ok": True, "snoozed": False, "snooze_remaining_sec": 0.0})

    @app.route("/api/pause", methods=["POST"])
    def api_pause() -> Any:
        payload = request.get_json(silent=True) or {}
        if "paused" in payload:
            shared_state.set_paused(bool(payload["paused"]))
            paused = shared_state.is_paused()
        else:
            paused = shared_state.toggle_paused()
        return jsonify({"ok": True, "paused": paused})

    @app.route("/api/recalibrate", methods=["POST"])
    def api_recalibrate() -> Any:
        shared_state.set_paused(False)
        shared_state.request_recalibrate()
        return jsonify({"ok": True, "recalibrating": True})

    @app.route("/api/reset_eye_break", methods=["POST"])
    def api_reset_eye_break() -> Any:
        shared_state.request_eye_break_reset()
        return jsonify({"ok": True, "eye_break_due": False})

    @app.route("/api/thresholds", methods=["POST"])
    def api_thresholds() -> Any:
        payload = request.get_json(silent=True) or {}
        if "debounce_sec" in payload:
            try:
                sec = float(payload["debounce_sec"])
            except (TypeError, ValueError):
                sec = config.poor_posture_debounce_sec
            shared_state.set_debounce_sec(sec)
        if "eye_break_minutes" in payload:
            try:
                mins = float(payload["eye_break_minutes"])
            except (TypeError, ValueError):
                mins = config.eye_break_interval_sec / 60.0
            shared_state.set_eye_break_interval_sec(mins * 60.0)
        return jsonify(
            {
                "ok": True,
                "debounce_sec": shared_state.get_debounce_sec(),
                "eye_break_minutes": round(shared_state.get_eye_break_interval_sec() / 60.0, 1),
            }
        )

    return app


class WebServerThread:
    """Runs Flask on Werkzeug's threaded server with true graceful shutdown support."""

    def __init__(
        self,
        config: AppConfig,
        shared_state: SharedState,
        database: PostureDatabase,
    ) -> None:
        self.config = config
        self.app = create_app(config, shared_state, database)
        self._server: Optional[Any] = None
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._server = make_server(
            self.config.web_host,
            self.config.web_port,
            self.app,
            threaded=True,
        )
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name="FlaskServerThread",
            daemon=True,
        )
        self._thread.start()
        logger.info("Dashboard running at http://%s:%d", self.config.web_host, self.config.web_port)

    def stop(self) -> None:
        if self._server is not None:
            try:
                self._server.shutdown()
            except Exception as exc:
                logger.debug("Flask server shutdown warning: %s", exc)
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        logger.info("Web server stopped cleanly.")
