from __future__ import annotations

from decimal import Decimal
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any
import pandas as pd

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from sector_rotation import NIFTY200_SECTORS, SectorRotationDetector

detector = SectorRotationDetector()

BULLISH_KEYWORDS = ("rally", "surge", "beat", "order win", "upgrade", "buyback", "guidance hike", "breakout")
BEARISH_KEYWORDS = ("slump", "plunge", "miss", "downgrade", "cut", "crude spike", "brent surge", "investigation")
CRUDE_SPIKE_TERMS = ("brent", "crude spike", "oil surges", "opec cut", "oil jumps")


def extract_news_catalysts(headlines: list[str]) -> tuple[dict[str, str], Decimal]:
    flags: dict[str, str] = {}
    brent_chg = Decimal("0.0")
    all_symbols = {sym for syms in NIFTY200_SECTORS.values() for sym in syms}

    for h in headlines:
        low = h.lower()
        if any(t in low for t in CRUDE_SPIKE_TERMS):
            brent_chg = Decimal("1.80")
        for sym in all_symbols:
            if sym.lower() in low:
                if any(k in low for k in BULLISH_KEYWORDS):
                    flags[sym] = "BULLISH_CATALYST"
                elif any(k in low for k in BEARISH_KEYWORDS):
                    flags[sym] = "BEARISH_CATALYST"
    return flags, brent_chg


def run_sector_rotation_cycle(
    db: Session,
    ohlcv_by_symbol: dict[str, pd.DataFrame],
    headlines: list[str] | None = None,
    brent_crude_override: Decimal | None = None,
    inr_usd_override: Decimal = Decimal("0.0"),
    order_executor: Any = None,
) -> dict:
    flags, inferred_brent = extract_news_catalysts(headlines or [])
    brent_chg = brent_crude_override if brent_crude_override is not None else inferred_brent

    signals = detector.detect_movements(
        ohlcv_by_symbol=ohlcv_by_symbol,
        news_flags_by_symbol=flags,
        brent_crude_change_pct=brent_chg,
    )

    results = []
    if order_executor is None:
        from nse_desk.app.config import get_settings
        from nse_desk.app.main import SignalOrderReq, submit_trade
        secret = get_settings().tradingview_webhook_secret
        for sig in signals:
            res = submit_trade(
                SignalOrderReq(
                    secret=secret,
                    symbol=sig.symbol,
                    sector=sig.sector,
                    product_type="INTRADAY_EQ",
                    side=sig.side,
                    strategy_name=sig.strategy_name,
                    regime="ROTATION",
                    entry_price=float(sig.entry_price),
                    stop_loss=float(sig.stop_loss),
                    target_price=float(sig.target_price),
                    reason=f"[Conf {sig.confidence}] {sig.reason}",
                ),
                db=db,
            )
            results.append({"symbol": sig.symbol, "sector": sig.sector, "side": sig.side, "outcome": res})
    else:
        for sig in signals:
            results.append({"symbol": sig.symbol, "sector": sig.sector, "side": sig.side, "outcome": order_executor(sig)})

    return {
        "status": "OK",
        "signals_detected": len(signals),
        "brent_crude_pct": float(brent_chg),
        "catalysts_matched": flags,
        "executions": results,
    }
