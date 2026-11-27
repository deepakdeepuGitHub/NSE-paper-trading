from calendar import monthrange
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP

NSE_HOLIDAYS_2026: set[date] = {
    date(2026, 1, 26), date(2026, 3, 3), date(2026, 3, 26), date(2026, 3, 31),
    date(2026, 4, 3), date(2026, 4, 14), date(2026, 5, 1), date(2026, 5, 28),
    date(2026, 6, 26), date(2026, 9, 14), date(2026, 10, 2), date(2026, 10, 20),
    date(2026, 11, 10), date(2026, 11, 24), date(2026, 12, 25),
}

NSE_LOT_SIZES: dict[str, int] = {
    "NIFTY": 75, "BANKNIFTY": 30, "TITAN": 175, "JSWSTEEL": 675,
    "HCLTECH": 350, "TCS": 175, "WIPRO": 3000, "INFY": 400,
    "BSE": 375, "RELIANCE": 500, "HDFCBANK": 550, "SBIN": 750,
}


def dec(val: float | str | Decimal) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def calc_nse_charges_decimal(product_type: str, side: str, qty: int, price: Decimal) -> Decimal:
    """Exact paise-accurate NSE/SEBI/GST statutory charges using Decimal math."""
    turnover = dec(Decimal(qty) * price)
    if product_type == "INTRADAY_EQ":
        brok = min(Decimal("20.00"), dec(turnover * Decimal("0.0003")))
        stt = dec(turnover * Decimal("0.00025")) if side == "SELL" else Decimal("0.00")
        exch = dec(turnover * Decimal("0.0000297"))
        sebi = dec(turnover * Decimal("0.000001"))
        stamp = dec(turnover * Decimal("0.00003")) if side == "BUY" else Decimal("0.00")
    else:
        brok = Decimal("40.00") if "SPREAD" in product_type else Decimal("20.00")
        stt = dec(turnover * Decimal("0.000625")) if side == "SELL" else Decimal("0.00")
        exch = dec(turnover * Decimal("0.0003503"))
        sebi = dec(turnover * Decimal("0.000001"))
        stamp = dec(turnover * Decimal("0.00003")) if side == "BUY" else Decimal("0.00")

    gst = dec((brok + exch + sebi) * Decimal("0.18"))
    return dec(brok + stt + exch + sebi + stamp + gst)


def get_nse_monthly_expiry(year: int, month: int) -> date:
    last_day = date(year, month, monthrange(year, month)[1])
    offset = (last_day.weekday() - 1) % 7  # Last Tuesday
    expiry = last_day - timedelta(days=offset)
    while expiry.weekday() >= 5 or expiry in NSE_HOLIDAYS_2026:
        expiry -= timedelta(days=1)
    return expiry


def is_physical_delivery_cutoff(today: date, contract_expiry: date, is_index: bool = False) -> bool:
    if is_index:
        return False
    trading_days = 0
    cur = today
    while cur < contract_expiry:
        cur += timedelta(days=1)
        if cur.weekday() < 5 and cur not in NSE_HOLIDAYS_2026:
            trading_days += 1
    return trading_days <= 2


@dataclass
class PortfolioGuardState:
    halted: bool
    reason: str
    active_risk_pct: Decimal
    day_pnl: Decimal
    mtm_floor: Decimal | None


class PortfolioStabilizer:
    def __init__(
        self,
        initial_capital: Decimal,
        base_risk_pct: Decimal,
        max_per_sector: int = 2,
        max_per_underlying: int = 1,
    ) -> None:
        self.initial_capital = initial_capital
        self.base_risk_pct = base_risk_pct
        self.max_per_sector = max_per_sector
        self.max_per_underlying = max_per_underlying
        self.mtm_peak = Decimal("0.00")
        self.mtm_floor: Decimal | None = None

    def evaluate(self, day_pnl: Decimal, consecutive_losses: int, india_vix: Decimal | None = None) -> PortfolioGuardState:
        if day_pnl > self.mtm_peak:
            self.mtm_peak = day_pnl
        if self.mtm_peak >= dec(self.initial_capital * Decimal("0.015")):
            self.mtm_floor = dec(self.mtm_peak * Decimal("0.50"))

        kill_loss = -dec(self.initial_capital * Decimal("0.02"))
        if day_pnl <= kill_loss:
            return PortfolioGuardState(True, f"DAILY_KILLSWITCH (-2% breached: Rs {day_pnl})", Decimal("0.00"), day_pnl, self.mtm_floor)

        if self.mtm_floor is not None and day_pnl <= self.mtm_floor:
            return PortfolioGuardState(True, f"MTM_PROFIT_LOCK (Protected floor Rs {self.mtm_floor})", Decimal("0.00"), day_pnl, self.mtm_floor)

        throttle_loss = -dec(self.initial_capital * Decimal("0.01"))
        base_after_dd = dec(self.base_risk_pct / Decimal("2")) if (day_pnl <= throttle_loss or consecutive_losses >= 3) else self.base_risk_pct
        risk_pct = dec(base_after_dd * vix_risk_multiplier(india_vix))
        return PortfolioGuardState(False, "ACTIVE", risk_pct, day_pnl, self.mtm_floor)

    def check_concentration(self, base_symbol: str, sector: str, open_positions: list[dict]) -> tuple[bool, str]:
        if sum(1 for p in open_positions if p["base_symbol"] == base_symbol) >= self.max_per_underlying:
            return False, f"CONCENTRATION_BLOCK: Already holding {base_symbol}"
        if sum(1 for p in open_positions if p["sector"] == sector) >= self.max_per_sector:
            return False, f"SECTOR_CAP_BLOCK: {sector} reached {self.max_per_sector} active trades"
        return True, "OK"


def vix_risk_multiplier(india_vix: Decimal | None) -> Decimal:
    """Scales risk budget down when India VIX rises above calm thresholds."""
    if india_vix is None or india_vix <= Decimal("15.0"):
        return Decimal("1.00")
    if india_vix <= Decimal("20.0"):
        return Decimal("0.75")
    if india_vix <= Decimal("25.0"):
        return Decimal("0.50")
    return Decimal("0.25")


def vix_slippage_multiplier(india_vix: Decimal | None) -> Decimal:
    """Widens modeled slippage during turbulent India VIX regimes."""
    if india_vix is None or india_vix <= Decimal("15.0"):
        return Decimal("1.00")
    if india_vix <= Decimal("20.0"):
        return Decimal("1.25")
    if india_vix <= Decimal("25.0"):
        return Decimal("1.50")
    return Decimal("2.00")


class FeedHeartbeatGuard:
    """Circuit breaker that halts new executions if tick/data feed heartbeats go stale."""

    def __init__(self, max_stale_seconds: float = 5.0) -> None:
        self.max_stale_seconds = max_stale_seconds
        self.last_heartbeat: datetime | None = None

    def beat(self, now: datetime) -> None:
        self.last_heartbeat = now

    def is_healthy(self, now: datetime) -> tuple[bool, str]:
        if self.last_heartbeat is None:
            return False, "FEED_HEARTBEAT_MISSING"
        age = (now - self.last_heartbeat).total_seconds()
        if age > self.max_stale_seconds:
            return False, f"FEED_HEARTBEAT_STALE ({age:.2f}s > {self.max_stale_seconds:.2f}s)"
        return True, f"OK ({age:.2f}s)"
