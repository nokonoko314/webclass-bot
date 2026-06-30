"""ギルドごとの設定とWebClassセッションデータの永続化を行うモジュール。

環境変数 `DATABASE_URL` が設定されていれば PostgreSQL(Supabase等)をバックエンドに使い、
未設定ならローカルのSQLite + ファイル(`data/`)を使う。
Koyebのような永続ディスクのないホスティングでは前者、
Docker/VPS/Oracle Cloudのような永続ディスクがある環境では後者を想定している。

どちらのバックエンドでも GuildConfig.session_data に
WebClassのセッション情報(`storage_state.json`相当のdict)がそのまま入る。
"""
from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()

DATA_DIR = Path(os.environ.get("DATA_DIR", Path(__file__).resolve().parent.parent / "data"))
SESSIONS_DIR = DATA_DIR / "sessions"


@dataclass
class GuildConfig:
    guild_id: int
    notify_channel_id: Optional[int]
    daily_notify_enabled: bool
    session_data: Optional[dict]

    @property
    def has_session(self) -> bool:
        return self.session_data is not None


# ---------------------------------------------------------------------------
# PostgreSQL backend (Koyeb + Supabase等、永続ディスクがない環境向け)
# ---------------------------------------------------------------------------
if DATABASE_URL:
    import psycopg2
    import psycopg2.extras

    def _connect():
        return psycopg2.connect(DATABASE_URL)

    def _init_db() -> None:
        with closing(_connect()) as conn, conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS guild_config (
                    guild_id BIGINT PRIMARY KEY,
                    notify_channel_id BIGINT,
                    daily_notify_enabled BOOLEAN DEFAULT TRUE,
                    session_data JSONB
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS notified_assignments (
                    guild_id BIGINT,
                    assignment_key TEXT,
                    PRIMARY KEY (guild_id, assignment_key)
                )
                """
            )
            conn.commit()

    _init_db()

    def get_guild_config(guild_id: int) -> GuildConfig:
        with closing(_connect()) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT notify_channel_id, daily_notify_enabled, session_data "
                "FROM guild_config WHERE guild_id = %s",
                (guild_id,),
            )
            row = cur.fetchone()
        if row is None:
            return GuildConfig(guild_id, None, True, None)
        channel_id, daily_enabled, session_data = row
        return GuildConfig(
            guild_id=guild_id,
            notify_channel_id=channel_id,
            daily_notify_enabled=bool(daily_enabled),
            session_data=session_data,
        )

    def save_session_data(guild_id: int, data: dict) -> None:
        with closing(_connect()) as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO guild_config (guild_id, session_data)
                VALUES (%s, %s)
                ON CONFLICT (guild_id) DO UPDATE SET session_data = EXCLUDED.session_data
                """,
                (guild_id, psycopg2.extras.Json(data)),
            )
            conn.commit()

    def clear_session_file(guild_id: int) -> None:
        with closing(_connect()) as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE guild_config SET session_data = NULL WHERE guild_id = %s",
                (guild_id,),
            )
            conn.commit()

    def set_notify_channel(guild_id: int, channel_id: int) -> None:
        with closing(_connect()) as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO guild_config (guild_id, notify_channel_id)
                VALUES (%s, %s)
                ON CONFLICT (guild_id) DO UPDATE SET notify_channel_id = EXCLUDED.notify_channel_id
                """,
                (guild_id, channel_id),
            )
            conn.commit()

    def set_daily_notify_enabled(guild_id: int, enabled: bool) -> None:
        with closing(_connect()) as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO guild_config (guild_id, daily_notify_enabled)
                VALUES (%s, %s)
                ON CONFLICT (guild_id) DO UPDATE SET daily_notify_enabled = EXCLUDED.daily_notify_enabled
                """,
                (guild_id, enabled),
            )
            conn.commit()

    def all_guild_ids_with_session() -> list[int]:
        with closing(_connect()) as conn, conn.cursor() as cur:
            cur.execute("SELECT guild_id FROM guild_config WHERE session_data IS NOT NULL")
            return [r[0] for r in cur.fetchall()]

    def is_assignment_notified(guild_id: int, assignment_key: str) -> bool:
        with closing(_connect()) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT 1 FROM notified_assignments WHERE guild_id = %s AND assignment_key = %s",
                (guild_id, assignment_key),
            )
            return cur.fetchone() is not None

    def mark_assignment_notified(guild_id: int, assignment_key: str) -> None:
        with closing(_connect()) as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO notified_assignments (guild_id, assignment_key) VALUES (%s, %s) "
                "ON CONFLICT DO NOTHING",
                (guild_id, assignment_key),
            )
            conn.commit()

