from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

NSE_HOLIDAYS_2026: set[date] = {
    date(2026, 1, 26),
    date(2026, 3, 3),
    date(2026, 3, 26),
    date(2026, 3, 31),
    date(2026, 4, 3),
    date(2026, 4, 14),
    date(2026, 5, 1),
    date(2026, 5, 28),
    date(2026, 6, 26),
    date(2026, 9, 14),
    date(2026, 10, 2),
    date(2026, 10, 20),
    date(2026, 11, 10),
    date(2026, 11, 24),
    date(2026, 12, 25),
}


def is_trading_holiday(check_date: date | None = None, extra_holidays: set[date] | None = None) -> bool:
    d = check_date or datetime.now(IST).date()
    if d.weekday() >= 5:
        return True
    holidays = NSE_HOLIDAYS_2026 | (extra_holidays or set())
    return d in holidays


def check_latency_guard(
    event_ts: datetime,
    now_ts: datetime | None = None,
    max_lag_seconds: float = 5.0,
) -> tuple[bool, str]:
    now = now_ts or datetime.now(IST)
    if event_ts.tzinfo is None:
        event_ts = event_ts.replace(tzinfo=IST)
    lag = (now - event_ts).total_seconds()
    if lag > max_lag_seconds:
        return False, f"STALE_EVENT (lag={lag:.2f}s > {max_lag_seconds}s)"
    return True, "OK"


def check_risk_circuit_breakers(
    *,
    day_start_equity: Decimal,
    current_equity: Decimal,
    consecutive_sl_count: int,
    max_daily_drawdown_pct: Decimal = Decimal("0.02"),
    max_consecutive_sl: int = 3,
) -> tuple[bool, str]:
    if day_start_equity > Decimal("0"):
        dd_pct = (day_start_equity - current_equity) / day_start_equity
        if dd_pct >= max_daily_drawdown_pct:
            return False, f"DAILY_DRAWDOWN_KILL_SWITCH (dd={dd_pct:.2%} >= {max_daily_drawdown_pct:.2%})"

    if consecutive_sl_count >= max_consecutive_sl:
        return False, f"CONSECUTIVE_SL_HALT ({consecutive_sl_count} >= {max_consecutive_sl})"

    return True, "OK"
