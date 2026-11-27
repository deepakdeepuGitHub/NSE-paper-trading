from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP, ROUND_DOWN


def vix_slippage_multiplier(india_vix: Decimal | None) -> Decimal:
    """Widens modeled slippage during elevated India VIX regimes to reflect wider bid-ask spreads."""
    if india_vix is None or india_vix <= Decimal("15"):
        return Decimal("1.00")
    if india_vix <= Decimal("20"):
        return Decimal("1.25")
    if india_vix <= Decimal("25"):
        return Decimal("1.50")
    return Decimal("2.00")


def apply_slippage_and_round(
    raw_price: Decimal,
    order_action: str,  # "BUY" or "SELL"
    segment: str = "EQ_INTRADAY",
    eq_slippage_bps: Decimal = Decimal("5"),
    opt_slippage_flat: Decimal = Decimal("0.75"),
    tick_size: Decimal = Decimal("0.05"),
    india_vix: Decimal | None = None,
) -> Decimal:
    """
    (#8, #9) Applies adverse slippage on BOTH entries and exits:
    - Options (`NFO_OPTIONS`, `BFO_OPTIONS`): flat ₹0.75 per unit adverse slippage.
    - Equities (`EQ_INTRADAY`): 5 bps adverse slippage.
    Rounds to valid exchange tick (₹0.05) using ROUND_HALF_UP.
    """
    slip_mult = vix_slippage_multiplier(india_vix)
    if segment in ("NFO_OPTIONS", "BFO_OPTIONS"):
        eff_opt_slip = opt_slippage_flat * slip_mult
        if order_action == "BUY":
            slipped = raw_price + eff_opt_slip
        elif order_action == "SELL":
            slipped = max(tick_size, raw_price - eff_opt_slip)
        else:
            raise ValueError(f"Invalid order_action: {order_action}")
    else:
        bps_frac = (eq_slippage_bps * slip_mult) / Decimal("10000")
        if order_action == "BUY":
            slipped = raw_price * (Decimal("1") + bps_frac)
        elif order_action == "SELL":
            slipped = raw_price * (Decimal("1") - bps_frac)
        else:
            raise ValueError(f"Invalid order_action: {order_action}")

    ticks = (slipped / tick_size).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return (ticks * tick_size).quantize(Decimal("0.05"))


def calculate_leg_charges(
    segment: str,      # "EQ_INTRADAY" | "NFO_OPTIONS" | "BFO_OPTIONS"
    order_action: str, # "BUY" | "SELL"
    turnover: Decimal,
    num_orders: int = 1,
) -> dict[str, Decimal]:
    """
    (#6, #7, #15, #16, #17) Statutory charges for a SINGLE leg (entry OR exit)
    rounded to paise (0.01) so multi-leg partial exits never double-count entry charges.
    """
    if turnover <= Decimal("0") or num_orders <= 0:
        zero = Decimal("0.00")
        return {"brokerage": zero, "stt": zero, "txn_charges": zero, "stamp_duty": zero, "sebi_fees": zero, "gst": zero, "total_charges": zero}

    is_buy = order_action == "BUY"
    is_sell = order_action == "SELL"

    if segment == "EQ_INTRADAY":
        per_order_val = turnover / Decimal(num_orders)
        brokerage = min(Decimal("20"), per_order_val * Decimal("0.0003")) * Decimal(num_orders)
        stt = (turnover * Decimal("0.00025")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if is_sell else Decimal("0.00")
        txn_charges = turnover * Decimal("0.0000322")
        stamp_duty = (turnover * Decimal("0.00003")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if is_buy else Decimal("0.00")
        ipft = turnover * Decimal("0.000001")
    elif segment in ("NFO_OPTIONS", "BFO_OPTIONS"):
        brokerage = Decimal("20") * Decimal(num_orders)
        stt = (turnover * Decimal("0.001")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if is_sell else Decimal("0.00")
        txn_rate = Decimal("0.0003503") if segment == "NFO_OPTIONS" else Decimal("0.000325")
        txn_charges = turnover * txn_rate
        stamp_duty = (turnover * Decimal("0.00003")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if is_buy else Decimal("0.00")
        ipft = turnover * Decimal("0.000005")
    else:
        raise ValueError(f"Unsupported segment: {segment}")

    sebi_fees = turnover * Decimal("0.000001")
    gst = (brokerage + txn_charges + sebi_fees) * Decimal("0.18")
    total = (brokerage + stt + txn_charges + stamp_duty + sebi_fees + ipft + gst).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    return {
        "brokerage": brokerage.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
        "stt": stt,
        "txn_charges": txn_charges.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
        "stamp_duty": stamp_duty,
        "sebi_fees": sebi_fees.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
        "gst": gst.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
        "total_charges": total,
    }


def estimate_charges(
    segment: str,
    buy_value: Decimal,
    sell_value: Decimal,
    num_orders: int = 2,
) -> dict[str, Decimal]:
    """(#1) Backward-compatible round-trip charge estimator exported by engine_v2."""
    buy_c = calculate_leg_charges(segment, "BUY", buy_value, max(1, num_orders // 2))
    sell_c = calculate_leg_charges(segment, "SELL", sell_value, max(1, num_orders - max(1, num_orders // 2)))
    return {
        k: (buy_c[k] + sell_c[k]).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        for k in buy_c
    }


def vix_risk_multiplier(india_vix: Decimal | None) -> Decimal:
    """(#12) Scales risk allocation down during elevated volatility regimes."""
    if india_vix is None or india_vix <= Decimal("15"):
        return Decimal("1.00")
    if india_vix <= Decimal("20"):
        return Decimal("0.75")
    if india_vix <= Decimal("25"):
        return Decimal("0.50")
    return Decimal("0.25")


def compute_position_qty(
    current_equity: Decimal,
    entry_price: Decimal,
    sl_price: Decimal,
    risk_pct: Decimal = Decimal("0.01"),
    lot_size: int = 1,
    india_vix: Decimal | None = None,
) -> int:
    """(#11, #12, #19) Dynamic sizing from live current_equity * VIX multiplier in whole lot multiples."""
    per_unit_risk = abs(entry_price - sl_price)
    if current_equity <= Decimal("0") or per_unit_risk <= Decimal("0"):
        return 0

    effective_risk_pct = risk_pct * vix_risk_multiplier(india_vix)
    risk_budget = current_equity * effective_risk_pct
    raw_units = int((risk_budget / per_unit_risk).to_integral_value(rounding=ROUND_DOWN))
    if lot_size <= 1:
        return max(0, raw_units)
    lots = raw_units // lot_size
    return lots * lot_size


def split_three_target_lots(total_qty: int, lot_size: int) -> tuple[int, int, int]:
    """(#5, #11) Splits total_qty into lot-aligned (tp1_qty, tp2_qty, tp3_qty) ~33% / 33% / 34%."""
    lot = max(1, lot_size)
    lots = total_qty // lot
    if lots <= 0:
        return 0, 0, 0
    if lots == 1:
        return 0, 0, lot
    if lots == 2:
        return lot, 0, lot
    q1_lots = lots // 3
    q2_lots = lots // 3
    q3_lots = lots - q1_lots - q2_lots
    return q1_lots * lot, q2_lots * lot, q3_lots * lot
