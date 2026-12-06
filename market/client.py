# this fetches data from REST API

import asyncio
from dataclasses import dataclass

import pandas as pd
import yfinance as yf

REQUIRED_OHLCV = ("open", "high", "low", "close", "volume")


class MarketDataError(RuntimeError):
    """Raised when market data cannot be fetched or normalized."""


@dataclass(frozen=True)
class MarketSnapshot:
    symbol: str
    yf_symbol: str
    latest_price: float
    candles: pd.DataFrame


def normalize_symbol(symbol: str) -> str:
    """Convert user-friendly symbols like 'EUR/USD' or 'eurusd' into yfinance format."""
    cleaned = symbol.strip().upper()
    if not cleaned:
        raise MarketDataError("Symbol cannot be empty.")

    if cleaned.endswith("=X"):
        return cleaned

    # Handle slash/dash/underscore forex pairs like EUR/USD or EUR_USD
    for sep in ("/", "-", "_"):
        if sep in cleaned:
            parts = [p.strip() for p in cleaned.split(sep) if p.strip()]
            if len(parts) == 2 and all(len(p) == 3 and p.isalpha() for p in parts):
                return f"{parts[0]}{parts[1]}=X"
            raise MarketDataError(f"Invalid pair format: {symbol!r}")

    # Handle 6-letter forex tickers like EURUSD
    if len(cleaned) == 6 and cleaned.isalpha():
        return f"{cleaned}=X"

    # Otherwise treat as stock/index/other Yahoo ticker (e.g., AAPL, MSFT)
    return cleaned


def _normalize_ohlcv_dataframe(df: pd.DataFrame) -> pd.DataFrame:
    """Flatten MultiIndex columns if present and return clean lowercase OHLCV rows."""
    if df is None or df.empty:
        raise MarketDataError("Received empty candle data from yfinance.")

    work = df.copy()

    # Flatten MultiIndex columns returned by newer yfinance versions
    if isinstance(work.columns, pd.MultiIndex):
        work.columns = work.columns.get_level_values(0)

    work.columns = [str(col).strip().lower().replace(" ", "_") for col in work.columns]

    if "volume" not in work.columns:
        work["volume"] = 0.0

    missing = [col for col in REQUIRED_OHLCV if col not in work.columns]
    if missing:
        raise MarketDataError(f"Missing OHLCV columns {missing}; got {list(work.columns)}")

    work = work[list(REQUIRED_OHLCV)].dropna(subset=["open", "high", "low", "close"])
    if work.empty:
        raise MarketDataError("All OHLCV rows were NaN after cleaning.")

    for col in REQUIRED_OHLCV:
        work[col] = work[col].astype(float)

    return work.sort_index()


class YFinanceClient:
    """Fetches normalized OHLCV candles and latest prices for forex and stocks."""

    def __init__(self, default_period: str = "5d", default_interval: str = "15m") -> None:
        self.default_period = default_period
        self.default_interval = default_interval

    def get_snapshot(
        self,
        symbol: str,
        period: str | None = None,
        interval: str | None = None,
    ) -> MarketSnapshot:
        yf_symbol = normalize_symbol(symbol)
        use_period = period or self.default_period
        use_interval = interval or self.default_interval

        try:
            ticker = yf.Ticker(yf_symbol)
            raw_df = ticker.history(
                period=use_period,
                interval=use_interval,
                auto_adjust=True,
                actions=False,
            )
        except Exception as exc:
            raise MarketDataError(f"yfinance request failed for {yf_symbol}: {exc}") from exc

        candles = _normalize_ohlcv_dataframe(raw_df)
        latest_price = float(candles["close"].iloc[-1])

        return MarketSnapshot(
            symbol=symbol.strip().upper(),
            yf_symbol=yf_symbol,
            latest_price=latest_price,
            candles=candles,
        )

    async def get_snapshot_async(
        self,
        symbol: str,
        period: str | None = None,
        interval: str | None = None,
    ) -> MarketSnapshot:
        return await asyncio.to_thread(self.get_snapshot, symbol, period, interval)