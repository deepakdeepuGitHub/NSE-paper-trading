from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP, InvalidOperation
import pandas as pd

# Nifty 200 Sector Buckets for Sympathy & Macro Drag Detection
NIFTY200_SECTORS: dict[str, list[str]] = {
    "IT": ["WIPRO", "HCLTECH", "TCS", "INFY", "TECHM", "PERSISTENT", "LTIM", "MPHASIS", "COFORGE"],
    "EXCHANGE_FINTECH": ["BSE", "MCX", "CAMS", "ANGELONE", "IEX", "NUVAMA"],
    "PAINTS_CRUDE_SENSITIVE": ["ASIANPAINT", "BERGEPAINT", "KANSAINER", "INDIGO", "HINDPETRO", "BPCL", "IOC"],
    "AUTO": ["MARUTI", "EICHERMOT", "TVSMOTOR", "M&M", "TATAMOTORS", "BAJAJ-AUTO", "HEROMOTOCO"],
    "CONSUMER_DURABLES": ["TITAN", "HAVELLS", "VOLTAS", "DIXON", "BLUESTARCO", "CROMPTON"],
}

CRUDE_SPIKE_DRAG_SECTORS: set[str] = {"PAINTS_CRUDE_SENSITIVE", "AUTO", "CONSUMER_DURABLES"}
INR_WEAKNESS_TAILWIND_SECTORS: set[str] = {"IT"}


