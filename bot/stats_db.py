import os
from pathlib import Path
import sqlite3
import threading
import time


class StatsDB:
    """Thread-safe SQLite store for per-guild play history and custom user intro clips."""

    def __init__(self, db_path: str | Path | None = None):
        resolved = db_path or os.getenv(
            "STATS_DB_PATH",
            os.path.expanduser("~/.local/share/discord-bot/stats.db"),
        )
        self.db_path = Path(resolved)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.db_path, timeout=10)

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS play_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER,
                    user_name TEXT,
                    track_title TEXT NOT NULL,
                    track_url TEXT,
                    played_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_play_history_guild
                ON play_history (guild_id)
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS user_intros (
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    clip_name TEXT NOT NULL,
                    PRIMARY KEY (guild_id, user_id)
                )
                """
            )

    def record_play(
        self,
        guild_id: int,
        user_id: int | None,
        user_name: str | None,
        track_title: str,
        track_url: str | None,
    ) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO play_history (guild_id, user_id, user_name, track_title, track_url, played_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (guild_id, user_id, user_name, track_title, track_url, time.time()),
            )

    def get_top_tracks(self, guild_id: int, limit: int = 10) -> list[tuple[str, str, int]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT track_title, COALESCE(MAX(track_url), ''), COUNT(*) AS play_count
                FROM play_history
                WHERE guild_id = ?
                GROUP BY track_title
                ORDER BY play_count DESC, MAX(played_at) DESC
                LIMIT ?
                """,
                (guild_id, limit),
            ).fetchall()
        return [(row[0], row[1], row[2]) for row in rows]

    def get_guild_stats(self, guild_id: int) -> dict:
        with self._lock, self._connect() as conn:
            totals = conn.execute(
                """
                SELECT COUNT(*), COUNT(DISTINCT track_title)
                FROM play_history
                WHERE guild_id = ?
                """,
                (guild_id,),
            ).fetchone()
            top_djs = conn.execute(
                """
                SELECT COALESCE(user_name, 'Unknown'), COUNT(*) AS req_count
                FROM play_history
                WHERE guild_id = ? AND user_name IS NOT NULL AND user_name != ''
                GROUP BY COALESCE(user_id, user_name)
                ORDER BY req_count DESC
                LIMIT 5
                """,
                (guild_id,),
            ).fetchall()
        return {
            "total_plays": totals[0] if totals else 0,
            "unique_tracks": totals[1] if totals else 0,
            "top_djs": [(row[0], row[1]) for row in top_djs],
        }

    def set_user_intro(self, guild_id: int, user_id: int, clip_name: str | None) -> None:
        with self._lock, self._connect() as conn:
            if clip_name is None:
                conn.execute(
                    "DELETE FROM user_intros WHERE guild_id = ? AND user_id = ?",
                    (guild_id, user_id),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO user_intros (guild_id, user_id, clip_name)
                    VALUES (?, ?, ?)
                    ON CONFLICT(guild_id, user_id) DO UPDATE SET clip_name = excluded.clip_name
                    """,
                    (guild_id, user_id, clip_name),
                )

    def get_user_intro(self, guild_id: int, user_id: int) -> str | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT clip_name FROM user_intros WHERE guild_id = ? AND user_id = ?",
                (guild_id, user_id),
            ).fetchone()
        return row[0] if row else None
