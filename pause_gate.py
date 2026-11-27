from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class PositionOutcome:
    position_id: int
    net_pnl: Decimal
    r_multiple: Decimal


def evaluate_strategy_gate(
    position_outcomes: list[PositionOutcome],
    window_size: int = 30,
    min_expectancy_r: Decimal = Decimal("0.10"),
    min_profit_factor: Decimal = Decimal("1.15"),
) -> tuple[bool, bool, str]:
    """
    (#4, #10) Evaluates rolling 30-POSITION Expectancy (in R) and Profit Factor.
    Paused strategies continue in SHADOW mode (`run_shadow=True`) so organic recovery
    automatically re-enables live execution.
    """
    n = len(position_outcomes)
    if n < window_size:
        return True, False, f"WARMUP ({n}/{window_size})"

    window = position_outcomes[-window_size:]
    total_r = sum((p.r_multiple for p in window), Decimal("0"))
    expectancy_r = (total_r / Decimal(window_size)).quantize(Decimal("0.001"))

    gross_wins = sum((p.net_pnl for p in window if p.net_pnl > 0), Decimal("0"))
    gross_losses = sum((abs(p.net_pnl) for p in window if p.net_pnl < 0), Decimal("0"))

    if gross_losses == Decimal("0"):
        profit_factor = Decimal("99.99") if gross_wins > 0 else Decimal("0.00")
    else:
        profit_factor = (gross_wins / gross_losses).quantize(Decimal("0.01"))

    if expectancy_r < min_expectancy_r or profit_factor < min_profit_factor:
        return (
            False,
            True,
            f"PAUSED_SHADOW (E={expectancy_r}R < {min_expectancy_r}R or PF={profit_factor} < {min_profit_factor})",
        )

    return True, False, f"ACTIVE (E={expectancy_r}R, PF={profit_factor})"
