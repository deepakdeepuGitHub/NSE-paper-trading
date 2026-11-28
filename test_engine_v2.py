from __future__ import annotations

import asyncio
import os
import tempfile
import unittest
from decimal import Decimal
from zoneinfo import ZoneInfo

from db import SingleWriterDB, from_paise
from cost_calculator import (
    apply_slippage_and_round,
    calculate_leg_charges,
    split_three_target_lots,
)
from options_resolver import resolve_option_strike
from pause_gate import PositionOutcome, evaluate_strategy_gate
from engine_v2 import EngineV2, LiveTickManager, force_square_off

IST = ZoneInfo("Asia/Kolkata")


class TestIntegratedEngineV2(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "paper_v2.db")
        self.schema_path = os.path.join(os.path.dirname(__file__), "schema.sql")
        self.db = SingleWriterDB(self.db_path)
        await self.db.start(self.schema_path, Decimal("10000000.00"))
        self.engine = EngineV2(self.db, enforce_market_calendar=False)

    async def asyncTearDown(self) -> None:
        await self.db.stop()
        self.tmp.cleanup()

    def test_paise_stt_and_option_slippage(self) -> None:
        sell_chg = calculate_leg_charges("EQ_INTRADAY", "SELL", Decimal("101000"))
        self.assertEqual(sell_chg["stt"], Decimal("25.25"))
        buy_chg = calculate_leg_charges("EQ_INTRADAY", "BUY", Decimal("110000"))
        self.assertEqual(buy_chg["stamp_duty"], Decimal("3.30"))
        self.assertEqual(apply_slippage_and_round(Decimal("200.00"), "BUY", "NFO_OPTIONS"), Decimal("200.75"))
        self.assertEqual(apply_slippage_and_round(Decimal("200.00"), "SELL", "NFO_OPTIONS"), Decimal("199.25"))

    def test_sensex_and_expiry_atm_resolver(self) -> None:
        self.assertEqual(resolve_option_strike("SENSEX", Decimal("79140"), "LONG", False), (Decimal("79000"), "CE", "BFO"))
        self.assertEqual(resolve_option_strike("SENSEX", Decimal("79140"), "LONG", True), (Decimal("79100"), "CE", "BFO"))

    def test_expectancy_pause_gate_and_shadow_reenable(self) -> None:
        outcomes = []
        for i in range(30):
            if i % 3 == 0:
                outcomes.append(PositionOutcome(i, Decimal("30000"), Decimal("3.0")))
            else:
                outcomes.append(PositionOutcome(i, Decimal("-10000"), Decimal("-1.0")))
        enabled, shadow, _ = evaluate_strategy_gate(outcomes)
        self.assertTrue(enabled)
        self.assertFalse(shadow)

        bad = [PositionOutcome(i, Decimal("-10000"), Decimal("-1.0")) for i in range(30)]
        enabled2, shadow2, _ = evaluate_strategy_gate(bad)
        self.assertFalse(enabled2)
        self.assertTrue(shadow2)

    async def test_three_target_ladder_tick_fills_and_single_entry_charge(self) -> None:
        pos_id = await self.engine.submit_signal(
            strategy_id="STRAT_OPT",
            segment="NFO_OPTIONS",
            exchange="NFO",
            symbol="NIFTY26NOV24000CE",
            token="55001",
            side="LONG",
            bar_ts="2026-11-26T09:30:00+05:30",
            raw_entry=Decimal("200.00"),
            sl_price=Decimal("180.00"),
            tp1_price=Decimal("240.00"),
            tp2_price=Decimal("280.00"),
            tp3_price=Decimal("320.00"),
            lot_size=75,
        )
        self.assertIsNotNone(pos_id)

        async def _get_pos(conn):
            return await self.engine._adapter(conn).fetchone("SELECT * FROM open_positions WHERE id = ?", (pos_id,))
        pos = await self.db.run_tx(_get_pos)
        self.assertEqual(pos["initial_qty"] % 75, 0)
        q1, q2, q3 = split_three_target_lots(pos["initial_qty"], 75)
        self.assertEqual(q1 + q2 + q3, pos["initial_qty"])

        await asyncio.gather(
            self.engine.process_tick("NFO", "55001", Decimal("242.00")),
            self.engine.process_tick("NFO", "55001", Decimal("242.50")),
        )
        pos_after_tp1 = await self.db.run_tx(_get_pos)
        self.assertEqual(pos_after_tp1["tp1_done"], 1)
        self.assertEqual(pos_after_tp1["remaining_qty"], pos["initial_qty"] - q1)
        self.assertEqual(pos_after_tp1["sl_price_paise"], pos["entry_price_paise"])

        await self.engine.process_tick("NFO", "55001", Decimal("283.00"))
        pos_after_tp2 = await self.db.run_tx(_get_pos)
        self.assertEqual(pos_after_tp2["tp2_done"], 1)
        self.assertEqual(pos_after_tp2["remaining_qty"], q3)
        self.assertEqual(pos_after_tp2["sl_price_paise"], pos["tp1_price_paise"])

        await self.engine.process_tick("NFO", "55001", Decimal("325.00"))
        pos_final = await self.db.run_tx(_get_pos)
        self.assertEqual(pos_final["status"], "CLOSED")
        self.assertEqual(pos_final["exit_reason"], "TP3_HIT")

        async def _get_trades(conn):
            return await self.engine._adapter(conn).fetchall("SELECT * FROM completed_trades WHERE position_id = ? ORDER BY id", (pos_id,))
        trades = await self.db.run_tx(_get_trades)
        self.assertEqual(len(trades), 3)
        self.assertEqual(from_paise(trades[0]["exit_price_paise"]), Decimal("241.25"))

    async def test_1_lot_ladder_and_force_square_off(self) -> None:
        pos_id = await self.engine.submit_signal(
            strategy_id="STRAT_1LOT",
            segment="NFO_OPTIONS",
            exchange="NFO",
            symbol="NIFTY26NOV24100CE",
            token="55002",
            side="LONG",
            bar_ts="2026-11-26T09:35:00+05:30",
            raw_entry=Decimal("200.00"),
            sl_price=Decimal("100.00"),
            lot_size=1000,
        )
        self.assertIsNone(pos_id)

        pos_id = await self.engine.submit_signal(
            strategy_id="STRAT_1LOT",
            segment="NFO_OPTIONS",
            exchange="NFO",
            symbol="NIFTY26NOV24100CE",
            token="55002",
            side="LONG",
            bar_ts="2026-11-26T09:40:00+05:30",
            raw_entry=Decimal("200.00"),
            sl_price=Decimal("100.00"),
            lot_size=500,
        )
        self.assertIsNotNone(pos_id)

        mgr = LiveTickManager(self.engine)
        await mgr.on_tick({"exchange": "NFO", "token": "55002", "ltp": "410.00"})
        await mgr.on_tick({"exchange": "NFO", "token": "55002", "ltp": "610.00"})

        closed = await force_square_off(self.engine)
        self.assertEqual(closed, 1)



    async def test_sector_rotation_sympathy_and_macro_drag(self) -> None:
        import pandas as pd
        from sector_rotation import SectorRotationDetector

        def make_session_bars(prices: list[tuple[float, float, float, float, float, float]], session: str) -> pd.DataFrame:
            rows = []
            for idx, (o, h, l, c, vwap, rvol) in enumerate(prices):
                rows.append({
                    "session_date": session,
                    "ts": f"{session}T09:{15 + idx * 5:02d}:00+05:30",
                    "open": o,
                    "high": h,
                    "low": l,
                    "close": c,
                    "vwap": vwap,
                    "atr14": 12.0,
                    "rel_vol": rvol,
                })
            return pd.DataFrame(rows)

        # Prior day noise + today IT sympathy breakout (WIPRO catalyst -> HCLTECH breakout)
        prior_day = make_session_bars([(1600, 1610, 1590, 1595, 1600, 1.0)] * 4, "2026-11-26")
        today_hcl = make_session_bars(
            [
                (1500, 1510, 1495, 1505, 1502, 1.1),
                (1505, 1514, 1500, 1512, 1506, 1.2),
                (1512, 1515, 1504, 1510, 1508, 1.1),
                (1510, 1532, 1509, 1530, 1514, 1.9),
            ],
            "2026-11-27",
        )
        today_asian = make_session_bars(
            [
                (2800, 2805, 2785, 2790, 2795, 1.1),
                (2790, 2792, 2778, 2780, 2788, 1.2),
                (2780, 2784, 2775, 2777, 2784, 1.1),
                (2777, 2778, 2745, 2748, 2775, 1.8),
            ],
            "2026-11-27",
        )

        detector = SectorRotationDetector()
        sigs = detector.detect_movements(
            ohlcv_by_symbol={
                "HCLTECH": pd.concat([prior_day, today_hcl], ignore_index=True),
                "ASIANPAINT": today_asian,
            },
            news_flags_by_symbol={"WIPRO": "BULLISH_CATALYST"},
            token_by_symbol={"HCLTECH": "7229", "ASIANPAINT": "236"},
            brent_crude_change_pct=Decimal("1.8"),
        )
        by_sym = {s.symbol: s for s in sigs}
        self.assertIn("HCLTECH", by_sym)
        self.assertEqual(by_sym["HCLTECH"].side, "BUY")
        self.assertIn("ASIANPAINT", by_sym)
        self.assertEqual(by_sym["ASIANPAINT"].side, "SELL")

        pos_id = await self.engine.submit_sector_signal(by_sym["HCLTECH"])
        self.assertIsNotNone(pos_id)



    def test_nse_desk_stabilizer_and_fastapi(self) -> None:
        from nse_desk.app.stabilizer import PortfolioStabilizer, calc_nse_charges_decimal, get_nse_monthly_expiry, is_physical_delivery_cutoff
        from datetime import date

        stab = PortfolioStabilizer(Decimal("1000000.00"), Decimal("0.50"), max_per_sector=2, max_per_underlying=1)
        g1 = stab.evaluate(Decimal("16000.00"), 0)
        self.assertEqual(g1.mtm_floor, Decimal("8000.00"))
        self.assertFalse(g1.halted)

        g2 = stab.evaluate(Decimal("7500.00"), 0)
        self.assertTrue(g2.halted)

        ok, _ = stab.check_concentration("HCLTECH", "IT", [{"base_symbol": "TCS", "sector": "IT"}])
        self.assertTrue(ok)
        ok_dup, _ = stab.check_concentration("TCS", "IT", [{"base_symbol": "TCS", "sector": "IT"}])
        self.assertFalse(ok_dup)

        chg = calc_nse_charges_decimal("INTRADAY_EQ", "SELL", 100, Decimal("1010.00"))
        self.assertGreater(chg, Decimal("0.00"))

        exp_nov_2026 = get_nse_monthly_expiry(2026, 11)
        self.assertEqual(exp_nov_2026, date(2026, 11, 23))
        self.assertTrue(is_physical_delivery_cutoff(date(2026, 11, 20), exp_nov_2026, is_index=False))
        self.assertFalse(is_physical_delivery_cutoff(date(2026, 11, 20), exp_nov_2026, is_index=True))


    def test_replay_uses_isolated_paper_database(self) -> None:
        from nse_desk.app.main import run_replay_stress_test

        result = run_replay_stress_test()
        self.assertEqual(result, {"status": "REPLAY_COMPLETE", "trades_simulated": 5})


    def test_angel_one_feed_helpers_and_missing_credentials(self) -> None:
        from nse_desk.app.market_data import AngelOneMarketFeed, _totp_at, resolve_angel_symbol_tokens

        self.assertEqual(_totp_at("GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ", 59), "287082")
        tokens, missing = resolve_angel_symbol_tokens(
            [
                {"exch_seg": "NSE", "symbol": "RELIANCE-EQ", "token": "2885"},
                {"exch_seg": "NSE", "symbol": "Nifty 50", "name": "Nifty 50", "instrumenttype": "AMXIDX", "token": "99926000"},
                {"exch_seg": "NFO", "symbol": "TCS-EQ", "token": "999"},
            ],
            ["RELIANCE", "NIFTY", "TCS"],
        )
        self.assertEqual(tokens, {"RELIANCE": "2885", "NIFTY": "99926000"})
        self.assertEqual(missing, ["TCS"])

        feed = AngelOneMarketFeed(
            symbols=["RELIANCE"],
            poll_seconds=15,
            api_key="",
            client_code="",
            pin="",
            totp_secret="",
            client_public_ip="",
        )
        status = feed.poll()
        self.assertFalse(status["enabled"])
        self.assertFalse(status["connected"])
        self.assertIn("ANGEL_API_KEY", status["last_error"])



    def test_sector_rotation_bridge_and_pine_schema(self) -> None:
        import ast
        from pathlib import Path
        import pandas as pd
        from nse_desk.app.rotation_bridge import extract_news_catalysts, run_sector_rotation_cycle

        flags, brent = extract_news_catalysts(["Wipro deal win rally; Brent crude spike pushes oil higher"])
        self.assertEqual(flags.get("WIPRO"), "BULLISH_CATALYST")
        self.assertEqual(brent, Decimal("1.80"))

        today_str = "2026-11-27"
        def _bars(rows):
            return pd.DataFrame([
                {"session_date": today_str, "ts": f"{today_str}T09:{15+i*5:02d}:00+05:30",
                 "open": o, "high": h, "low": l, "close": c, "vwap": v, "atr14": 12.0, "rel_vol": rv}
                for i, (o, h, l, c, v, rv) in enumerate(rows)
            ])

        executed = []
        res = run_sector_rotation_cycle(
            db=None,  # type: ignore[arg-type]
            ohlcv_by_symbol={
                "HCLTECH": _bars([(1500, 1510, 1495, 1505, 1502, 1.1), (1505, 1514, 1500, 1512, 1506, 1.2), (1512, 1515, 1504, 1510, 1508, 1.1), (1510, 1532, 1509, 1530, 1514, 1.9)]),
                "ASIANPAINT": _bars([(2800, 2805, 2785, 2790, 2795, 1.1), (2790, 2792, 2778, 2780, 2788, 1.2), (2780, 2784, 2775, 2777, 2784, 1.1), (2777, 2778, 2745, 2748, 2775, 1.8)]),
            },
            headlines=["Wipro deal win rally; Brent crude spike pushes oil higher"],
            order_executor=lambda sig: executed.append((sig.symbol, sig.side)) or {"status": "EXECUTED"},
        )
        self.assertEqual(res["signals_detected"], 2)
        self.assertEqual(executed, [("HCLTECH", "BUY"), ("ASIANPAINT", "SELL")])

        # Verify syntax of nse_desk/app/main.py & Pine Script v6 webhook emitter
        main_src = (Path(__file__).resolve().parent / "nse_desk" / "app" / "main.py").read_text(encoding="utf-8")
        ast.parse(main_src)
        self.assertIn("/runs/sector-rotation", main_src)
        self.assertIn("job_scheduled_sector_rotation", main_src)

        pine_txt = (Path(__file__).resolve().parent / "nse_desk" / "tv_nse_desk_webhook_v6.pine").read_text(encoding="utf-8")
        self.assertIn("//@version=6", pine_txt)
        self.assertIn("alert.freq_once_per_bar_close", pine_txt)
        for key in ('"secret"', '"symbol"', '"sector"', '"product_type"', '"side"', '"strategy_name"', '"entry_price"', '"stop_loss"', '"target_price"'):
            self.assertIn(key, pine_txt)



    async def test_vix_heartbeat_regime_and_ws_tca(self) -> None:
        from datetime import datetime, timedelta
        import pandas as pd
        from cost_calculator import apply_slippage_and_round, vix_risk_multiplier, vix_slippage_multiplier
        from nse_desk.app.stabilizer import FeedHeartbeatGuard, PortfolioStabilizer
        from nse_desk.app.regime_filter import evaluate_daily_regime
        from nse_desk.app.ws_router import AsyncWebSocketTickRouter, PostTradeTcaAuditor

        # 1. Dynamic VIX risk & slippage multipliers
        self.assertEqual(vix_risk_multiplier(Decimal("13.5")), Decimal("1.00"))
        self.assertEqual(vix_risk_multiplier(Decimal("22.0")), Decimal("0.50"))
        self.assertEqual(vix_slippage_multiplier(Decimal("26.5")), Decimal("2.00"))
        self.assertEqual(
            apply_slippage_and_round(Decimal("200.00"), "BUY", "NFO_OPTIONS", india_vix=Decimal("26.5")),
            Decimal("201.50"),
        )

        stab = PortfolioStabilizer(Decimal("1000000.00"), Decimal("0.50"))
        g_high_vix = stab.evaluate(Decimal("0.00"), 0, india_vix=Decimal("22.0"))
        self.assertEqual(g_high_vix.active_risk_pct, Decimal("0.25"))

        # 2. Feed heartbeat circuit breaker
        hb = FeedHeartbeatGuard(max_stale_seconds=5.0)
        t0 = datetime(2026, 11, 27, 10, 0, 0, tzinfo=IST)
        self.assertFalse(hb.is_healthy(t0)[0])
        hb.beat(t0)
        self.assertTrue(hb.is_healthy(t0 + timedelta(seconds=3))[0])
        self.assertFalse(hb.is_healthy(t0 + timedelta(seconds=6))[0])

        # 3. Multi-timeframe daily regime filter
        closes = [1000 + i * 5 for i in range(55)]
        daily_up = pd.DataFrame({
            "high": [c + 8 for c in closes],
            "low": [c - 6 for c in closes],
            "close": closes,
        })
        reg_buy = evaluate_daily_regime(daily_up, "BUY")
        reg_sell = evaluate_daily_regime(daily_up, "SELL")
        self.assertEqual(reg_buy.regime, "UPTREND")
        self.assertTrue(reg_buy.aligned)
        self.assertFalse(reg_sell.aligned)

        # 4. Async WebSocket router latency profiler + Post-Trade TCA Auditor
        received = []
        async def _on_tick(pkt: dict) -> None:
            received.append(pkt["symbol"])

        router = AsyncWebSocketTickRouter("wss://example.invalid/ticks", on_tick=_on_tick, on_heartbeat=hb.beat)
        ms = await router.process_raw_packet('{"symbol":"HCLTECH","ltp":1530.5}', lambda: t0 + timedelta(seconds=10))
        self.assertEqual(received, ["HCLTECH"])
        self.assertGreaterEqual(ms, 0.0)
        self.assertEqual(router.profiler.summary()["count"], 1)

        tca = PostTradeTcaAuditor()
        rec = tca.audit_fill(
            trade_id=1,
            symbol="HCLTECH",
            side="BUY",
            qty=100,
            expected_price=Decimal("1530.00"),
            actual_fill_price=Decimal("1531.10"),
            modeled_slippage_per_unit=Decimal("0.75"),
            routing_latency_ms=ms,
        )
        self.assertEqual(rec.realized_slippage_rs, Decimal("110.00"))
        self.assertEqual(rec.modeled_slippage_rs, Decimal("75.00"))
        self.assertEqual(rec.slippage_drift_rs, Decimal("35.00"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
