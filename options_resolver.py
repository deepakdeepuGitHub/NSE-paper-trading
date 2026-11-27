from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP

STRIKE_STEPS: dict[str, Decimal] = {
    "NIFTY": Decimal("50"),
    "BANKNIFTY": Decimal("100"),
    "FINNIFTY": Decimal("50"),
    "MIDCPNIFTY": Decimal("25"),
    "SENSEX": Decimal("100"),  # (#13)
}

OPTION_EXCHANGE: dict[str, str] = {
    "NIFTY": "NFO",
    "BANKNIFTY": "NFO",
    "FINNIFTY": "NFO",
    "MIDCPNIFTY": "NFO",
    "SENSEX": "BFO",
}


def resolve_option_strike(
    underlying: str,
    spot_price: Decimal,
    side: str,
    is_expiry_day: bool = False,
) -> tuple[Decimal, str, str]:
    """(#10, #13) Selects ATM on expiry days, or 1-strike ITM on non-expiry days."""
    sym = underlying.upper()
    if sym not in STRIKE_STEPS:
        raise ValueError(f"Unsupported option underlying: {underlying}")

    step = STRIKE_STEPS[sym]
    exchange = OPTION_EXCHANGE[sym]
    atm = (spot_price / step).quantize(Decimal("1"), rounding=ROUND_HALF_UP) * step

    if side == "LONG":
        strike = atm if is_expiry_day else (atm - step)
        return strike, "CE", exchange
    if side == "SHORT":
        strike = atm if is_expiry_day else (atm + step)
        return strike, "PE", exchange
    raise ValueError(f"Invalid side: {side}")
