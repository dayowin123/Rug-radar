"""SQLite storage (aiosqlite): watches, scanned pools, brief history."""
from __future__ import annotations

import time

import aiosqlite

SCHEMA = """
CREATE TABLE IF NOT EXISTS watches (
    chat_id        INTEGER NOT NULL,
    token_address  TEXT    NOT NULL,
    symbol         TEXT,
    base_liquidity REAL,
    base_price     REAL,
    created_at     INTEGER NOT NULL,
    last_alert_at  INTEGER,
    PRIMARY KEY (chat_id, token_address)
);
CREATE TABLE IF NOT EXISTS scanned_pools (
    pool_address   TEXT PRIMARY KEY,
    token_address  TEXT NOT NULL,
    symbol         TEXT,
    seen_at        INTEGER NOT NULL,
    passed_filter  INTEGER NOT NULL,
    filter_reason  TEXT,
    score          INTEGER,
    verdict        TEXT,
    reasons        TEXT,
    liquidity_usd  REAL,
    age_hours      REAL,
    briefed_at     INTEGER
);
CREATE INDEX IF NOT EXISTS idx_scanned_seen ON scanned_pools(seen_at);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
"""


class Store:
    def __init__(self, path: str):
        self.path = path
        self.conn: aiosqlite.Connection | None = None

    async def open(self) -> "Store":
        self.conn = await aiosqlite.connect(self.path)
        self.conn.row_factory = aiosqlite.Row
        await self.conn.executescript(SCHEMA)
        await self.conn.commit()
        return self

    async def close(self) -> None:
        if self.conn:
            await self.conn.close()

    # ---------------------------------------------------------------- watches
    async def add_watch(self, chat_id: int, token: str, symbol: str | None,
                        liquidity: float | None, price: float | None) -> None:
        await self.conn.execute(
            "INSERT OR REPLACE INTO watches VALUES (?,?,?,?,?,?,NULL)",
            (chat_id, token, symbol, liquidity, price, int(time.time())))
        await self.conn.commit()

    async def remove_watch(self, chat_id: int, token: str) -> bool:
        cur = await self.conn.execute(
            "DELETE FROM watches WHERE chat_id=? AND token_address=?", (chat_id, token))
        await self.conn.commit()
        return cur.rowcount > 0

    async def list_watches(self, chat_id: int | None = None) -> list[dict]:
        if chat_id is None:
            cur = await self.conn.execute("SELECT * FROM watches")
        else:
            cur = await self.conn.execute("SELECT * FROM watches WHERE chat_id=?", (chat_id,))
        return [dict(r) for r in await cur.fetchall()]

    async def count_watches(self, chat_id: int) -> int:
        cur = await self.conn.execute("SELECT COUNT(*) FROM watches WHERE chat_id=?", (chat_id,))
        return (await cur.fetchone())[0]

    async def rebase_watch(self, chat_id: int, token: str, liquidity: float | None,
                           price: float | None) -> None:
        await self.conn.execute(
            "UPDATE watches SET base_liquidity=?, base_price=?, last_alert_at=? "
            "WHERE chat_id=? AND token_address=?",
            (liquidity, price, int(time.time()), chat_id, token))
        await self.conn.commit()

    # ------------------------------------------------------------------ scans
    async def seen_pools(self, pool_addresses: list[str]) -> set[str]:
        if not pool_addresses:
            return set()
        q = ",".join("?" * len(pool_addresses))
        cur = await self.conn.execute(
            f"SELECT pool_address FROM scanned_pools WHERE pool_address IN ({q})", pool_addresses)
        return {r[0] for r in await cur.fetchall()}

    async def save_scan(self, row: dict) -> None:
        await self.conn.execute(
            """INSERT OR REPLACE INTO scanned_pools
               (pool_address, token_address, symbol, seen_at, passed_filter, filter_reason,
                score, verdict, reasons, liquidity_usd, age_hours, briefed_at)
               VALUES (:pool_address, :token_address, :symbol, :seen_at, :passed_filter,
                       :filter_reason, :score, :verdict, :reasons, :liquidity_usd, :age_hours, NULL)""",
            {"score": None, "verdict": None, "reasons": None, "age_hours": None,
             "liquidity_usd": None, "symbol": None, "filter_reason": None, **row})
        await self.conn.commit()

    async def brief_candidates(self, since_ts: int, limit: int) -> list[dict]:
        cur = await self.conn.execute(
            """SELECT * FROM scanned_pools
               WHERE seen_at >= ? AND passed_filter = 1 AND score IS NOT NULL
                 AND briefed_at IS NULL
               ORDER BY score ASC, liquidity_usd DESC LIMIT ?""", (since_ts, limit))
        return [dict(r) for r in await cur.fetchall()]

    async def mark_briefed(self, pool_addresses: list[str]) -> None:
        now = int(time.time())
        await self.conn.executemany("UPDATE scanned_pools SET briefed_at=? WHERE pool_address=?",
                                    [(now, p) for p in pool_addresses])
        await self.conn.commit()

    async def scan_stats(self, since_ts: int) -> dict:
        cur = await self.conn.execute(
            """SELECT COUNT(*), SUM(passed_filter), SUM(CASE WHEN score IS NOT NULL THEN 1 ELSE 0 END)
               FROM scanned_pools WHERE seen_at >= ?""", (since_ts,))
        seen, passed, scored = await cur.fetchone()
        return {"seen": seen or 0, "passed": passed or 0, "scored": scored or 0}
