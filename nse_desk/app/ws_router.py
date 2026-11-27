from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
import json
import time
from typing import Awaitable, Callable


def _q2(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


@dataclass
class LatencyProfiler:
    """Tracks sub-second tick-to-order routing latency in milliseconds (p50, p95, max)."""

    samples_ms: list[float] = field(default_factory=list)

    def record_ms(self, elapsed_ms: float) -> None:
        self.samples_ms.append(round(elapsed_ms, 3))

    def summary(self) -> dict[str, float | int]:
        if not self.samples_ms:
            return {"count": 0, "p50_ms": 0.0, "p95_ms": 0.0, "max_ms": 0.0}
        ordered = sorted(self.samples_ms)
        n = len(ordered)
        p50 = ordered[int(0.50 * (n - 1))]
        p95 = ordered[int(0.95 * (n - 1))]
        return {
            "count": n,
            "p50_ms": p50,
            "p95_ms": p95,
            "max_ms": ordered[-1],
        }


@dataclass(frozen=True)
class TcaAuditRecord:
    trade_id: int
    symbol: str
    side: str
    qty: int
    expected_price: Decimal
    actual_fill_price: Decimal
    modeled_slippage_rs: Decimal
    realized_slippage_rs: Decimal
    slippage_drift_rs: Decimal
    routing_latency_ms: float


class PostTradeTcaAuditor:
    """Audits realized fill slippage vs modeled VIX-adjusted slippage and routing latency."""

    def __init__(self) -> None:
        self.records: list[TcaAuditRecord] = []

    def audit_fill(
        self,
        trade_id: int,
        symbol: str,
        side: str,
        qty: int,
        expected_price: Decimal,
        actual_fill_price: Decimal,
        modeled_slippage_per_unit: Decimal,
        routing_latency_ms: float,
    ) -> TcaAuditRecord:
        if side.upper() == "BUY":
            adverse_per_unit = actual_fill_price - expected_price
        else:
            adverse_per_unit = expected_price - actual_fill_price

        realized_rs = _q2(adverse_per_unit * Decimal(qty))
        modeled_rs = _q2(modeled_slippage_per_unit * Decimal(qty))
        drift_rs = _q2(realized_rs - modeled_rs)

        rec = TcaAuditRecord(
            trade_id=trade_id,
            symbol=symbol,
            side=side.upper(),
            qty=qty,
            expected_price=_q2(expected_price),
            actual_fill_price=_q2(actual_fill_price),
            modeled_slippage_rs=modeled_rs,
            realized_slippage_rs=realized_rs,
            slippage_drift_rs=drift_rs,
            routing_latency_ms=round(routing_latency_ms, 3),
        )
        self.records.append(rec)
        return rec

    def summary(self) -> dict[str, float | int]:
        if not self.records:
            return {"audited_trades": 0, "total_modeled_slippage_rs": 0.0, "total_realized_slippage_rs": 0.0, "net_slippage_drift_rs": 0.0}
        modeled = sum((r.modeled_slippage_rs for r in self.records), Decimal("0.00"))
        realized = sum((r.realized_slippage_rs for r in self.records), Decimal("0.00"))
        return {
            "audited_trades": len(self.records),
            "total_modeled_slippage_rs": float(_q2(modeled)),
            "total_realized_slippage_rs": float(_q2(realized)),
            "net_slippage_drift_rs": float(_q2(realized - modeled)),
        }


class AsyncWebSocketTickRouter:
    """
    Persistent WebSocket feed consumer with automatic exponential backoff reconnect,
    heartbeat timestamping, and sub-second tick-to-handler latency profiling.
    """

    def __init__(
        self,
        ws_url: str,
        on_tick: Callable[[dict], Awaitable[None]],
        on_heartbeat: Callable[[datetime], None] | None = None,
        profiler: LatencyProfiler | None = None,
    ) -> None:
        self.ws_url = ws_url
        self.on_tick = on_tick
        self.on_heartbeat = on_heartbeat
        self.profiler = profiler or LatencyProfiler()
        self._stop_event = asyncio.Event()

    async def process_raw_packet(self, raw_payload: str | bytes, now_fn: Callable[[], datetime]) -> float:
        t0 = time.perf_counter()
        if isinstance(raw_payload, bytes):
            raw_payload = raw_payload.decode("utf-8")
        packet = json.loads(raw_payload)
        if self.on_heartbeat is not None:
            self.on_heartbeat(now_fn())
        await self.on_tick(packet)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self.profiler.record_ms(elapsed_ms)
        return elapsed_ms

    async def run_forever(self, now_fn: Callable[[], datetime]) -> None:
        import websockets  # optional runtime dependency for live broker socket

        backoff = 0.5
        while not self._stop_event.is_set():
            try:
                async with websockets.connect(self.ws_url, ping_interval=10, ping_timeout=5) as ws:
                    backoff = 0.5
                    async for msg in ws:
                        if self._stop_event.is_set():
                            break
                        await self.process_raw_packet(msg, now_fn)
            except Exception:
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2.0, 10.0)

    def stop(self) -> None:
        self._stop_event.set()
