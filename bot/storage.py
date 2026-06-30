"""ギルドごとの設定(通知チャンネル等)とセッションファイルの所在を管理するモジュール。

WebClassのログインはMicrosoft SAML SSO(MFAあり)のため、ID/パスワードは保持しない。
代わりに `tools/login_helper.py` で生成したセッションファイル(Cookie情報)を
`data/sessions/<guild_id>.json` として保存し、それをWebClassClientに渡す。
"""
from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

DATA_DIR = Path(os.environ.get("DATA_DIR", Path(__file__).resolve().parent.parent / "data"))
SESSIONS_DIR = DATA_DIR / "sessions"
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


@dataclass
class GuildConfig:
    guild_id: int
    notify_channel_id: Optional[int]
    daily_notify_enabled: bool

    @property
    def session_path(self) -> Path:
        return SESSIONS_DIR / f"{self.guild_id}.json"

    @property
    def has_session(self) -> bool:
        return self.session_path.exists()


def get_guild_config(guild_id: int) -> GuildConfig:
    with closing(sqlite3.connect(DB_PATH)) as conn:
        row = conn.execute(
            "SELECT notify_channel_id, daily_notify_enabled FROM guild_config WHERE guild_id = ?",
            (guild_id,),
        ).fetchone()
    if row is None:
        return GuildConfig(guild_id, None, True)
    channel_id, daily_enabled = row
    return GuildConfig(guild_id=guild_id, notify_channel_id=channel_id, daily_notify_enabled=bool(daily_enabled))


def save_session_file(guild_id: int, content: bytes) -> Path:
    path = SESSIONS_DIR / f"{guild_id}.json"
    path.write_bytes(content)
    return path


def clear_session_file(guild_id: int) -> None:
    path = SESSIONS_DIR / f"{guild_id}.json"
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