# ---------------------------------------------------------------------------
# SQLite + ローカルファイル backend (Docker/VPS/Oracle Cloud等、永続ディスクがある環境向け)
# ---------------------------------------------------------------------------
else:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
    DB_PATH = DATA_DIR / "webclass_bot.db"

    def _init_db() -> None:
        with closing(sqlite3.connect(DB_PATH)) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS guild_config (
                    guild_id INTEGER PRIMARY KEY,
                    notify_channel_id INTEGER,
                    daily_notify_enabled INTEGER DEFAULT 1
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS notified_assignments (
                    guild_id INTEGER,
                    assignment_key TEXT,
                    PRIMARY KEY (guild_id, assignment_key)
                )
                """
            )
            conn.commit()

    _init_db()

    def _session_path(guild_id: int) -> Path:
        return SESSIONS_DIR / f"{guild_id}.json"

    def get_guild_config(guild_id: int) -> GuildConfig:
        with closing(sqlite3.connect(DB_PATH)) as conn:
            row = conn.execute(
                "SELECT notify_channel_id, daily_notify_enabled FROM guild_config WHERE guild_id = ?",
                (guild_id,),
            ).fetchone()
        channel_id, daily_enabled = row if row else (None, True)

        session_data = None
        path = _session_path(guild_id)
        if path.exists():
            try:
                session_data = json.loads(path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                session_data = None

        return GuildConfig(
            guild_id=guild_id,
            notify_channel_id=channel_id,
            daily_notify_enabled=bool(daily_enabled),
            session_data=session_data,
        )

    def save_session_data(guild_id: int, data: dict) -> None:
        _session_path(guild_id).write_text(json.dumps(data), encoding="utf-8")

    def clear_session_file(guild_id: int) -> None:
        path = _session_path(guild_id)
        if path.exists():
            path.unlink()

    def set_notify_channel(guild_id: int, channel_id: int) -> None:
        with closing(sqlite3.connect(DB_PATH)) as conn:
            conn.execute(
                """
                INSERT INTO guild_config (guild_id, notify_channel_id)
                VALUES (?, ?)
                ON CONFLICT(guild_id) DO UPDATE SET notify_channel_id = excluded.notify_channel_id
                """,
                (guild_id, channel_id),
            )
            conn.commit()

    def set_daily_notify_enabled(guild_id: int, enabled: bool) -> None:
        with closing(sqlite3.connect(DB_PATH)) as conn:
            conn.execute(
                """
                INSERT INTO guild_config (guild_id, daily_notify_enabled)
                VALUES (?, ?)
                ON CONFLICT(guild_id) DO UPDATE SET daily_notify_enabled = excluded.daily_notify_enabled
                """,
                (guild_id, int(enabled)),
            )
            conn.commit()

    def all_guild_ids_with_session() -> list[int]:
        ids = []
        for p in SESSIONS_DIR.glob("*.json"):
            try:
                ids.append(int(p.stem))
            except ValueError:
                continue
        return ids

    def is_assignment_notified(guild_id: int, assignment_key: str) -> bool:
        with closing(sqlite3.connect(DB_PATH)) as conn:
            row = conn.execute(
                "SELECT 1 FROM notified_assignments WHERE guild_id = ? AND assignment_key = ?",
                (guild_id, assignment_key),
            ).fetchone()
        return row is not None

    def mark_assignment_notified(guild_id: int, assignment_key: str) -> None:
        with closing(sqlite3.connect(DB_PATH)) as conn:
            conn.execute(
                "INSERT OR IGNORE INTO notified_assignments (guild_id, assignment_key) VALUES (?, ?)",
                (guild_id, assignment_key),
            )
            conn.commit()
