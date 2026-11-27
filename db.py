from __future__ import annotations

import asyncio
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Callable
import sqlite3

try:
    import aiosqlite
except ImportError:
    aiosqlite = None  # type: ignore

sqlite3.register_adapter(Decimal, lambda d: str(d))


def to_paise(amount: Decimal | str | int | float) -> int:
    d = amount if isinstance(amount, Decimal) else Decimal(str(amount))
    return int((d * Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def from_paise(paise: int) -> Decimal:
    return (Decimal(paise) / Decimal("100")).quantize(Decimal("0.01"))


class SingleWriterDB:
    """
    (#14) True single-writer architecture:
    - Holds ONE persistent SQLite WAL connection inside a dedicated background worker.
    - All mutations flow sequentially through a single `asyncio.Queue`.
    - Supports `aiosqlite` when installed and falls back cleanly to `sqlite3` offline.
    """

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        self._queue: asyncio.Queue[tuple[Callable[[Any], Any], asyncio.Future]] = asyncio.Queue()
        self._worker_task: asyncio.Task | None = None
        self._conn: Any = None
        self._use_aiosqlite = aiosqlite is not None

    async def start(self, schema_path: str, starting_capital: Decimal) -> None:
        schema_sql = Path(schema_path).read_text(encoding="utf-8")
        now_iso = datetime.now().astimezone().isoformat()
        cap_paise = to_paise(starting_capital)

        if self._use_aiosqlite:
            self._conn = await aiosqlite.connect(self.db_path, isolation_level=None)
            self._conn.row_factory = aiosqlite.Row
            await self._conn.execute("PRAGMA journal_mode = WAL;")
            await self._conn.execute("PRAGMA synchronous = NORMAL;")
            await self._conn.execute("PRAGMA foreign_keys = ON;")
            await self._conn.executescript(schema_sql)
            await self._conn.execute(
                """
                INSERT OR IGNORE INTO account (
                    id, starting_capital_paise, current_equity_paise, day_start_equity_paise,
                    realized_pnl_paise, total_charges_paise, consecutive_sl_count, daily_halted, updated_at
                ) VALUES (1, ?, ?, ?, 0, 0, 0, 0, ?)
                """,
                (cap_paise, cap_paise, cap_paise, now_iso),
            )
        else:
            self._conn = sqlite3.connect(self.db_path, isolation_level=None, check_same_thread=False)
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA journal_mode = WAL;")
            self._conn.execute("PRAGMA synchronous = NORMAL;")
            self._conn.execute("PRAGMA foreign_keys = ON;")
            self._conn.executescript(schema_sql)
            self._conn.execute(
                """
                INSERT OR IGNORE INTO account (
                    id, starting_capital_paise, current_equity_paise, day_start_equity_paise,
                    realized_pnl_paise, total_charges_paise, consecutive_sl_count, daily_halted, updated_at
                ) VALUES (1, ?, ?, ?, 0, 0, 0, 0, ?)
                """,
                (cap_paise, cap_paise, cap_paise, now_iso),
            )

        if self._worker_task is None or self._worker_task.done():
            self._worker_task = asyncio.create_task(self._writer_loop())

    async def stop(self) -> None:
        if self._worker_task and not self._worker_task.done():
            self._worker_task.cancel()
            try:
                await self._worker_task
            except asyncio.CancelledError:
                pass
        if self._conn is not None:
            if self._use_aiosqlite:
                await self._conn.close()
            else:
                self._conn.close()
            self._conn = None

    async def _writer_loop(self) -> None:
        while True:
            fn, fut = await self._queue.get()
            try:
                if self._use_aiosqlite:
                    await self._conn.execute("BEGIN IMMEDIATE;")
                    try:
                        res = await fn(self._conn)
                        await self._conn.execute("COMMIT;")
                    except Exception:
                        await self._conn.execute("ROLLBACK;")
                        raise
                else:
                    self._conn.execute("BEGIN IMMEDIATE;")
                    try:
                        res = await fn(self._conn)
                        self._conn.execute("COMMIT;")
                    except Exception:
                        self._conn.execute("ROLLBACK;")
                        raise
                if not fut.done():
                    fut.set_result(res)
            except Exception as exc:
                if not fut.done():
                    fut.set_exception(exc)
            finally:
                self._queue.task_done()

    async def run_tx(self, fn: Callable[[Any], Any]) -> Any:
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        await self._queue.put((fn, fut))
        return await fut


class SyncCursorAdapter:
    """Uniform async cursor interface over either aiosqlite or sqlite3 inside run_tx."""

    def __init__(self, conn: Any, is_async: bool) -> None:
        self.conn = conn
        self.is_async = is_async

    async def execute(self, sql: str, params: tuple = ()) -> Any:
        if self.is_async:
            return await self.conn.execute(sql, params)
        return self.conn.execute(sql, params)

    async def fetchone(self, sql: str, params: tuple = ()) -> Any:
        cur = await self.execute(sql, params)
        if self.is_async:
            return await cur.fetchone()
        return cur.fetchone()

    async def fetchall(self, sql: str, params: tuple = ()) -> list[Any]:
        cur = await self.execute(sql, params)
        if self.is_async:
            return await cur.fetchall()
        return cur.fetchall()
