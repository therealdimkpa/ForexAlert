"""Market session checks (UTC) to skip unnecessary fetches on closed markets."""

from __future__ import annotations

from datetime import datetime, time, timezone

CRYPTO_SYMBOLS = {"BTCUSD", "ETHUSD", "BTC-USD", "ETH-USD", "BTC", "ETH"}
INDEX_SYMBOLS = {"US30", "US100", "US500", "^DJI", "^NDX", "^GSPC"}
FX_AND_METALS = {
    "EURUSD",
    "GBPUSD",
    "AUDUSD",
    "NZDUSD",
    "USDJPY",
    "USDCAD",
    "USDCHF",
    "EURGBP",
    "EURAUD",
    "EURCAD",
    "EURCHF",
    "EURJPY",
    "GBPJPY",
    "GBPAUD",
    "GBPCAD",
    "GBPCHF",
    "AUDJPY",
    "AUDCAD",
    "AUDCHF",
    "AUDNZD",
    "NZDJPY",
    "CADJPY",
    "CHFJPY",
    "GOLD",
    "SILVER",
    "XAUUSD",
    "XAGUSD",
    "GC=F",
    "SI=F",
}


def _to_utc(dt: datetime | None) -> datetime:
    if dt is None:
        return datetime.now(timezone.utc)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def is_market_open(symbol: str, now_utc: datetime | None = None) -> bool:
    """Return True if the instrument's market is expected to be active at now_utc."""
    sym = symbol.strip().upper()
    ts = _to_utc(now_utc)
    weekday = ts.weekday()  # Mon=0 .. Sun=6
    current_time = ts.time()

    if sym in CRYPTO_SYMBOLS or sym.endswith("-USD"):
        return True

    if sym in INDEX_SYMBOLS or sym.startswith("^"):
        # Mon-Fri US cash session in UTC (14:30 - 21:00 UTC; adjust if tracking futures)
        if weekday >= 5:
            return False
        return time(14, 30) <= current_time <= time(21, 0)

    if sym in FX_AND_METALS or len(sym) == 6:
        # FX/Metals: closed Saturday (5), closed Sunday before 22:00 UTC (6)
        if weekday == 5:
            return False
        if weekday == 6 and current_time < time(22, 0):
            return False
        return True

    # Safe default for any custom/unlisted ticker
    return True