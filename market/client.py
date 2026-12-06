# this fetches data from REST API

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone

import pandas as pd
import yfinance as yf


class MarketDataError(RuntimeError):
    """Raised when market data cannot be fetched or normalized from yfinance."""


@dataclass(frozen=True)
class MarketSnapshot:
    symbol: str
    yf_symbol: str
    interval: str
    latest_price: float
    fetched_at: datetime
    candles: pd.DataFrame


_CRYPTO_BASES = {"BTC", "ETH", "SOL"}


def normalize_symbol(symbol: str) -> str:
    cleaned = symbol.strip().upper()
    if not cleaned:
        raise MarketDataError("Symbol cannot be empty.")

    if cleaned.endswith("=X") or cleaned.endswith("-USD"):
        return cleaned

    if cleaned in _CRYPTO_BASES:
        return f"{cleaned}-USD"

    for sep in ("/", "-", "_"):
        if sep in cleaned:
            parts = [p.strip() for p in cleaned.split(sep) if p.strip()]
            if len(parts) != 2 or not all(p.isalpha() for p in parts):
                raise MarketDataError(f"Invalid pair format: {symbol!r}")

            base, quote = parts
            if base in _CRYPTO_BASES:
                if quote != "USD":
                    raise MarketDataError(
                        f"Unsupported quote currency {quote!r} for crypto {base!r}; use USD."
                    )
                return f"{base}-USD"

            if len(base) == 3 and len(quote) == 3:
                return f"{base}{quote}=X"

            raise MarketDataError(f"Invalid pair format: {symbol!r}")

    if len(cleaned) == 6 and cleaned.isalpha():
        base, quote = cleaned[:3], cleaned[3:]
        if base in _CRYPTO_BASES:
            if quote != "USD":
                raise MarketDataError(
                    f"Unsupported quote currency {quote!r} for crypto {base!r}; use USD."
                )
            return f"{base}-USD"
        return f"{cleaned}=X"

    return cleaned


def _normalize_candles(raw_df: pd.DataFrame) -> pd.DataFrame:
    if raw_df is None or raw_df.empty:
        raise MarketDataError("Candle DataFrame is empty.")

    df = raw_df.copy()
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)

    df.columns = [str(col).strip().lower() for col in df.columns]
    required = {"open", "high", "low", "close"}
    if not required.issubset(df.columns):
        raise MarketDataError(f"Missing OHLC columns in candle data: {sorted(df.columns)}")

    if "volume" not in df.columns:
        df["volume"] = 0.0

    df = df[["open", "high", "low", "close", "volume"]].dropna(subset=["open", "high", "low", "close"])
    if df.empty:
        raise MarketDataError("No valid OHLC rows after dropping NaNs.")

    if df.index.tz is None:
        df.index = df.index.tz_localize(timezone.utc)
    else:
        df.index = df.index.tz_convert(timezone.utc)

    return df.sort_index()


def fetch_snapshot(
    symbol: str,
    period: str = "1d",
    interval: str = "1m",
) -> MarketSnapshot:
    raw_symbol = symbol.strip().upper()
    yf_symbol = normalize_symbol(raw_symbol)
    try:
        ticker = yf.Ticker(yf_symbol)
        raw_hist = ticker.history(period=period, interval=interval)
        if (raw_hist is None or raw_hist.empty) and interval == "1m":
            interval = "15m"
            period = "5d"
            raw_hist = ticker.history(period=period, interval=interval)

        candles = _normalize_candles(raw_hist)
        latest_price = float(candles["close"].iloc[-1])

        return MarketSnapshot(
            symbol=raw_symbol,
            yf_symbol=yf_symbol,
            interval=interval,
            latest_price=latest_price,
            fetched_at=datetime.now(timezone.utc),
            candles=candles,
        )
    except MarketDataError:
        raise
    except Exception as exc:
        raise MarketDataError(f"Failed to fetch snapshot for {yf_symbol}: {exc}") from exc


async def fetch_snapshot_async(
    symbol: str,
    period: str = "1d",
    interval: str = "1m",
) -> MarketSnapshot:
    return await asyncio.to_thread(fetch_snapshot, symbol, period, interval)