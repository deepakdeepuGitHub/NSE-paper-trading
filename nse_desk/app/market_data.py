from __future__ import annotations

import base64
import hashlib
import hmac
import socket
import struct
import threading
import time
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any, Iterable
from urllib.parse import quote

import httpx


ANGEL_LOGIN_URL = "https://apiconnect.angelone.in/rest/auth/angelbroking/user/v1/loginByPassword"
ANGEL_MARKET_DATA_URL = "https://apiconnect.angelone.in/rest/secure/angelbroking/market/v1/quote"
ANGEL_SCRIP_MASTER_URL = "https://margincalculator.angelone.in/OpenAPI_File/files/OpenAPIScripMaster.json"


def _totp_at(secret: str, timestamp: int) -> str:
    key = base64.b32decode(secret.replace(" ", "").upper(), casefold=True)
    counter = struct.pack(">Q", timestamp // 30)
    digest = hmac.new(key, counter, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF) % 1_000_000
    return f"{code:06d}"


def resolve_angel_symbol_tokens(
    instruments: Iterable[dict[str, Any]],
    symbols: list[str],
) -> tuple[dict[str, str], list[str]]:
    aliases = {
        "NIFTY": {"NIFTY 50", "NIFTY 50 INDEX"},
        "BANKNIFTY": {"NIFTY BANK", "NIFTY BANK INDEX"},
        "INDIA_VIX": {"INDIA VIX", "INDIA VIX INDEX"},
    }
    indexed: dict[str, dict[str, Any]] = {}
    for instrument in instruments:
        if str(instrument.get("exch_seg", "")).upper() != "NSE":
            continue
        symbol = str(instrument.get("symbol", "")).strip().upper()
        name = str(instrument.get("name", "")).strip().upper()
        instrument_type = str(instrument.get("instrumenttype", "")).upper()
        for requested in symbols:
            wanted = requested.upper()
            is_index = wanted in aliases
            matches = (
                instrument_type == "AMXIDX"
                and (symbol in aliases[wanted] or name in aliases[wanted])
                if is_index
                else symbol == f"{wanted}-EQ"
            )
            if matches and instrument.get("token"):
                indexed[wanted] = instrument
    tokens = {symbol: str(indexed[symbol.upper()]["token"]) for symbol in symbols if symbol.upper() in indexed}
    missing = [symbol for symbol in symbols if symbol.upper() not in indexed]
    return tokens, missing


class YahooNseMarketFeed:
    """Polls Yahoo Finance chart data for NSE symbols and caches the latest quotes."""

    def __init__(self, symbols: list[str], poll_seconds: int = 15) -> None:
        self.symbols = [s.strip().upper() for s in symbols if s.strip()]
        self.poll_seconds = max(5, poll_seconds)
        self.quotes: dict[str, dict[str, Any]] = {}
        self.ohlcv: dict[str, list[dict[str, Any]]] = {}
        self.last_success: datetime | None = None
        self.last_error: str | None = None
        self._lock = threading.Lock()

    def _chart_symbol(self, symbol: str) -> str:
        if symbol == "INDIA_VIX":
            return "%5EINDIAVIX"
        if symbol == "NIFTY":
            return "%5ENSEI"
        if symbol == "BANKNIFTY":
            return "%5ENSEBANK"
        if "." in symbol:
            return quote(symbol, safe="")
        return quote(f"{symbol}.NS", safe="")

    def poll(self) -> dict[str, Any]:
        success_count = 0
        next_quotes: dict[str, dict[str, Any]] = {}
        next_ohlcv: dict[str, list[dict[str, Any]]] = {}
        errors: list[str] = []

        try:
            with httpx.Client(timeout=8.0, follow_redirects=True) as client:
                for symbol in self.symbols:
                    try:
                        url = (
                            f"https://query1.finance.yahoo.com/v8/finance/chart/"
                            f"{self._chart_symbol(symbol)}"
                            "?interval=5m&range=1d"
                        )
                        response = client.get(
                            url,
                            headers={"User-Agent": "NSE-Paper-Trader/2.1"},
                        )
                        response.raise_for_status()
                        payload = response.json()
                        result = payload.get("chart", {}).get("result")
                        if not result:
                            raise ValueError(str(payload.get("chart", {}).get("error")))

                        chart = result[0]
                        meta = chart.get("meta", {})
                        timestamps = chart.get("timestamp") or []
                        indicators = chart.get("indicators", {})
                        quote = (indicators.get("quote") or [{}])[0]
                        opens = quote.get("open") or []
                        highs = quote.get("high") or []
                        lows = quote.get("low") or []
                        closes = quote.get("close") or []
                        volumes = quote.get("volume") or []

                        candles: list[dict[str, Any]] = []
                        for i, ts in enumerate(timestamps):
                            if i >= len(closes) or closes[i] is None:
                                continue
                            candles.append({
                                "timestamp": ts,
                                "open": opens[i] if i < len(opens) and opens[i] is not None else closes[i],
                                "high": highs[i] if i < len(highs) and highs[i] is not None else closes[i],
                                "low": lows[i] if i < len(lows) and lows[i] is not None else closes[i],
                                "close": closes[i],
                                "volume": volumes[i] if i < len(volumes) and volumes[i] is not None else 0,
                            })

                        ltp = meta.get("regularMarketPrice")
                        if ltp is None and candles:
                            ltp = candles[-1]["close"]
                        if ltp is None:
                            raise ValueError("No regular-market price or closing candle")

                        previous_close = meta.get("chartPreviousClose") or meta.get("previousClose")
                        price = Decimal(str(ltp))
                        prev = Decimal(str(previous_close)) if previous_close is not None else price
                        change = price - prev
                        pct_change = (change / prev * Decimal("100")) if prev else Decimal("0")

                        next_quotes[symbol] = {
                            "symbol": symbol,
                            "ltp": float(price),
                            "previous_close": float(prev),
                            "change": float(change),
                            "change_pct": float(pct_change),
                            "exchange": "NSE",
                            "source": "Yahoo Finance chart",
                            "timestamp": datetime.now().isoformat(),
                        }
                        next_ohlcv[symbol] = candles
                        success_count += 1
                    except Exception as exc:
                        errors.append(f"{symbol}: {exc}")
        except Exception as exc:
            errors.append(f"feed: {exc}")

        with self._lock:
            self.quotes.update(next_quotes)
            self.ohlcv.update(next_ohlcv)
            self.last_error = "; ".join(errors) if errors else None
            if success_count:
                self.last_success = datetime.now()

        return self.status()

    def status(self) -> dict[str, Any]:
        with self._lock:
            age_seconds = (
                round(time.time() - self.last_success.timestamp(), 1)
                if self.last_success is not None
                else None
            )
            return {
                "provider": "Yahoo Finance chart",
                "enabled": bool(self.symbols),
                "connected": bool(self.quotes),
                "symbols_configured": len(self.symbols),
                "symbols_with_quotes": len(self.quotes),
                "poll_seconds": self.poll_seconds,
                "last_success": self.last_success.isoformat() if self.last_success else None,
                "age_seconds": age_seconds,
                "last_error": self.last_error,
                "note": "Chart data may be delayed; it is not an exchange-certified real-time feed.",
            }

    def get_quotes(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {symbol: dict(value) for symbol, value in self.quotes.items()}

    def get_quote(self, symbol: str) -> dict[str, Any] | None:
        with self._lock:
            value = self.quotes.get(symbol.strip().upper())
            return dict(value) if value else None


class AngelOneMarketFeed:
    """Uses Angel One SmartAPI market quotes for local paper trading only."""

    def __init__(
        self,
        symbols: list[str],
        poll_seconds: int,
        api_key: str,
        client_code: str,
        pin: str,
        totp_secret: str,
        client_public_ip: str,
    ) -> None:
        self.symbols = [symbol.strip().upper() for symbol in symbols if symbol.strip()]
        self.poll_seconds = max(5, poll_seconds)
        self.api_key = api_key.strip()
        self.client_code = client_code.strip()
        self.pin = pin.strip()
        self.totp_secret = totp_secret.strip()
        self.client_public_ip = client_public_ip.strip()
        self.quotes: dict[str, dict[str, Any]] = {}
        self.ohlcv: dict[str, list[dict[str, Any]]] = {}
        self.last_success: datetime | None = None
        self.last_error: str | None = None
        self._jwt_token: str | None = None
        self._symbol_tokens: dict[str, str] = {}
        self._lock = threading.Lock()

    @property
    def _configured(self) -> bool:
        return all((
            self.api_key,
            self.client_code,
            self.pin,
            self.totp_secret,
            self.client_public_ip,
        ))

    def _headers(self, authenticated: bool = False) -> dict[str, str]:
        try:
            local_ip = socket.gethostbyname(socket.gethostname())
        except OSError as exc:
            raise RuntimeError(f"Unable to determine local client IP: {exc}") from exc
        mac = ":".join(f"{(uuid.getnode() >> shift) & 0xff:02x}" for shift in range(40, -1, -8))
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "X-PrivateKey": self.api_key,
            "X-UserType": "USER",
            "X-SourceID": "WEB",
            "X-ClientLocalIP": local_ip,
            "X-ClientPublicIP": self.client_public_ip,
            "X-MACAddress": mac,
        }
        if authenticated and self._jwt_token:
            headers["Authorization"] = f"Bearer {self._jwt_token}"
        return headers

    def _login(self, client: httpx.Client) -> None:
        response = client.post(
            ANGEL_LOGIN_URL,
            headers=self._headers(),
            json={
                "clientcode": self.client_code,
                "password": self.pin,
                "totp": _totp_at(self.totp_secret, int(time.time())),
            },
        )
        response.raise_for_status()
        payload = response.json()
        data = payload.get("data") or {}
        token = data.get("jwtToken")
        if payload.get("status") is not True or not token:
            raise RuntimeError(f"Angel One login failed: {payload.get('message', 'authentication rejected')}")
        self._jwt_token = str(token)

    def _load_symbol_tokens(self, client: httpx.Client) -> list[str]:
        response = client.get(ANGEL_SCRIP_MASTER_URL)
        response.raise_for_status()
        instruments = response.json()
        if not isinstance(instruments, list):
            raise ValueError("Angel One instrument master response was not a list")
        self._symbol_tokens, missing = resolve_angel_symbol_tokens(instruments, self.symbols)
        return missing

    def poll(self) -> dict[str, Any]:
        if not self._configured:
            self.last_error = (
                "Angel One credentials incomplete. Set ANGEL_API_KEY, ANGEL_CLIENT_CODE, "
                "ANGEL_PIN, ANGEL_TOTP_SECRET, and ANGEL_CLIENT_PUBLIC_IP."
            )
            return self.status()

        errors: list[str] = []
        next_quotes: dict[str, dict[str, Any]] = {}
        try:
            with httpx.Client(timeout=15.0, follow_redirects=True) as client:
                if not self._jwt_token:
                    self._login(client)
                missing = self._load_symbol_tokens(client) if not self._symbol_tokens else []
                if not self._symbol_tokens:
                    raise ValueError("No requested symbols were found in the Angel One NSE instrument master")

                response = client.post(
                    ANGEL_MARKET_DATA_URL,
                    headers=self._headers(authenticated=True),
                    json={
                        "mode": "FULL",
                        "exchangeTokens": {"NSE": list(self._symbol_tokens.values())},
                    },
                )
                response.raise_for_status()
                payload = response.json()
                if payload.get("status") is not True:
                    raise RuntimeError(f"Angel One market-data request failed: {payload.get('message', 'request rejected')}")
                rows = (payload.get("data") or {}).get("fetched") or []
                token_to_symbol = {token: symbol for symbol, token in self._symbol_tokens.items()}
                for row in rows:
                    symbol = token_to_symbol.get(str(row.get("symbolToken", "")))
                    if not symbol or row.get("ltp") is None:
                        continue
                    price = Decimal(str(row["ltp"]))
                    previous = Decimal(str(row.get("close") or price))
                    change = Decimal(str(row.get("netChange", price - previous)))
                    pct_change = Decimal(str(row.get("percentChange", (change / previous * 100) if previous else 0)))
                    next_quotes[symbol] = {
                        "symbol": symbol,
                        "ltp": float(price),
                        "previous_close": float(previous),
                        "change": float(change),
                        "change_pct": float(pct_change),
                        "exchange": "NSE",
                        "source": "Angel One SmartAPI",
                        "timestamp": datetime.now().astimezone().isoformat(),
                    }
                if not next_quotes:
                    raise ValueError("Angel One returned no usable quotes for the configured symbols")
                if missing:
                    errors.append("Unresolved symbols: " + ", ".join(missing))
        except (httpx.HTTPError, ValueError, RuntimeError) as exc:
            errors.append(str(exc))

        with self._lock:
            self.quotes.update(next_quotes)
            self.last_error = "; ".join(errors) if errors else None
            if next_quotes:
                self.last_success = datetime.now()
        return self.status()

    def status(self) -> dict[str, Any]:
        with self._lock:
            age_seconds = (
                round(time.time() - self.last_success.timestamp(), 1)
                if self.last_success is not None
                else None
            )
            return {
                "provider": "Angel One SmartAPI",
                "enabled": self._configured and bool(self.symbols),
                "connected": bool(self.quotes),
                "authenticated": bool(self._jwt_token),
                "symbols_configured": len(self.symbols),
                "symbols_with_quotes": len(self.quotes),
                "poll_seconds": self.poll_seconds,
                "last_success": self.last_success.isoformat() if self.last_success else None,
                "age_seconds": age_seconds,
                "last_error": self.last_error,
                "note": "Quotes feed local paper trading only; this integration does not place broker orders.",
            }

    def get_quotes(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {symbol: dict(value) for symbol, value in self.quotes.items()}

    def get_quote(self, symbol: str) -> dict[str, Any] | None:
        with self._lock:
            value = self.quotes.get(symbol.strip().upper())
            return dict(value) if value else None
