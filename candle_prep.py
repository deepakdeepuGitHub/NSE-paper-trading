from __future__ import annotations

from datetime import datetime, time
from decimal import Decimal
from zoneinfo import ZoneInfo
import pandas as pd

IST = ZoneInfo("Asia/Kolkata")
MARKET_OPEN = time(9, 15)
MARKET_CLOSE = time(15, 30)


def prepare_intraday_candles(
    raw_candles: list[dict],
    timeframe_minutes: int,
    now_ist: datetime | None = None,
) -> pd.DataFrame:
    if not raw_candles:
        return pd.DataFrame()

    now_ist = now_ist or datetime.now(IST)
    df = pd.DataFrame(raw_candles).copy()
    df["ts"] = pd.to_datetime(df["ts"])
    if df["ts"].dt.tz is None:
        df["ts"] = df["ts"].dt.tz_localize(IST)
    else:
        df["ts"] = df["ts"].dt.tz_convert(IST)

    df = df.sort_values("ts").drop_duplicates(subset=["ts"]).reset_index(drop=True)

    bar_end = df["ts"] + pd.Timedelta(minutes=timeframe_minutes)
    df = df[bar_end <= now_ist].reset_index(drop=True)
    if df.empty:
        return df

    t_only = df["ts"].dt.time
    df = df[(t_only >= MARKET_OPEN) & (t_only < MARKET_CLOSE)].reset_index(drop=True)
    if df.empty:
        return df

    df["session_date"] = df["ts"].dt.date

    tp = (df["high"] + df["low"] + df["close"]) / 3.0
    df["_tp_vol"] = tp * df["volume"]
    cum_vol = df.groupby("session_date")["volume"].cumsum()
    cum_tp_vol = df.groupby("session_date")["_tp_vol"].cumsum()
    df["vwap"] = cum_tp_vol / cum_vol.replace(0, pd.NA)
    df.drop(columns=["_tp_vol"], inplace=True)

    session_closes = df.groupby("session_date")["close"].last().shift(1)
    df["prior_day_close"] = df["session_date"].map(session_closes)

    return df


def get_today_opening_range(df: pd.DataFrame, orb_bars: int = 3) -> dict | None:
    if df.empty:
        return None
    latest_session = df["session_date"].iloc[-1]
    today_df = df[df["session_date"] == latest_session]
    if len(today_df) < orb_bars:
        return None

    opening_slice = today_df.iloc[:orb_bars]
    return {
        "session_date": latest_session,
        "orb_high": Decimal(str(opening_slice["high"].max())),
        "orb_low": Decimal(str(opening_slice["low"].min())),
        "today_bars": today_df,
    }


def compute_true_gap_pct(df: pd.DataFrame) -> Decimal | None:
    if df.empty:
        return None
    latest_session = df["session_date"].iloc[-1]
    today_df = df[df["session_date"] == latest_session]
    first_bar = today_df.iloc[0]
    prev_close = first_bar["prior_day_close"]
    if pd.isna(prev_close) or prev_close <= 0:
        return None

    today_open = Decimal(str(first_bar["open"]))
    prev_close_dec = Decimal(str(prev_close))
    return ((today_open - prev_close_dec) / prev_close_dec) * Decimal("100")
