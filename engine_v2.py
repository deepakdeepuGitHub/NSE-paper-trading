from __future__ import annotations

from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from db import SingleWriterDB, SyncCursorAdapter, to_paise, from_paise
from cost_calculator import (
    apply_slippage_and_round,
    calculate_leg_charges,
    estimate_charges,
    compute_position_qty,
    split_three_target_lots,
)
from pause_gate import PositionOutcome, evaluate_strategy_gate
from guards import (
    IST,
    is_trading_holiday,
    check_latency_guard,
    check_risk_circuit_breakers,
)


class EngineV2:
    def __init__(self, db: SingleWriterDB, enforce_market_calendar: bool = True) -> None:
        self.db = db
        self.enforce_market_calendar = enforce_market_calendar
        self._last_ltp: dict[tuple[str, str], Decimal] = {}

    def _adapter(self, raw_conn: Any) -> SyncCursorAdapter:
        return SyncCursorAdapter(raw_conn, is_async=self.db._use_aiosqlite)

    async def _log_audit(
        self,
        db: SyncCursorAdapter,
        event_type: str,
        details: str,
        *,
        strategy_id: str | None = None,
        exchange: str | None = None,
        symbol: str | None = None,
        token: str | None = None,
        position_id: int | None = None,
    ) -> None:
        now_iso = datetime.now(IST).isoformat()
        await db.execute(
            """
            INSERT INTO execution_audit_log (
                event_type, strategy_id, exchange, symbol, token, position_id, details, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (event_type, strategy_id, exchange, symbol, token, position_id, details, now_iso),
        )

    async def submit_signal(
        self,
        *,
        strategy_id: str,
        segment: str,
        exchange: str,
        symbol: str,
        token: str,
        side: str,
        bar_ts: str,
        raw_entry: Decimal,
        sl_price: Decimal,
        tp1_price: Decimal | None = None,
        tp2_price: Decimal | None = None,
        tp3_price: Decimal | None = None,
        lot_size: int = 1,
        india_vix: Decimal | None = None,
        signal_ts: datetime | None = None,
        max_open_positions: int = 5,
        max_daily_trades: int = 6,
    ) -> int | None:
        if side not in ("LONG", "SHORT"):
            return None

        now_ist = datetime.now(IST)
        if self.enforce_market_calendar and is_trading_holiday(now_ist.date()):
            return None

        if signal_ts is not None:
            ok_lat, lat_msg = check_latency_guard(signal_ts, now_ist)
            if not ok_lat:
                async def _log_stale(raw_conn: Any) -> None:
                    await self._adapter(raw_conn).execute(
                        "INSERT INTO execution_audit_log (event_type, strategy_id, exchange, symbol, token, details, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        ("SIGNAL_REJECTED_LATENCY", strategy_id, exchange, symbol, token, lat_msg, now_ist.isoformat()),
                    )
                await self.db.run_tx(_log_stale)
                return None

        unit_risk = abs(raw_entry - sl_price)
        if unit_risk <= Decimal("0"):
            return None
        direction = Decimal("1") if side == "LONG" else Decimal("-1")
        tp1 = tp1_price if tp1_price is not None else (raw_entry + direction * unit_risk * Decimal("2"))
        tp2 = tp2_price if tp2_price is not None else (raw_entry + direction * unit_risk * Decimal("4"))
        tp3 = tp3_price if tp3_price is not None else (raw_entry + direction * unit_risk * Decimal("6"))

        async def _tx(raw_conn: Any) -> int | None:
            tx = self._adapter(raw_conn)
            now_iso = now_ist.isoformat()
            today_prefix = now_iso[:10]

            cur = await tx.execute(
                """
                INSERT OR IGNORE INTO signals (
                    strategy_id, exchange, symbol, token, side, bar_ts,
                    entry_price_paise, sl_price_paise, tp1_price_paise, tp2_price_paise, tp3_price_paise,
                    status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ACCEPTED', ?)
                """,
                (
                    strategy_id, exchange, symbol, token, side, bar_ts,
                    to_paise(raw_entry), to_paise(sl_price), to_paise(tp1), to_paise(tp2), to_paise(tp3),
                    now_iso,
                ),
            )
            if cur.rowcount == 0:
                return None
            signal_id = cur.lastrowid

            acct = await tx.fetchone("SELECT * FROM account WHERE id = 1")
            ok_risk, risk_msg = check_risk_circuit_breakers(
                day_start_equity=from_paise(acct["day_start_equity_paise"]),
                current_equity=from_paise(acct["current_equity_paise"]),
                consecutive_sl_count=acct["consecutive_sl_count"],
            )
            if not ok_risk:
                await tx.execute("UPDATE account SET daily_halted = 1, halt_reason = ?, updated_at = ? WHERE id = 1", (risk_msg, now_iso))
                await tx.execute("UPDATE signals SET status = ? WHERE id = ?", (risk_msg, signal_id))
                await self._log_audit(tx, "CIRCUIT_BREAKER_BLOCK", risk_msg, strategy_id=strategy_id, exchange=exchange, symbol=symbol, token=token)
                return None

            open_cnt = await tx.fetchone("SELECT COUNT(*) AS c FROM open_positions WHERE status = 'OPEN' AND is_shadow = 0")
            if open_cnt["c"] >= max_open_positions:
                await tx.execute("UPDATE signals SET status = 'SKIPPED_MAX_OPEN' WHERE id = ?", (signal_id,))
                return None

            dup_pos = await tx.fetchone(
                "SELECT id FROM open_positions WHERE exchange = ? AND token = ? AND status = 'OPEN'",
                (exchange, token),
            )
            if dup_pos:
                await tx.execute("UPDATE signals SET status = 'SKIPPED_ALREADY_OPEN' WHERE id = ?", (signal_id,))
                return None

            daily_cnt = await tx.fetchone(
                "SELECT COUNT(*) AS c FROM open_positions WHERE opened_at LIKE ? AND is_shadow = 0",
                (f"{today_prefix}%",),
            )
            if daily_cnt["c"] >= max_daily_trades:
                await tx.execute("UPDATE signals SET status = 'SKIPPED_DAILY_CAP' WHERE id = ?", (signal_id,))
                return None

            pos_rows = await tx.fetchall(
                """
                SELECT position_id,
                       SUM(net_pnl_paise) AS total_net_paise,
                       MAX(initial_risk_per_unit_paise * qty) AS risk_paise
                FROM completed_trades
                WHERE strategy_id = ?
                GROUP BY position_id
                ORDER BY MAX(closed_at) ASC
                """,
                (strategy_id,),
            )
            outcomes: list[PositionOutcome] = []
            for r in pos_rows:
                net_dec = from_paise(r["total_net_paise"])
                risk_dec = from_paise(r["risk_paise"]) if r["risk_paise"] > 0 else Decimal("1")
                outcomes.append(
                    PositionOutcome(
                        position_id=r["position_id"],
                        net_pnl=net_dec,
                        r_multiple=(net_dec / risk_dec),
                    )
                )

            live_enabled, run_shadow, gate_msg = evaluate_strategy_gate(outcomes)
            if not live_enabled and not run_shadow:
                await tx.execute("UPDATE signals SET status = ? WHERE id = ?", (gate_msg, signal_id))
                return None

            is_shadow = 0 if live_enabled else 1
            if is_shadow:
                await tx.execute("UPDATE signals SET is_shadow = 1, status = ? WHERE id = ?", (gate_msg, signal_id))

            entry_action = "BUY" if side == "LONG" else "SELL"
            fill_entry = apply_slippage_and_round(raw_entry, entry_action, segment=segment)
            current_equity = from_paise(acct["current_equity_paise"])
            qty = compute_position_qty(
                current_equity, fill_entry, sl_price, lot_size=lot_size, india_vix=india_vix
            )
            if qty <= 0:
                await tx.execute("UPDATE signals SET status = 'SKIPPED_ZERO_QTY' WHERE id = ?", (signal_id,))
                return None

            entry_turnover = fill_entry * Decimal(qty)
            entry_charges = calculate_leg_charges(segment, entry_action, entry_turnover, num_orders=1)["total_charges"]
            entry_charges_paise = to_paise(entry_charges)

            pos_cur = await tx.execute(
                """
                INSERT INTO open_positions (
                    signal_id, strategy_id, segment, exchange, symbol, token, side, lot_size,
                    initial_qty, remaining_qty, entry_price_paise, sl_price_paise,
                    tp1_price_paise, tp2_price_paise, tp3_price_paise,
                    tp1_done, tp2_done, entry_charges_paise, is_shadow, status, opened_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?, 'OPEN', ?)
                """,
                (
                    signal_id, strategy_id, segment, exchange, symbol, token, side, max(1, lot_size),
                    qty, qty, to_paise(fill_entry), to_paise(sl_price),
                    to_paise(tp1), to_paise(tp2), to_paise(tp3),
                    entry_charges_paise, is_shadow, now_iso,
                ),
            )
            pos_id = pos_cur.lastrowid

            if not is_shadow:
                await tx.execute(
                    """
                    UPDATE account
                    SET current_equity_paise = current_equity_paise - ?,
                        realized_pnl_paise = realized_pnl_paise - ?,
                        total_charges_paise = total_charges_paise + ?,
                        updated_at = ?
                    WHERE id = 1
                    """,
                    (entry_charges_paise, entry_charges_paise, entry_charges_paise, now_iso),
                )

            await self._log_audit(
                tx,
                "SHADOW_ENTRY" if is_shadow else "LIVE_ENTRY",
                f"side={side} qty={qty} fill={fill_entry} sl={sl_price} tp1={tp1} tp2={tp2} tp3={tp3} entry_chg={entry_charges}",
                strategy_id=strategy_id, exchange=exchange, symbol=symbol, token=token, position_id=pos_id,
            )
            return pos_id

        return await self.db.run_tx(_tx)

    async def process_tick(self, exchange: str, token: str, ltp: Decimal, tick_ts: datetime | None = None) -> None:
        self._last_ltp[(exchange, token)] = ltp
        now_ist = datetime.now(IST)
        if tick_ts is not None:
            ok_lat, _ = check_latency_guard(tick_ts, now_ist)
            if not ok_lat:
                return

        async def _tx(raw_conn: Any) -> None:
            tx = self._adapter(raw_conn)
            pos = await tx.fetchone(
                "SELECT * FROM open_positions WHERE exchange = ? AND token = ? AND status = 'OPEN'",
                (exchange, token),
            )
            if not pos:
                return

            side = pos["side"]
            is_long = side == "LONG"
            sl_price = from_paise(pos["sl_price_paise"])
            tp1_price = from_paise(pos["tp1_price_paise"])
            tp2_price = from_paise(pos["tp2_price_paise"])
            tp3_price = from_paise(pos["tp3_price_paise"])
            remaining_qty = pos["remaining_qty"]
            tp1_done = bool(pos["tp1_done"])
            tp2_done = bool(pos["tp2_done"])
            q1_target, q2_target, _ = split_three_target_lots(pos["initial_qty"], pos["lot_size"])

            if (is_long and ltp <= sl_price) or (not is_long and ltp >= sl_price):
                await self._close_leg(tx, pos, tick_price=ltp, close_qty=remaining_qty, reason="SL_HIT", is_final=True)
                return

            if (is_long and ltp >= tp3_price) or (not is_long and ltp <= tp3_price):
                await self._close_leg(tx, pos, tick_price=ltp, close_qty=remaining_qty, reason="TP3_HIT", is_final=True)
                return

            if not tp2_done and ((is_long and ltp >= tp2_price) or (not is_long and ltp <= tp2_price)):
                book_qty = q2_target + (0 if tp1_done else q1_target)
                book_qty = min(book_qty, remaining_qty)
                if book_qty > 0:
                    is_final = (remaining_qty - book_qty) == 0
                    await self._close_leg(tx, pos, tick_price=ltp, close_qty=book_qty, reason="TP2_PARTIAL", is_final=is_final)
                    remaining_qty -= book_qty
                    if is_final:
                        return

                await tx.execute(
                    """
                    UPDATE open_positions
                    SET sl_price_paise = tp1_price_paise,
                        remaining_qty = ?,
                        tp1_done = 1,
                        tp2_done = 1
                    WHERE id = ?
                    """,
                    (remaining_qty, pos["id"]),
                )
                await self._log_audit(
                    tx, "TP2_TRAIL_SL", f"booked={book_qty} rem={remaining_qty} new_sl={tp1_price}",
                    strategy_id=pos["strategy_id"], exchange=exchange, symbol=pos["symbol"], token=token, position_id=pos["id"],
                )
                return

            if not tp1_done and ((is_long and ltp >= tp1_price) or (not is_long and ltp <= tp1_price)):
                book_qty = min(q1_target, remaining_qty)
                if book_qty > 0:
                    is_final = (remaining_qty - book_qty) == 0
                    await self._close_leg(tx, pos, tick_price=ltp, close_qty=book_qty, reason="TP1_PARTIAL", is_final=is_final)
                    remaining_qty -= book_qty
                    if is_final:
                        return

                await tx.execute(
                    """
                    UPDATE open_positions
                    SET sl_price_paise = entry_price_paise,
                        remaining_qty = ?,
                        tp1_done = 1
                    WHERE id = ?
                    """,
                    (remaining_qty, pos["id"]),
                )
                await self._log_audit(
                    tx, "TP1_BREAKEVEN", f"booked={book_qty} rem={remaining_qty} sl_moved_to_entry",
                    strategy_id=pos["strategy_id"], exchange=exchange, symbol=pos["symbol"], token=token, position_id=pos["id"],
                )

        await self.db.run_tx(_tx)

    async def _close_leg(
        self,
        tx: SyncCursorAdapter,
        pos: Any,
        *,
        tick_price: Decimal,
        close_qty: int,
        reason: str,
        is_final: bool,
    ) -> None:
        now_iso = datetime.now(IST).isoformat()
        side = pos["side"]
        is_long = side == "LONG"
        segment = pos["segment"]
        is_shadow = bool(pos["is_shadow"])

        exit_action = "SELL" if is_long else "BUY"
        fill_exit = apply_slippage_and_round(tick_price, exit_action, segment=segment)
        fill_entry = from_paise(pos["entry_price_paise"])
        sl_price = from_paise(pos["sl_price_paise"])

        qty_dec = Decimal(close_qty)
        gross_pnl = ((fill_exit - fill_entry) if is_long else (fill_entry - fill_exit)) * qty_dec

        exit_turnover = fill_exit * qty_dec
        exit_charges = calculate_leg_charges(segment, exit_action, exit_turnover, num_orders=1)["total_charges"]
        net_pnl = gross_pnl - exit_charges

        init_risk_unit = abs(fill_entry - sl_price)
        r_mult_bps = 0
        if init_risk_unit > Decimal("0"):
            per_unit_net = net_pnl / qty_dec
            r_mult_bps = int(((per_unit_net / init_risk_unit) * Decimal("10000")).quantize(Decimal("1"), rounding=ROUND_HALF_UP))

        gross_paise = to_paise(gross_pnl)
        exit_charges_paise = to_paise(exit_charges)
        net_paise = to_paise(net_pnl)

        await tx.execute(
            """
            INSERT INTO completed_trades (
                position_id, strategy_id, segment, exchange, symbol, side, qty,
                entry_price_paise, exit_price_paise, initial_risk_per_unit_paise,
                gross_pnl_paise, charges_paise, net_pnl_paise, r_multiple_bps,
                exit_reason, is_shadow, closed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                pos["id"], pos["strategy_id"], segment, pos["exchange"], pos["symbol"], side,
                close_qty, pos["entry_price_paise"], to_paise(fill_exit), to_paise(init_risk_unit),
                gross_paise, exit_charges_paise, net_paise, r_mult_bps, reason, int(is_shadow), now_iso,
            ),
        )

        if not is_shadow:
            await tx.execute(
                """
                UPDATE account
                SET current_equity_paise = current_equity_paise + ?,
                    realized_pnl_paise = realized_pnl_paise + ?,
                    total_charges_paise = total_charges_paise + ?,
                    updated_at = ?
                WHERE id = 1
                """,
                (net_paise, net_paise, exit_charges_paise, now_iso),
            )

        if is_final:
            total_pos_net_paise = pos["realized_pnl_paise"] + net_paise - pos["entry_charges_paise"]
            await tx.execute(
                """
                UPDATE open_positions
                SET remaining_qty = 0,
                    realized_pnl_paise = realized_pnl_paise + ?,
                    status = 'CLOSED',
                    exit_reason = ?,
                    closed_at = ?
                WHERE id = ?
                """,
                (net_paise, reason, now_iso, pos["id"]),
            )

            if not is_shadow:
                if total_pos_net_paise < 0 and reason == "SL_HIT":
                    await tx.execute("UPDATE account SET consecutive_sl_count = consecutive_sl_count + 1 WHERE id = 1")
                elif total_pos_net_paise > 0:
                    await tx.execute("UPDATE account SET consecutive_sl_count = 0 WHERE id = 1")
        else:
            await tx.execute(
                "UPDATE open_positions SET realized_pnl_paise = realized_pnl_paise + ? WHERE id = ?",
                (net_paise, pos["id"]),
            )

        await self._log_audit(
            tx,
            "SHADOW_EXIT" if is_shadow else "LIVE_EXIT",
            f"reason={reason} qty={close_qty} tick={tick_price} fill={fill_exit} net_pnl={net_pnl}",
            strategy_id=pos["strategy_id"], exchange=pos["exchange"], symbol=pos["symbol"], token=pos["token"], position_id=pos["id"],
        )



    async def submit_sector_signal(
        self,
        sig: Any,
        *,
        india_vix: Decimal | None = None,
        signal_ts: datetime | None = None,
    ) -> int | None:
        """Maps an IntradayMovementSignal (`BUY`/`SELL`) directly into EngineV2 (`LONG`/`SHORT`)."""
        if not getattr(sig, "token", ""):
            return None
        mapped_side = "LONG" if sig.side == "BUY" else "SHORT"
        return await self.submit_signal(
            strategy_id=sig.strategy_name,
            segment="EQ_INTRADAY",
            exchange=sig.exchange,
            symbol=sig.symbol,
            token=sig.token,
            side=mapped_side,
            bar_ts=sig.bar_ts,
            raw_entry=sig.entry_price,
            sl_price=sig.stop_loss,
            tp1_price=sig.target_price,
            lot_size=1,
            india_vix=india_vix,
            signal_ts=signal_ts,
        )


class LiveTickManager:
    def __init__(self, engine: EngineV2) -> None:
        self.engine = engine

    async def on_tick(self, tick: dict[str, Any]) -> None:
        exchange = str(tick.get("exchange", "NSE"))
        token = str(tick["token"])
        ltp = Decimal(str(tick["ltp"]))
        tick_ts = tick.get("ts")
        await self.engine.process_tick(exchange, token, ltp, tick_ts=tick_ts)


async def force_square_off(engine: EngineV2, reason: str = "EOD_SQUARE_OFF") -> int:
    closed_count = 0

    async def _tx(raw_conn: Any) -> int:
        nonlocal closed_count
        tx = engine._adapter(raw_conn)
        rows = await tx.fetchall("SELECT * FROM open_positions WHERE status = 'OPEN'")
        for pos in rows:
            key = (pos["exchange"], pos["token"])
            px = engine._last_ltp.get(key, from_paise(pos["entry_price_paise"]))
            await engine._close_leg(tx, pos, tick_price=px, close_qty=pos["remaining_qty"], reason=reason, is_final=True)
            closed_count += 1
        return closed_count

    return await engine.db.run_tx(_tx)


__all__ = [
    "EngineV2",
    "LiveTickManager",
    "force_square_off",
    "estimate_charges",
]
