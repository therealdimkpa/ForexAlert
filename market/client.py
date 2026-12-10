"""Market data client for normalizing symbols and fetching OHLCV snapshots via yfinance."""

# Standard library imports for async thread execution, immutable value objects, and UTC timestamps.
import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone

# Third-party libraries for tabular candle manipulation and Yahoo Finance market queries.
import pandas as pd
import yfinance as yf


class MarketDataError(RuntimeError):
    """Raised when market data cannot be fetched or normalized from yfinance."""


@dataclass(frozen=True)
class MarketSnapshot:
    """Immutable point-in-time market reading with normalized candle history."""

    symbol: str
    yf_symbol: str
    interval: str
    latest_price: float
    fetched_at: datetime
    candles: pd.DataFrame


# Supported crypto base tickers mapped to Yahoo Finance USD pairs when no quote is specified.
_CRYPTO_BASES = {"BTC", "ETH", "SOL"}


def normalize_symbol(symbol: str) -> str:
    """Convert user-facing asset symbols (crypto, forex, commodities, or tickers) into yfinance format."""
    cleaned = symbol.strip().upper()
    if not cleaned:
        raise MarketDataError("Symbol cannot be empty.")

    # Treat Yahoo Finance suffixed symbols (e.g., GC=F for Gold, EURUSD=X) and -USD pairs
    # as already normalized when '=' is the second-to-last character or '-USD' is at the end.
    if (len(cleaned) >= 2 and cleaned[-2] == "=") or cleaned.endswith("-USD"):
        return cleaned

    # Bare crypto tickers like BTC -> BTC-USD.
    if cleaned in _CRYPTO_BASES:
        return f"{cleaned}-USD"

    # Handle delimited pairs such as BTC/USD, EUR-USD, or EUR_GBP.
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

            # Standard 3+3 currency codes map to Yahoo Finance forex suffix "=X".
            if len(base) == 3 and len(quote) == 3:
                return f"{base}{quote}=X"

            raise MarketDataError(f"Invalid pair format: {symbol!r}")

    # Handle compact 6-letter pairs without separators (e.g., EURUSD or BTCUSD).
    if len(cleaned) == 6 and cleaned.isalpha():
        base, quote = cleaned[:3], cleaned[3:]
        if base in _CRYPTO_BASES:
            if quote != "USD":
                raise MarketDataError(
                    f"Unsupported quote currency {quote!r} for crypto {base!r}; use USD."
                )
            return f"{base}-USD"
        return f"{cleaned}=X"

    # Fall back to the cleaned string for equities/ETFs/indices that yfinance accepts directly.
    return cleaned

def _normalize_candles(raw_df: pd.DataFrame) -> pd.DataFrame:
    """Standardize column names, drop invalid OHLC rows, align index to UTC, and sort by time."""
    if raw_df is None or raw_df.empty:
        raise MarketDataError("Candle DataFrame is empty.")

    df = raw_df.copy()

    # Flatten MultiIndex columns produced when yfinance returns ticker/field levels.
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)

    df.columns = [str(col).strip().lower() for col in df.columns]
    required = {"open", "high", "low", "close"}
    if not required.issubset(df.columns):
        raise MarketDataError(f"Missing OHLC columns in candle data: {sorted(df.columns)}")

    # Ensure volume always exists even if an instrument omits volume data.
    if "volume" not in df.columns:
        df["volume"] = 0.0

    # Keep only standard OHLCV columns and remove incomplete OHLC bars.
    df = df[["open", "high", "low", "close", "volume"]].dropna(subset=["open", "high", "low", "close"])
    if df.empty:
        raise MarketDataError("No valid OHLC rows after dropping NaNs.")

    # Normalize timestamps to timezone-aware UTC so downstream comparisons stay consistent.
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
    """Synchronously fetch and normalize a MarketSnapshot for a symbol."""
    raw_symbol = symbol.strip().upper()
    yf_symbol = normalize_symbol(raw_symbol)
    try:
        ticker = yf.Ticker(yf_symbol)
        raw_hist = ticker.history(period=period, interval=interval)

        # Fall back to a 5-day / 15-minute window when 1m intraday data is empty or unavailable.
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
    """Run blocking yfinance calls in a worker thread so asyncio / Telegram polling stays responsive."""
    return await asyncio.to_thread(fetch_snapshot, symbol, period, interval)