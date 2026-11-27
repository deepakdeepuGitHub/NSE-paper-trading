PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS account (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    starting_capital_paise INTEGER NOT NULL,
    current_equity_paise INTEGER NOT NULL,
    day_start_equity_paise INTEGER NOT NULL,
    realized_pnl_paise INTEGER NOT NULL DEFAULT 0,
    total_charges_paise INTEGER NOT NULL DEFAULT 0,
    consecutive_sl_count INTEGER NOT NULL DEFAULT 0,
    daily_halted INTEGER NOT NULL DEFAULT 0,
    halt_reason TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS signals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    strategy_id TEXT NOT NULL,
    exchange TEXT NOT NULL,
    symbol TEXT NOT NULL,
    token TEXT NOT NULL,
    side TEXT NOT NULL CHECK (side IN ('LONG', 'SHORT')),
    bar_ts TEXT NOT NULL,
    entry_price_paise INTEGER NOT NULL,
    sl_price_paise INTEGER NOT NULL,
    tp1_price_paise INTEGER NOT NULL,
    tp2_price_paise INTEGER NOT NULL,
    tp3_price_paise INTEGER NOT NULL,
    is_shadow INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'ACCEPTED',
    created_at TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_signal_dedupe
    ON signals(strategy_id, exchange, symbol, bar_ts);

-- (#1) Preserves original table name `open_positions` + lot_size, 3-target ladder, entry_charges_paise, is_shadow
CREATE TABLE IF NOT EXISTS open_positions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    signal_id INTEGER REFERENCES signals(id),
    strategy_id TEXT NOT NULL,
    segment TEXT NOT NULL CHECK (segment IN ('EQ_INTRADAY', 'NFO_OPTIONS', 'BFO_OPTIONS')),
    exchange TEXT NOT NULL,
    symbol TEXT NOT NULL,
    token TEXT NOT NULL,
    side TEXT NOT NULL CHECK (side IN ('LONG', 'SHORT')),
    lot_size INTEGER NOT NULL DEFAULT 1,
    initial_qty INTEGER NOT NULL,
    remaining_qty INTEGER NOT NULL,
    entry_price_paise INTEGER NOT NULL,
    sl_price_paise INTEGER NOT NULL,
    tp1_price_paise INTEGER NOT NULL,
    tp2_price_paise INTEGER NOT NULL,
    tp3_price_paise INTEGER NOT NULL,
    tp1_done INTEGER NOT NULL DEFAULT 0,
    tp2_done INTEGER NOT NULL DEFAULT 0,
    entry_charges_paise INTEGER NOT NULL DEFAULT 0,
    realized_pnl_paise INTEGER NOT NULL DEFAULT 0,
    is_shadow INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL CHECK (status IN ('OPEN', 'CLOSED')) DEFAULT 'OPEN',
    exit_reason TEXT,
    opened_at TEXT NOT NULL,
    closed_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_open_positions_instrument
    ON open_positions(exchange, token, status);

-- (#1) Preserves original table name `completed_trades` + position_id aggregation & R-multiple tracking
CREATE TABLE IF NOT EXISTS completed_trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    position_id INTEGER NOT NULL REFERENCES open_positions(id),
    strategy_id TEXT NOT NULL,
    segment TEXT NOT NULL,
    exchange TEXT NOT NULL,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL,
    qty INTEGER NOT NULL,
    entry_price_paise INTEGER NOT NULL,
    exit_price_paise INTEGER NOT NULL,
    initial_risk_per_unit_paise INTEGER NOT NULL DEFAULT 0,
    gross_pnl_paise INTEGER NOT NULL,
    charges_paise INTEGER NOT NULL,
    net_pnl_paise INTEGER NOT NULL,
    r_multiple_bps INTEGER NOT NULL DEFAULT 0,
    exit_reason TEXT NOT NULL,
    is_shadow INTEGER NOT NULL DEFAULT 0,
    closed_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_completed_trades_strategy
    ON completed_trades(strategy_id, position_id, closed_at DESC);

-- (#1, #12) Preserves original `execution_audit_log`
CREATE TABLE IF NOT EXISTS execution_audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_type TEXT NOT NULL,
    strategy_id TEXT,
    exchange TEXT,
    symbol TEXT,
    token TEXT,
    position_id INTEGER,
    details TEXT NOT NULL,
    created_at TEXT NOT NULL
);
