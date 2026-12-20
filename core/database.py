"""Thread-safe local SQLite storage and analytics queries for posture events."""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, date
from pathlib import Path
from typing import Any, Optional


class PostureDatabase:
    """Manages `data/posture.db` with columns: id, timestamp, state, duration_seconds."""

    def __init__(self, db_path: Path | str, min_chart_duration_sec: float = 2.0) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._min_chart_duration_sec = float(min_chart_duration_sec)
        self._lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS posture_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    state TEXT NOT NULL,
                    duration_seconds REAL NOT NULL DEFAULT 0.0
                );
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_posture_events_timestamp ON posture_events(timestamp);"
            )
            conn.commit()

    def log_event(
        self,
        state: str,
        duration_seconds: float = 0.0,
        timestamp: Optional[datetime] = None,
    ) -> int:
        """Insert a new posture event row and return its integer ID."""
        ts_str = (timestamp or datetime.now()).isoformat(timespec="seconds")
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO posture_events (timestamp, state, duration_seconds)
                VALUES (?, ?, ?);
                """,
                (ts_str, str(state), max(0.0, float(duration_seconds))),
            )
            conn.commit()
            return int(cur.lastrowid)

    def update_event_duration(self, event_id: int, duration_seconds: float) -> None:
        """Update the elapsed duration of the active ongoing posture episode."""
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE posture_events SET duration_seconds = ? WHERE id = ?;",
                (max(0.0, float(duration_seconds)), int(event_id)),
            )
            conn.commit()

    def _day_bounds(self, target_date: Optional[date] = None) -> tuple[str, str]:
        d = target_date or date.today()
        start = f"{d.isoformat()}T00:00:00"
        end = f"{d.isoformat()}T23:59:59.999999"
        return start, end

    def get_daily_posture_score(self, target_date: Optional[date] = None) -> dict[str, Any]:
        """
        Compute daily posture score (%): GOOD duration / (GOOD + SLOUCH + TOO_CLOSE duration).
        Returns score percentage and total tracked active seconds.
        """
        start, end = self._day_bounds(target_date)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT state, COALESCE(SUM(duration_seconds), 0.0) AS total_sec
                FROM posture_events
                WHERE timestamp BETWEEN ? AND ?
                  AND state IN ('GOOD', 'SLOUCH', 'TOO_CLOSE')
                GROUP BY state;
                """,
                (start, end),
            ).fetchall()

        totals = {"GOOD": 0.0, "SLOUCH": 0.0, "TOO_CLOSE": 0.0}
        for row in rows:
            totals[row["state"]] = float(row["total_sec"])

        active_total = sum(totals.values())
        score = (totals["GOOD"] / active_total * 100.0) if active_total > 0 else 100.0
        return {
            "score_pct": round(score, 1),
            "good_seconds": round(totals["GOOD"], 1),
            "slouch_seconds": round(totals["SLOUCH"], 1),
            "too_close_seconds": round(totals["TOO_CLOSE"], 1),
            "active_seconds": round(active_total, 1),
        }

    def get_current_good_streak(self, target_date: Optional[date] = None) -> float:
        """
        Return the current continuous GOOD posture streak in seconds for the day.
        Walks backward from the most recent row until a non-GOOD state is reached.
        """
        start, end = self._day_bounds(target_date)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT state, duration_seconds
                FROM posture_events
                WHERE timestamp BETWEEN ? AND ?
                ORDER BY id DESC
                LIMIT 200;
                """,
                (start, end),
            ).fetchall()

        streak = 0.0
        for row in rows:
            if row["state"] == "GOOD":
                streak += float(row["duration_seconds"])
            else:
                break
        return round(streak, 1)

    def get_hourly_breakdown(self, target_date: Optional[date] = None) -> list[dict[str, Any]]:
        """
        Return a 24-hour list of SLOUCH and TOO_CLOSE event counts and durations
        for the specified day (defaults to today).
        """
        start, end = self._day_bounds(target_date)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    CAST(substr(timestamp, 12, 2) AS INTEGER) AS hour,
                    state,
                    COUNT(*) AS event_count,
                    COALESCE(SUM(duration_seconds), 0.0) AS total_sec
                FROM posture_events
                WHERE timestamp BETWEEN ? AND ?
                  AND state IN ('SLOUCH', 'TOO_CLOSE')
                  AND duration_seconds >= ?
                GROUP BY hour, state
                ORDER BY hour ASC;
                """,
                (start, end, self._min_chart_duration_sec),
            ).fetchall()

        hours = [
            {
                "hour": h,
                "label": f"{h:02d}:00",
                "slouch_count": 0,
                "too_close_count": 0,
                "slouch_seconds": 0.0,
                "too_close_seconds": 0.0,
            }
            for h in range(24)
        ]
        for row in rows:
            h = int(row["hour"])
            if 0 <= h < 24:
                if row["state"] == "SLOUCH":
                    hours[h]["slouch_count"] = int(row["event_count"])
                    hours[h]["slouch_seconds"] = round(float(row["total_sec"]), 1)
                elif row["state"] == "TOO_CLOSE":
                    hours[h]["too_close_count"] = int(row["event_count"])
                    hours[h]["too_close_seconds"] = round(float(row["total_sec"]), 1)
        return hours

    def get_screen_time_summary(
        self,
        target_date: Optional[date] = None,
        away_reset_sec: float = 20.0,
    ) -> dict[str, Any]:
        """
        Compute daily screen-time metrics from ordered events:
        - total_screen_time_sec: sum of GOOD + SLOUCH + TOO_CLOSE duration
        - breaks_taken: number of AWAY episodes lasting >= away_reset_sec after active screen time
        - longest_session_sec: longest uninterrupted stretch between qualifying AWAY breaks
        """
        start, end = self._day_bounds(target_date)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT state, duration_seconds
                FROM posture_events
                WHERE timestamp BETWEEN ? AND ?
                ORDER BY id ASC;
                """,
                (start, end),
            ).fetchall()

        total_screen_time = 0.0
        current_stretch = 0.0
        longest_stretch = 0.0
        breaks_taken = 0

        for row in rows:
            st = row["state"]
            dur = max(0.0, float(row["duration_seconds"]))
            if st in ("GOOD", "SLOUCH", "TOO_CLOSE"):
                total_screen_time += dur
                current_stretch += dur
                if current_stretch > longest_stretch:
                    longest_stretch = current_stretch
            elif st == "AWAY" and dur >= away_reset_sec:
                if current_stretch >= 5.0:
                    breaks_taken += 1
                current_stretch = 0.0

        return {
            "total_screen_time_sec": round(total_screen_time, 1),
            "longest_session_sec": round(longest_stretch, 1),
            "breaks_taken": breaks_taken,
        }

    def get_dashboard_stats(
        self,
        target_date: Optional[date] = None,
        away_reset_sec: float = 20.0,
    ) -> dict[str, Any]:
        """Convenience aggregate query for the Flask dashboard API."""
        score = self.get_daily_posture_score(target_date)
        streak = self.get_current_good_streak(target_date)
        hourly = self.get_hourly_breakdown(target_date)
        screen = self.get_screen_time_summary(target_date, away_reset_sec=away_reset_sec)
        total_slouch_events = sum(h["slouch_count"] for h in hourly)
        total_too_close_events = sum(h["too_close_count"] for h in hourly)
        return {
            "date": (target_date or date.today()).isoformat(),
            "score_pct": score["score_pct"],
            "good_seconds": score["good_seconds"],
            "slouch_seconds": score["slouch_seconds"],
            "too_close_seconds": score["too_close_seconds"],
            "active_seconds": score["active_seconds"],
            "total_screen_time_sec": screen["total_screen_time_sec"],
            "longest_session_sec": screen["longest_session_sec"],
            "breaks_taken": screen["breaks_taken"],
            "current_streak_sec": streak,
            "total_slouch_events": total_slouch_events,
            "total_too_close_events": total_too_close_events,
            "hourly": hourly,
        }
