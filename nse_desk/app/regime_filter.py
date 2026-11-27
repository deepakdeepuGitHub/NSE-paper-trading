from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import pandas as pd


@dataclass(frozen=True)
class RegimeAssessment:
    regime: str          # "UPTREND" | "DOWNTREND" | "RANGE_CHOP"
    adx14: Decimal
    ema20: Decimal
    ema50: Decimal
    aligned: bool
    reason: str


def evaluate_daily_regime(daily_df: pd.DataFrame, side: str, min_adx: Decimal = Decimal("20.0")) -> RegimeAssessment:
    """
    Evaluates higher-timeframe (Daily) EMA20/EMA50 structure and ADX14 trend strength
    so intraday setups are tagged as aligned or counter-trend before execution.
    """
    if daily_df is None or len(daily_df) < 20:
        return RegimeAssessment(
            regime="UNKNOWN",
            adx14=Decimal("0.00"),
            ema20=Decimal("0.00"),
            ema50=Decimal("0.00"),
            aligned=True,
            reason="Insufficient daily history (<20 bars); defaulting to neutral pass",
        )

    df = daily_df.copy().reset_index(drop=True)
    close = df["close"].astype(float)
    high = df["high"].astype(float)
    low = df["low"].astype(float)

    ema20_val = Decimal(str(round(float(close.ewm(span=20, adjust=False).mean().iloc[-1]), 2)))
    ema50_val = Decimal(str(round(float(close.ewm(span=50, adjust=False).mean().iloc[-1]), 2)))
    last_close = Decimal(str(round(float(close.iloc[-1]), 2)))

    if "adx14" in df.columns and pd.notna(df["adx14"].iloc[-1]):
        adx_val = Decimal(str(round(float(df["adx14"].iloc[-1]), 2)))
    else:
        up_move = high.diff()
        down_move = -low.diff()
        plus_dm = up_move.where((up_move > down_move) & (up_move > 0), 0.0)
        minus_dm = down_move.where((down_move > up_move) & (down_move > 0), 0.0)
        tr = pd.concat(
            [(high - low), (high - close.shift(1)).abs(), (low - close.shift(1)).abs()],
            axis=1,
        ).max(axis=1)
        atr14 = tr.ewm(alpha=1 / 14, adjust=False).mean().replace(0.0, 1e-9)
        plus_di = 100.0 * (plus_dm.ewm(alpha=1 / 14, adjust=False).mean() / atr14)
        minus_di = 100.0 * (minus_dm.ewm(alpha=1 / 14, adjust=False).mean() / atr14)
        dx = (100.0 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0.0, 1e-9))
        adx_val = Decimal(str(round(float(dx.ewm(alpha=1 / 14, adjust=False).mean().iloc[-1]), 2)))

    if adx_val < min_adx:
        regime = "RANGE_CHOP"
        aligned = False
    elif last_close >= ema20_val and ema20_val >= ema50_val:
        regime = "UPTREND"
        aligned = side.upper() == "BUY"
    elif last_close <= ema20_val and ema20_val <= ema50_val:
        regime = "DOWNTREND"
        aligned = side.upper() == "SELL"
    else:
        regime = "TRANSITION"
        aligned = False

    reason = (
        f"Daily {regime} (Close {last_close}, EMA20 {ema20_val}, EMA50 {ema50_val}, ADX14 {adx_val}) "
        f"-> {'ALIGNED' if aligned else 'COUNTER_TREND'} for {side.upper()}"
    )
    return RegimeAssessment(
        regime=regime,
        adx14=adx_val,
        ema20=ema20_val,
        ema50=ema50_val,
        aligned=aligned,
        reason=reason,
    )
