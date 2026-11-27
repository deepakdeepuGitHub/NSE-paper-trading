from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
import pandas as pd

from candle_prep import (
    prepare_intraday_candles,
    get_today_opening_range,
    compute_true_gap_pct,
)


@dataclass
class StrategySignal:
    strategy_id: str
    exchange: str
    symbol: str
    token: str
    side: str
    bar_ts: str
    entry_price: Decimal
    sl_price: Decimal


def scan_kullamagi_orb(
    raw_candles: list[dict],
    *,
    exchange: str,
    symbol: str,
    token: str,
    now_ist: datetime | None = None,
) -> StrategySignal | None:
    df = prepare_intraday_candles(raw_candles, timeframe_minutes=5, now_ist=now_ist)
    orb = get_today_opening_range(df, orb_bars=3)
    if not orb or len(orb["today_bars"]) <= 3:
        return None

    last_bar = orb["today_bars"].iloc[-1]
    prev_bar = orb["today_bars"].iloc[-2]
    close_px = Decimal(str(last_bar["close"]))
    prev_close = Decimal(str(prev_bar["close"]))
    bar_ts = last_bar["ts"].isoformat()

    if close_px > orb["orb_high"] and prev_close <= orb["orb_high"]:
        sl = min(Decimal(str(last_bar["low"])), orb["orb_high"])
        if close_px > sl:
            return StrategySignal("01_KULLAMAGI_ORB", exchange, symbol, token, "LONG", bar_ts, close_px, sl)

    if close_px < orb["orb_low"] and prev_close >= orb["orb_low"]:
        sl = max(Decimal(str(last_bar["high"])), orb["orb_low"])
        if sl > close_px:
            return StrategySignal("01_KULLAMAGI_ORB", exchange, symbol, token, "SHORT", bar_ts, close_px, sl)

    return None


def scan_vwap_reclaim(
    raw_candles: list[dict],
    *,
    strategy_id: str,
    exchange: str,
    symbol: str,
    token: str,
    now_ist: datetime | None = None,
) -> StrategySignal | None:
    df = prepare_intraday_candles(raw_candles, timeframe_minutes=5, now_ist=now_ist)
    if len(df) < 4:
        return None

    latest_session = df["session_date"].iloc[-1]
    today_df = df[df["session_date"] == latest_session]
    if len(today_df) < 3:
        return None

    last_bar = today_df.iloc[-1]
    prev_bar = today_df.iloc[-2]
    if pd.isna(last_bar["vwap"]) or pd.isna(prev_bar["vwap"]):
        return None

    close_px = Decimal(str(last_bar["close"]))
    vwap_px = Decimal(str(last_bar["vwap"]))
    prev_close = Decimal(str(prev_bar["close"]))
    prev_vwap = Decimal(str(prev_bar["vwap"]))
    bar_ts = last_bar["ts"].isoformat()

    if prev_close < prev_vwap and close_px > vwap_px:
        sl = Decimal(str(last_bar["low"]))
        if close_px > sl:
            return StrategySignal(strategy_id, exchange, symbol, token, "LONG", bar_ts, close_px, sl)

    if prev_close > prev_vwap and close_px < vwap_px:
        sl = Decimal(str(last_bar["high"]))
        if sl > close_px:
            return StrategySignal(strategy_id, exchange, symbol, token, "SHORT", bar_ts, close_px, sl)

    return None


def scan_gap_and_go(
    raw_candles: list[dict],
    *,
    exchange: str,
    symbol: str,
    token: str,
    min_gap_pct: Decimal = Decimal("1.5"),
    now_ist: datetime | None = None,
) -> StrategySignal | None:
    df = prepare_intraday_candles(raw_candles, timeframe_minutes=5, now_ist=now_ist)
    gap_pct = compute_true_gap_pct(df)
    if gap_pct is None:
        return None

    latest_session = df["session_date"].iloc[-1]
    today_df = df[df["session_date"] == latest_session]
    if len(today_df) < 2:
        return None

    first_bar = today_df.iloc[0]
    last_bar = today_df.iloc[-1]
    close_px = Decimal(str(last_bar["close"]))
    bar_ts = last_bar["ts"].isoformat()

    if gap_pct >= min_gap_pct and close_px > Decimal(str(first_bar["high"])):
        sl = Decimal(str(first_bar["low"]))
        if close_px > sl:
            return StrategySignal("02_GAP_AND_GO", exchange, symbol, token, "LONG", bar_ts, close_px, sl)

    if gap_pct <= -min_gap_pct and close_px < Decimal(str(first_bar["low"])):
        sl = Decimal(str(first_bar["high"]))
        if sl > close_px:
            return StrategySignal("02_GAP_AND_GO", exchange, symbol, token, "SHORT", bar_ts, close_px, sl)

    return None
