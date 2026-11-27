<<<<<<< HEAD
# NSE-paper-trading
paper trading
=======
# nifty200-paper-trader — Integrated v2 Release (All 14 Follow-Up Audit Fixes)

## Included Files (12 Files — Distinct from v1 Audit Patch)
1. `schema.sql` — Restores `open_positions`, `completed_trades`, and `execution_audit_log`, adds `lot_size`, 3-target ladder (`tp1`–`tp3`), `entry_charges_paise`, `r_multiple_bps`, `is_shadow`, and account circuit-breaker state.
2. `db.py` — `SingleWriterDB` with one persistent SQLite WAL connection drained sequentially via a single `asyncio.Queue` (supports `aiosqlite` and offline `sqlite3`).
3. `engine_v2.py` — Exports `EngineV2`, `LiveTickManager`, `force_square_off`, and `estimate_charges`; runs 3-target ladder, actual `ltp` tick exits, single entry-charge deduction, and audit logging.
4. `cost_calculator.py` — Paise-rounded STT (`25.25`) & stamp duty (`3.30`), flat `₹0.75/unit` option slippage (`5 bps` equity), VIX risk scaling, and lot-aligned `~33%/33%/34%` 3-target lot splitting.
5. `pause_gate.py` — Position-level rolling 30-position Expectancy (`E >= 0.10R`) and Profit Factor (`PF >= 1.15`) gate with `SHADOW` mode auto-recovery.
6. `guards.py` — India VIX scaling, 2% daily drawdown kill switch, 3-consecutive-SL halt, 5s latency guard, and 2026 NSE trading holiday calendar.
7. `options_resolver.py` — Adds `SENSEX` (`step=100`, `BFO`) and switches strike selection to `ATM` on expiry days.
8. `webhook_handler.py` — Authenticated FastAPI `/webhook/tradingview` endpoint (`TV_WEBHOOK_SECRET` / HMAC SHA-256).
9. `tv_intraday_webhook_v6.pine` — TradingView Pine Script v6 alert emitter carrying secret, `entry_price`, `sl_price`, and `tp1`–`tp3` levels.
10. `strategies_eq.py` — Wires `scan_kullamagi_orb`, `scan_vwap_reclaim`, and `scan_gap_and_go` to `candle_prep.py` with bidirectional `LONG`/`SHORT` support.
11. `candle_prep.py` — Closed-candle filter, session-resetting IST VWAP, today's true ORB, and prior-close Gap-and-Go.
12. `test_engine_v2.py` — Verified unit test suite (`python test_engine_v2.py`).

13. `sector_rotation.py` — Hardened `SectorRotationDetector` (`Decimal` math, session-isolated ORB/day-open, mutual exclusion per pass, and `EngineV2.submit_sector_signal` bridge) covering IT, Exchange/Fintech, Paints/Crude-Sensitive, Auto, and Consumer Durables.

14. `nse_desk/` & `run_nse_desk.py` — Hardened `nse_paper_trader_v2` FastAPI + SQLAlchemy/SQLite + APScheduler paper desk (`PortfolioStabilizer` MTM profit lock, `-2%` daily kill switch, sector/underlying concentration caps, `07:00–09:00 IST` Sun–Fri RSS news brief, `15:15 IST` EOD square-off & T-2 physical delivery cutoff, and responsive Tailwind dashboard).
15. `nse_desk/app/rotation_bridge.py` & `nse_desk/tv_nse_desk_webhook_v6.pine` — Connects `SectorRotationDetector` to `nse_desk`'s `PortfolioStabilizer` (5-min scheduled scanner + `/runs/sector-rotation` endpoint + dashboard button) and provides a non-repainting TradingView Pine Script v6 webhook emitter.
16. `nse_desk/app/regime_filter.py`, `nse_desk/app/ws_router.py`, & VIX/Heartbeat hardening — Adds dynamic India VIX risk & slippage multipliers (`cost_calculator.py` & `stabilizer.py`), `FeedHeartbeatGuard` stale-feed circuit breaker, multi-timeframe Daily EMA20/EMA50 + ADX14 regime filter, persistent `AsyncWebSocketTickRouter` with `LatencyProfiler`, and `PostTradeTcaAuditor` (`/telemetry/feed`, `/telemetry/tca`).
>>>>>>> origin/master