def _to_dec(val: object) -> Decimal | None:
    if val is None or pd.isna(val):
        return None
    try:
        d = Decimal(str(val))
        return d if d.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def _q2(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class IntradayMovementSignal:
    symbol: str
    sector: str
    exchange: str
    token: str
    bar_ts: str
    side: str               # "BUY" | "SELL"
    strategy_name: str      # "SECTOR_SYMPATHY_ORB" | "MACRO_VWAP_BREAKDOWN"
    entry_price: Decimal
    stop_loss: Decimal
    target_price: Decimal
    confidence: Decimal
    reason: str


class SectorRotationDetector:
    """
    Identifies intraday institutional rotation leaders (e.g., HCLTech, TCS, BSE)
    and macro-drag laggards (e.g., Asian Paints, Auto, Consumer Durables)
    using session-scoped OHLCV bars and Decimal math.
    """

    def __init__(
        self,
        orb_bars: int = 3,
        min_breadth_ratio: Decimal = Decimal("0.50"),
        min_day_move_pct: Decimal = Decimal("1.20"),
        min_long_rel_vol: Decimal = Decimal("1.60"),
        min_short_rel_vol: Decimal = Decimal("1.50"),
        crude_spike_threshold_pct: Decimal = Decimal("1.50"),
        usdinr_spike_threshold_pct: Decimal = Decimal("0.25"),
    ) -> None:
        self.orb_bars = max(1, orb_bars)
        self.min_breadth_ratio = min_breadth_ratio
        self.min_day_move_pct = min_day_move_pct
        self.min_long_rel_vol = min_long_rel_vol
        self.min_short_rel_vol = min_short_rel_vol
        self.crude_spike_threshold_pct = crude_spike_threshold_pct
        self.usdinr_spike_threshold_pct = usdinr_spike_threshold_pct

    @staticmethod
    def _latest_session_df(df: pd.DataFrame) -> pd.DataFrame:
        if df is None or df.empty:
            return pd.DataFrame()
        if "session_date" in df.columns:
            latest_session = df["session_date"].iloc[-1]
            return df[df["session_date"] == latest_session].reset_index(drop=True)
        if "ts" in df.columns:
            ts_series = pd.to_datetime(df["ts"])
            latest_date = ts_series.dt.date.iloc[-1]
            return df[ts_series.dt.date == latest_date].reset_index(drop=True)
        return df.reset_index(drop=True)

    def detect_movements(
        self,
        ohlcv_by_symbol: dict[str, pd.DataFrame],
        news_flags_by_symbol: dict[str, str],
        token_by_symbol: dict[str, str] | None = None,
        brent_crude_change_pct: Decimal | float = Decimal("0.0"),
        usdinr_change_pct: Decimal | float = Decimal("0.0"),
        exchange: str = "NSE",
    ) -> list[IntradayMovementSignal]:
        crude_chg = _to_dec(brent_crude_change_pct) or Decimal("0")
        inr_chg = _to_dec(usdinr_change_pct) or Decimal("0")
        tokens = token_by_symbol or {}
        signals: list[IntradayMovementSignal] = []

        for sector, members in NIFTY200_SECTORS.items():
            bull_catalysts = [m for m in members if news_flags_by_symbol.get(m) == "BULLISH_CATALYST"]
            bear_catalysts = [m for m in members if news_flags_by_symbol.get(m) == "BEARISH_CATALYST"]

            session_slices: dict[str, pd.DataFrame] = {}
            advancing = 0
            declining = 0
            valid_count = 0

            for sym in members:
                sdf = self._latest_session_df(ohlcv_by_symbol.get(sym))
                if sdf.empty or len(sdf) <= self.orb_bars:
                    continue
                session_slices[sym] = sdf

                day_open = _to_dec(sdf.iloc[0].get("open"))
                last_close = _to_dec(sdf.iloc[-1].get("close"))
                last_vwap = _to_dec(sdf.iloc[-1].get("vwap"))
                if day_open is None or day_open <= Decimal("0") or last_close is None or last_vwap is None:
                    continue

                valid_count += 1
                day_chg_pct = ((last_close - day_open) / day_open) * Decimal("100")
                if last_close > last_vwap and day_chg_pct >= self.min_day_move_pct:
                    advancing += 1
                elif last_close < last_vwap and day_chg_pct <= -self.min_day_move_pct:
                    declining += 1

            if valid_count == 0:
                continue

            bull_breadth = Decimal(advancing) / Decimal(valid_count)
            bear_breadth = Decimal(declining) / Decimal(valid_count)

            has_sector_tailwind = (
                len(bull_catalysts) >= 1
                or bull_breadth >= self.min_breadth_ratio
                or (sector in INR_WEAKNESS_TAILWIND_SECTORS and inr_chg >= self.usdinr_spike_threshold_pct)
            )
            has_macro_drag = (
                bear_breadth >= self.min_breadth_ratio
                or (sector in CRUDE_SPIKE_DRAG_SECTORS and crude_chg >= self.crude_spike_threshold_pct)
            )

            for sym, sdf in session_slices.items():
                flag = news_flags_by_symbol.get(sym, "")
                last = sdf.iloc[-1]
                close = _to_dec(last.get("close"))
                vwap = _to_dec(last.get("vwap"))
                atr = _to_dec(last.get("atr14"))
                rel_vol = _to_dec(last.get("rel_vol"))

                orb_highs = [_to_dec(h) for h in sdf.iloc[: self.orb_bars]["high"]]
                orb_lows = [_to_dec(l) for l in sdf.iloc[: self.orb_bars]["low"]]
                if (
                    close is None
                    or vwap is None
                    or atr is None
                    or atr <= Decimal("0")
                    or rel_vol is None
                    or any(h is None for h in orb_highs)
                    or any(l is None for l in orb_lows)
                ):
                    continue

                orb_high = max(h for h in orb_highs if h is not None)
                orb_low = min(l for l in orb_lows if l is not None)
                bar_ts = str(last["ts"]) if "ts" in last and pd.notna(last["ts"]) else ""
                tok = tokens.get(sym, "")

                if has_sector_tailwind and flag not in ("EVENT_RISK_BLOCK", "BEARISH_CATALYST"):
                    if close > orb_high and close > vwap and rel_vol >= self.min_long_rel_vol:
                        sl = _q2(max(vwap - Decimal("0.30") * atr, close - Decimal("1.20") * atr))
                        if sl < close:
                            risk = close - sl
                            tp = _q2(close + Decimal("2.50") * risk)
                            conf = min(
                                Decimal("0.94"),
                                _q2(Decimal("0.70") + Decimal("0.10") * Decimal(len(bull_catalysts))),
                            )
                            driver = (
                                f"Peer catalyst ({', '.join(bull_catalysts)})"
                                if bull_catalysts
                                else f"Sector breadth {bull_breadth:.0%} & FX tailwind"
                            )
                            signals.append(
                                IntradayMovementSignal(
                                    symbol=sym,
                                    sector=sector,
                                    exchange=exchange,
                                    token=tok,
                                    bar_ts=bar_ts,
                                    side="BUY",
                                    strategy_name="SECTOR_SYMPATHY_ORB",
                                    entry_price=_q2(close),
                                    stop_loss=sl,
                                    target_price=tp,
                                    confidence=conf,
                                    reason=f"{driver}; {sym} broke ORB high Rs {orb_high:.2f} on {rel_vol:.1f}x vol.",
                                )
                            )
                            continue

                if has_macro_drag and flag != "EVENT_RISK_BLOCK":
                    if close < orb_low and close < vwap and rel_vol >= self.min_short_rel_vol:
                        sl = _q2(min(vwap + Decimal("0.30") * atr, close + Decimal("1.20") * atr))
                        if sl > close:
                            risk = sl - close
                            tp = _q2(close - Decimal("2.20") * risk)
                            conf = Decimal("0.82") if bear_catalysts else Decimal("0.76")
                            signals.append(
                                IntradayMovementSignal(
                                    symbol=sym,
                                    sector=sector,
                                    exchange=exchange,
                                    token=tok,
                                    bar_ts=bar_ts,
                                    side="SELL",
                                    strategy_name="MACRO_VWAP_BREAKDOWN",
                                    entry_price=_q2(close),
                                    stop_loss=sl,
                                    target_price=tp,
                                    confidence=conf,
                                    reason=(
                                        f"{sector} weakness (breadth {bear_breadth:.0%} down, "
                                        f"Brent {crude_chg:+.1f}%); {sym} broke ORB low Rs {orb_low:.2f}."
                                    ),
                                )
                            )

        return signals
