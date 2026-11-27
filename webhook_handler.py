from __future__ import annotations

import hashlib
import hmac
import os
from datetime import datetime
from decimal import Decimal
from typing import Any, Callable, Awaitable
from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel

from engine_v2 import EngineV2
from options_resolver import resolve_option_strike

router = APIRouter()
WEBHOOK_SECRET = os.getenv("TV_WEBHOOK_SECRET", "change-me-in-env")


class TVWebhookPayload(BaseModel):
    secret: str | None = None
    strategy_id: str
    segment: str = "EQ_INTRADAY"
    exchange: str = "NSE"
    symbol: str
    token: str | None = None
    side: str
    bar_ts: str
    entry_price: Decimal
    sl_price: Decimal
    tp1_price: Decimal | None = None
    tp2_price: Decimal | None = None
    tp3_price: Decimal | None = None
    is_expiry_day: bool = False


def verify_webhook_auth(body_bytes: bytes, payload_secret: str | None, x_signature: str | None) -> None:
    if payload_secret and hmac.compare_digest(payload_secret, WEBHOOK_SECRET):
        return
    if x_signature:
        expected = hmac.new(WEBHOOK_SECRET.encode("utf-8"), body_bytes, hashlib.sha256).hexdigest()
        if hmac.compare_digest(x_signature, expected):
            return
    raise HTTPException(status_code=401, detail="Invalid TradingView webhook secret/signature")


def build_webhook_router(
    engine: EngineV2,
    resolve_option_contract: Callable[[str, Decimal, str, bool], Awaitable[dict[str, Any]]],
    get_india_vix: Callable[[], Decimal | None],
) -> APIRouter:
    @router.post("/webhook/tradingview")
    async def tv_webhook(
        request: Request,
        payload: TVWebhookPayload,
        x_tv_signature: str | None = Header(default=None),
    ) -> dict[str, Any]:
        raw_body = await request.body()
        verify_webhook_auth(raw_body, payload.secret, x_tv_signature)

        bar_dt = datetime.fromisoformat(payload.bar_ts)
        vix = get_india_vix()

        if payload.segment in ("NFO_OPTIONS", "BFO_OPTIONS"):
            strike, opt_type, opt_exch = resolve_option_strike(
                payload.symbol, payload.entry_price, payload.side, is_expiry_day=payload.is_expiry_day
            )
            contract = await resolve_option_contract(payload.symbol, strike, opt_type, payload.is_expiry_day)
            live_prem = Decimal(str(contract["ltp"]))
            delta = Decimal("0.50") if payload.is_expiry_day else Decimal("0.55")
            und_risk = abs(payload.entry_price - payload.sl_price)
            opt_risk = max(Decimal("1.00"), (und_risk * delta).quantize(Decimal("0.05")))
            opt_sl = max(Decimal("0.05"), live_prem - opt_risk)

            pos_id = await engine.submit_signal(
                strategy_id=payload.strategy_id,
                segment=payload.segment,
                exchange=opt_exch,
                symbol=contract["symbol"],
                token=str(contract["token"]),
                side="LONG",
                bar_ts=payload.bar_ts,
                raw_entry=live_prem,
                sl_price=opt_sl,
                lot_size=int(contract["lot_size"]),
                india_vix=vix,
                signal_ts=bar_dt,
            )
        else:
            if not payload.token:
                raise HTTPException(status_code=400, detail="Equity webhook requires instrument token")
            pos_id = await engine.submit_signal(
                strategy_id=payload.strategy_id,
                segment="EQ_INTRADAY",
                exchange=payload.exchange,
                symbol=payload.symbol,
                token=payload.token,
                side=payload.side,
                bar_ts=payload.bar_ts,
                raw_entry=payload.entry_price,
                sl_price=payload.sl_price,
                tp1_price=payload.tp1_price,
                tp2_price=payload.tp2_price,
                tp3_price=payload.tp3_price,
                lot_size=1,
                india_vix=vix,
                signal_ts=bar_dt,
            )

        return {"status": "OPENED" if pos_id else "IGNORED", "position_id": pos_id}

    return router
