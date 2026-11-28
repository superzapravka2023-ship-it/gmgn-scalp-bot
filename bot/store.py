from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Any

import aiosqlite

from bot.config import Settings


class Store:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._db: aiosqlite.Connection | None = None

    async def open(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._db = await aiosqlite.connect(self.path)
        self._db.row_factory = aiosqlite.Row
        await self._db.executescript(
            """
            CREATE TABLE IF NOT EXISTS kv (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS positions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                mint TEXT NOT NULL,
                symbol TEXT,
                mode TEXT,
                status TEXT,
                entry_price REAL,
                size_sol REAL,
                remaining REAL,
                high_price REAL,
                opened_at REAL,
                closed_at REAL,
                realized_sol REAL,
                tp1_done INTEGER,
                tp2_done INTEGER,
                exit_reason TEXT,
                entry_liquidity REAL,
                dev_status TEXT
            );
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL,
                kind TEXT,
                mint TEXT,
                message TEXT
            );
            CREATE TABLE IF NOT EXISTS seen (
                mint TEXT PRIMARY KEY,
                ts REAL
            );
            """
        )
        await self._db.commit()

    async def close(self) -> None:
        if self._db:
            await self._db.close()

    @property
    def db(self) -> aiosqlite.Connection:
        if self._db is None:
            raise RuntimeError("store is closed")
        return self._db

    async def load_settings(self, settings: Settings) -> Settings:
        cursor = await self.db.execute("SELECT value FROM kv WHERE key = 'settings'")
        row = await cursor.fetchone()
        if not row:
            return settings
        saved = json.loads(row["value"])
        for key, value in saved.items():
            if hasattr(settings, key) and key not in {"telegram_token", "gmgn_api_key", "gmgn_private_key", "allowed_user_ids"}:
                setattr(settings, key, value)
        if isinstance(settings.allowed_user_ids, list):
            settings.allowed_user_ids = tuple(settings.allowed_user_ids)
        return settings

    async def save_settings(self, settings: Settings) -> None:
        payload = asdict(settings)
        for key in ("telegram_token", "gmgn_api_key", "gmgn_private_key"):
            payload.pop(key, None)
        payload["allowed_user_ids"] = list(settings.allowed_user_ids)
        await self.db.execute(
            "INSERT INTO kv(key, value) VALUES('settings', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (json.dumps(payload),),
        )
        await self.db.commit()

    async def seen(self, mint: str) -> bool:
        cursor = await self.db.execute("SELECT 1 FROM seen WHERE mint = ?", (mint,))
        return await cursor.fetchone() is not None

    async def mark_seen(self, mint: str, ts: float) -> None:
        await self.db.execute("INSERT OR IGNORE INTO seen(mint, ts) VALUES(?, ?)", (mint, ts))
        await self.db.commit()

    async def event(self, ts: float, kind: str, mint: str, message: str) -> None:
        await self.db.execute(
            "INSERT INTO events(ts, kind, mint, message) VALUES(?, ?, ?, ?)",
            (ts, kind, mint, message[:500]),
        )
        await self.db.commit()

    async def open_count(self) -> int:
        cursor = await self.db.execute("SELECT COUNT(*) AS n FROM positions WHERE status = 'open'")
        row = await cursor.fetchone()
        return int(row["n"])

    async def open_positions(self) -> list[dict[str, Any]]:
        cursor = await self.db.execute("SELECT * FROM positions WHERE status = 'open' ORDER BY id")
        return [dict(row) for row in await cursor.fetchall()]

    async def recent_closed(self, limit: int = 8) -> list[dict[str, Any]]:
        cursor = await self.db.execute(
            "SELECT * FROM positions WHERE status = 'closed' ORDER BY id DESC LIMIT ?",
            (limit,),
        )
        return [dict(row) for row in await cursor.fetchall()]

    async def insert_position(self, row: dict[str, Any]) -> int:
        columns = [
            "mint",
            "symbol",
            "mode",
            "status",
            "entry_price",
            "size_sol",
            "remaining",
            "high_price",
            "opened_at",
            "realized_sol",
            "tp1_done",
            "tp2_done",
            "entry_liquidity",
            "dev_status",
        ]
        values = [row[key] for key in columns]
        cursor = await self.db.execute(
            f"INSERT INTO positions({','.join(columns)}) VALUES({','.join('?' for _ in columns)})",
            values,
        )
        await self.db.commit()
        return int(cursor.lastrowid)

    async def update_position(self, position_id: int, **fields: Any) -> None:
        keys = list(fields)
        sql = "UPDATE positions SET " + ", ".join(f"{key} = ?" for key in keys) + " WHERE id = ?"
        await self.db.execute(sql, [*fields.values(), position_id])
        await self.db.commit()

    async def day_stats(self, day: str) -> dict[str, float]:
        cursor = await self.db.execute("SELECT value FROM kv WHERE key = ?", (f"day:{day}",))
        row = await cursor.fetchone()
        if not row:
            return {"realized_sol": 0.0, "loss_streak": 0, "trades": 0}
        return json.loads(row["value"])

    async def save_day(self, day: str, stats: dict[str, float]) -> None:
        await self.db.execute(
            "INSERT INTO kv(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (f"day:{day}", json.dumps(stats)),
        )
        await self.db.commit()
