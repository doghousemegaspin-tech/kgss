"""Работа с SQLite (aiosqlite): схема, автосоздание таблиц и все запросы."""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

import aiosqlite

from config import DEFAULT_SETTINGS, TYPE_STATIC

log = logging.getLogger(__name__)


def utcnow_str() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    user_id           INTEGER PRIMARY KEY,
    username          TEXT,
    first_name        TEXT,
    is_verified       INTEGER NOT NULL DEFAULT 0,
    is_banned         INTEGER NOT NULL DEFAULT 0,
    last_link_request INTEGER NOT NULL DEFAULT 0,
    created_at        TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS admins (
    user_id  INTEGER PRIMARY KEY,
    added_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS resources (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    title        TEXT NOT NULL,
    button_text  TEXT NOT NULL,
    description  TEXT NOT NULL DEFAULT '',
    type         TEXT NOT NULL DEFAULT 'telegram_invite',
    chat_id      TEXT,
    ttl_hours    INTEGER NOT NULL DEFAULT 24,
    member_limit INTEGER NOT NULL DEFAULT 1,
    is_active    INTEGER NOT NULL DEFAULT 1,
    created_at   TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS link_pool (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    resource_id INTEGER NOT NULL REFERENCES resources(id) ON DELETE CASCADE,
    url         TEXT NOT NULL,
    is_used     INTEGER NOT NULL DEFAULT 0,
    added_at    TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(resource_id, url)
);
CREATE INDEX IF NOT EXISTS idx_pool_resource ON link_pool(resource_id, is_used);

CREATE TABLE IF NOT EXISTS issued_links (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL,
    resource_id INTEGER NOT NULL,
    link        TEXT NOT NULL,
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    expire_at   TEXT
);
CREATE INDEX IF NOT EXISTS idx_issued_user ON issued_links(user_id, resource_id);
"""

RESOURCE_FIELDS = {
    "title",
    "button_text",
    "description",
    "type",
    "chat_id",
    "ttl_hours",
    "member_limit",
    "is_active",
}


class Database:
    def __init__(self, path: str, env_admin_ids: Iterable[int] = ()) -> None:
        self.path = path
        self.env_admin_ids = set(env_admin_ids)
        self._conn: Optional[aiosqlite.Connection] = None
        self._pool_lock = asyncio.Lock()

    # ------------------------------------------------------------------ core
    async def connect(self) -> None:
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self.path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode=WAL")
        await self._conn.execute("PRAGMA foreign_keys=ON")
        await self._conn.executescript(SCHEMA)
        for key, value in DEFAULT_SETTINGS.items():
            await self._conn.execute(
                "INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)", (key, value)
            )
        await self._conn.commit()
        log.info("База данных готова: %s", self.path)

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("База данных не подключена")
        return self._conn

    async def _one(self, sql: str, params: tuple = ()) -> Optional[dict[str, Any]]:
        async with self.conn.execute(sql, params) as cur:
            row = await cur.fetchone()
        return dict(row) if row else None

    async def _all(self, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
        async with self.conn.execute(sql, params) as cur:
            rows = await cur.fetchall()
        return [dict(r) for r in rows]

    async def _run(self, sql: str, params: tuple = ()) -> tuple[int, int]:
        """Выполнить запрос с коммитом. Возвращает (lastrowid, rowcount)."""
        cur = await self.conn.execute(sql, params)
        result = (cur.lastrowid or 0, cur.rowcount)
        await cur.close()
        await self.conn.commit()
        return result

    async def _scalar(self, sql: str, params: tuple = ()) -> int:
        row = await self._one(sql, params)
        if not row:
            return 0
        value = next(iter(row.values()))
        return int(value or 0)

    # -------------------------------------------------------------- settings
    async def get_setting(self, key: str, default: str = "") -> str:
        row = await self._one("SELECT value FROM settings WHERE key=?", (key,))
        if row is None or row["value"] is None:
            return DEFAULT_SETTINGS.get(key, default)
        return str(row["value"])

    async def set_setting(self, key: str, value: str) -> None:
        await self._run(
            "INSERT INTO settings(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )

    async def get_bool(self, key: str) -> bool:
        return (await self.get_setting(key)).strip() in ("1", "true", "True", "yes", "on")

    async def toggle_bool(self, key: str) -> bool:
        new_value = not await self.get_bool(key)
        await self.set_setting(key, "1" if new_value else "0")
        return new_value

    async def get_int(self, key: str, default: int = 0) -> int:
        try:
            return int(await self.get_setting(key, str(default)))
        except ValueError:
            return default

    # ----------------------------------------------------------------- users
    async def upsert_user(
        self, user_id: int, username: Optional[str], first_name: Optional[str]
    ) -> None:
        await self._run(
            "INSERT INTO users(user_id, username, first_name) VALUES (?, ?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET "
            "username=excluded.username, first_name=excluded.first_name",
            (user_id, username, first_name),
        )

    async def get_user(self, user_id: int) -> Optional[dict[str, Any]]:
        return await self._one("SELECT * FROM users WHERE user_id=?", (user_id,))

    async def set_verified(self, user_id: int, value: bool = True) -> None:
        await self._run(
            "UPDATE users SET is_verified=? WHERE user_id=?", (1 if value else 0, user_id)
        )

    async def set_banned(self, user_id: int, banned: bool) -> None:
        await self._run("INSERT OR IGNORE INTO users(user_id) VALUES (?)", (user_id,))
        await self._run(
            "UPDATE users SET is_banned=? WHERE user_id=?", (1 if banned else 0, user_id)
        )

    async def touch_link_request(self, user_id: int) -> None:
        await self._run(
            "UPDATE users SET last_link_request=? WHERE user_id=?", (int(time.time()), user_id)
        )

    async def verified_user_ids(self) -> list[int]:
        rows = await self._all("SELECT user_id FROM users WHERE is_verified=1 AND is_banned=0")
        return [r["user_id"] for r in rows]

    async def count_users(self) -> int:
        return await self._scalar("SELECT COUNT(*) FROM users")

    async def count_verified(self) -> int:
        return await self._scalar("SELECT COUNT(*) FROM users WHERE is_verified=1")

    async def count_banned(self) -> int:
        return await self._scalar("SELECT COUNT(*) FROM users WHERE is_banned=1")

    # ---------------------------------------------------------------- admins
    async def is_admin(self, user_id: int) -> bool:
        if user_id in self.env_admin_ids:
            return True
        return await self._one("SELECT 1 FROM admins WHERE user_id=?", (user_id,)) is not None

    async def add_admin(self, user_id: int) -> None:
        await self._run("INSERT OR IGNORE INTO admins(user_id) VALUES (?)", (user_id,))

    async def remove_admin(self, user_id: int) -> bool:
        _, count = await self._run("DELETE FROM admins WHERE user_id=?", (user_id,))
        return count > 0

    async def db_admin_ids(self) -> list[int]:
        rows = await self._all("SELECT user_id FROM admins ORDER BY added_at")
        return [r["user_id"] for r in rows]

    async def all_admin_ids(self) -> list[int]:
        return sorted(self.env_admin_ids | set(await self.db_admin_ids()))

    # -------------------------------------------------------------- resources
    async def add_resource(
        self,
        title: str,
        button_text: str,
        description: str,
        rtype: str,
        chat_id: Optional[str],
        ttl_hours: int = 24,
        member_limit: int = 1,
    ) -> int:
        rid, _ = await self._run(
            "INSERT INTO resources(title, button_text, description, type, chat_id, "
            "ttl_hours, member_limit, is_active) VALUES (?, ?, ?, ?, ?, ?, ?, 1)",
            (title, button_text, description, rtype, chat_id, ttl_hours, member_limit),
        )
        return rid

    async def update_resource(self, resource_id: int, **fields: Any) -> None:
        fields = {k: v for k, v in fields.items() if k in RESOURCE_FIELDS}
        if not fields:
            return
        sets = ", ".join(f"{k}=?" for k in fields)
        await self._run(
            f"UPDATE resources SET {sets} WHERE id=?", (*fields.values(), resource_id)
        )

    async def delete_resource(self, resource_id: int) -> None:
        await self._run("DELETE FROM link_pool WHERE resource_id=?", (resource_id,))
        await self._run("DELETE FROM resources WHERE id=?", (resource_id,))

    async def get_resource(self, resource_id: int) -> Optional[dict[str, Any]]:
        return await self._one("SELECT * FROM resources WHERE id=?", (resource_id,))

    async def list_resources(self, active_only: bool = False) -> list[dict[str, Any]]:
        sql = "SELECT * FROM resources"
        if active_only:
            sql += " WHERE is_active=1"
        return await self._all(sql + " ORDER BY id")

    # ------------------------------------------------------------- link pool
    async def add_links(self, resource_id: int, urls: Iterable[str]) -> int:
        before = await self.pool_total(resource_id)
        for url in urls:
            await self.conn.execute(
                "INSERT OR IGNORE INTO link_pool(resource_id, url) VALUES (?, ?)",
                (resource_id, url),
            )
        await self.conn.commit()
        return await self.pool_total(resource_id) - before

    async def pool_total(self, resource_id: int) -> int:
        return await self._scalar(
            "SELECT COUNT(*) FROM link_pool WHERE resource_id=?", (resource_id,)
        )

    async def pool_unused(self, resource_id: int) -> int:
        return await self._scalar(
            "SELECT COUNT(*) FROM link_pool WHERE resource_id=? AND is_used=0", (resource_id,)
        )

    async def pool_page(
        self, resource_id: int, page: int, per_page: int = 8
    ) -> tuple[list[dict[str, Any]], bool]:
        rows = await self._all(
            "SELECT * FROM link_pool WHERE resource_id=? ORDER BY id LIMIT ? OFFSET ?",
            (resource_id, per_page + 1, page * per_page),
        )
        return rows[:per_page], len(rows) > per_page

    async def delete_pool_link(self, link_id: int) -> None:
        await self._run("DELETE FROM link_pool WHERE id=?", (link_id,))

    async def clear_used_links(self, resource_id: int) -> int:
        _, count = await self._run(
            "DELETE FROM link_pool WHERE resource_id=? AND is_used=1", (resource_id,)
        )
        return count

    async def take_link(
        self, resource_id: int, rtype: str, recycle: bool = True
    ) -> Optional[dict[str, Any]]:
        """Выдать ссылку из пула.

        static  — всегда первая ссылка списка (не помечается использованной);
        pool    — случайная неиспользованная; если все использованы и включён recycle,
                  пул сбрасывается и выдача идёт «по кругу».
        """
        async with self._pool_lock:
            if rtype == TYPE_STATIC:
                return await self._one(
                    "SELECT * FROM link_pool WHERE resource_id=? ORDER BY id LIMIT 1",
                    (resource_id,),
                )
            query = (
                "SELECT * FROM link_pool WHERE resource_id=? AND is_used=0 "
                "ORDER BY RANDOM() LIMIT 1"
            )
            row = await self._one(query, (resource_id,))
            if row is None and recycle and await self.pool_total(resource_id) > 0:
                await self._run("UPDATE link_pool SET is_used=0 WHERE resource_id=?", (resource_id,))
                row = await self._one(query, (resource_id,))
            if row is not None:
                await self._run("UPDATE link_pool SET is_used=1 WHERE id=?", (row["id"],))
            return row

    # ---------------------------------------------------------- issued links
    async def log_issued(
        self, user_id: int, resource_id: int, link: str, expire_at: Optional[datetime]
    ) -> None:
        await self._run(
            "INSERT INTO issued_links(user_id, resource_id, link, created_at, expire_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                user_id,
                resource_id,
                link,
                utcnow_str(),
                expire_at.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
                if expire_at
                else None,
            ),
        )

    async def last_issued(self, limit: int = 10) -> list[dict[str, Any]]:
        return await self._all(
            "SELECT i.*, COALESCE(r.title, '[удалён]') AS title, u.username AS username "
            "FROM issued_links i "
            "LEFT JOIN resources r ON r.id = i.resource_id "
            "LEFT JOIN users u ON u.user_id = i.user_id "
            "ORDER BY i.id DESC LIMIT ?",
            (limit,),
        )

    async def last_issued_for_user(
        self, user_id: int, resource_id: Optional[int] = None
    ) -> Optional[dict[str, Any]]:
        if resource_id is None:
            return await self._one(
                "SELECT * FROM issued_links WHERE user_id=? ORDER BY id DESC LIMIT 1",
                (user_id,),
            )
        return await self._one(
            "SELECT * FROM issued_links WHERE user_id=? AND resource_id=? "
            "ORDER BY id DESC LIMIT 1",
            (user_id, resource_id),
        )

    async def count_issued(self) -> int:
        return await self._scalar("SELECT COUNT(*) FROM issued_links")
