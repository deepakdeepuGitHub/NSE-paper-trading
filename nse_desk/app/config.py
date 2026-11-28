from datetime import datetime, time
from decimal import Decimal
from functools import lru_cache
from zoneinfo import ZoneInfo
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "NSE Nifty 200 Institutional Paper Desk v2.0"
    timezone: str = "Asia/Kolkata"
    database_url: str = "sqlite:///./nse_paper_trader_v2.db"

    initial_capital: Decimal = Decimal("1000000.00")
    max_trades_per_day: int = 15
    max_open_positions: int = 15
    max_per_sector: int = 2
    max_per_underlying: int = 1
    base_risk_per_trade_pct: Decimal = Decimal("0.50")
    max_daily_loss_pct: Decimal = Decimal("2.00")

    news_scan_days: tuple[int, ...] = (6, 0, 1, 2, 3, 4)  # Sun-Fri
    news_scan_start: time = time(7, 0)
    news_scan_end: time = time(9, 0)
    intraday_squareoff: time = time(15, 15)

    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    tradingview_webhook_secret: str = "my_nse_secret_2026"

    live_feed_enabled: bool = True
    live_feed_poll_seconds: int = 15
    live_feed_symbols: str = "NIFTY,BANKNIFTY,RELIANCE,TCS,HDFCBANK,ICICIBANK,INFY,HCLTECH,ASIANPAINT,INDIA_VIX"
    market_data_provider: str = "yahoo"
    angel_api_key: str = ""
    angel_client_code: str = ""
    angel_pin: str = ""
    angel_totp_secret: str = ""
    angel_client_public_ip: str = ""

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    def now_ist(self) -> datetime:
        return datetime.now(self.tz)


@lru_cache
def get_settings() -> Settings:
    return Settings()
