"""Multi-timeframe strategy logic: HTF rejection aligned with trend -> LTF BOS confirmation."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Sequence

from market.key_level import _as_utc, _extract_ohlc_parts
from market.structure import analyze_market_structure

SignalDirection = Literal["bullish", "bearish"]


@dataclass
class StrategySignal:
    """Represents a detected multi-timeframe strategy event (HTF rejection or LTF BOS)."""

    symbol: str
    timeframe: str
    direction: SignalDirection
    timestamp: datetime
    price: float
    message: str
    level_price: float | None = None


def _closed_candles_only(candles: Sequence[Any]) -> list[dict[str, Any]]:
    """Return normalized OHLC dictionaries for closed candles sorted by UTC timestamp."""
    closed: list[dict[str, Any]] = []
    for item in candles:
        parsed = _extract_ohlc_parts(item)
        if parsed.get("is_closed"):
            row = dict(parsed)
            row["timestamp"] = _as_utc(row["timestamp"])
            row["open"] = float(row["open"])
            row["high"] = float(row["high"])
            row["low"] = float(row["low"])
            row["close"] = float(row["close"])
            closed.append(row)

    closed.sort(key=lambda c: c["timestamp"])
    return closed


def is_rejection_candle(
    candle: Any,
    direction: str,
    wick_ratio: float = 2.0,
) -> bool:
    """Detect if a candle shows a directional wick rejection against the opposite side.

    Bullish rejection: long lower wick relative to candle body.
    Bearish rejection: long upper wick relative to candle body.
    """
    parsed = _extract_ohlc_parts(candle) if not isinstance(candle, dict) else candle
    o = float(parsed["open"])
    h = float(parsed["high"])
    l = float(parsed["low"])
    c = float(parsed["close"])

    body = abs(c - o)
    effective_body = body if body > 0.0 else 1e-6
    norm_dir = direction.strip().lower()

    if norm_dir == "bullish":
        lower_wick = min(o, c) - l
        return lower_wick >= (wick_ratio * effective_body)
    if norm_dir == "bearish":
        upper_wick = h - max(o, c)
        return upper_wick >= (wick_ratio * effective_body)

    return False


def check_htf_rejection(
    symbol: str,
    timeframe: str,
    candles: Sequence[Any],
    *,
    wick_ratio: float = 2.0,
) -> StrategySignal | None:
    """Check if the latest closed HTF candle is a rejection aligned with HTF trend."""
    closed_candles = _closed_candles_only(candles)
    if not closed_candles:
        return None

    snapshot = analyze_market_structure(
        closed_candles,
        symbol=symbol,
        timeframe=timeframe,
    )
    if snapshot.trend not in ("bullish", "bearish"):
        return None

    trend_dir: SignalDirection = snapshot.trend
    latest = closed_candles[-1]

    if is_rejection_candle(latest, trend_dir, wick_ratio=wick_ratio):
        ref_swing = (
            snapshot.last_swing_low if trend_dir == "bullish" else snapshot.last_swing_high
        )
        level_val = float(ref_swing.price) if ref_swing is not None else None
        ts_utc = _as_utc(latest["timestamp"])
        close_val = float(latest["close"])

        return StrategySignal(
            symbol=symbol.strip().upper(),
            timeframe=timeframe.strip().lower(),
            direction=trend_dir,
            timestamp=ts_utc,
            price=close_val,
            level_price=level_val,
            message=(
                f"{timeframe.strip().upper()} {trend_dir.capitalize()} Rejection "
                f"at {close_val}"
            ),
        )

    return None


def check_ltf_bos(
    symbol: str,
    timeframe: str,
    candles: Sequence[Any],
    direction: str,
    since_time: datetime,
) -> StrategySignal | None:
    """Check if an LTF BOS in `direction` has occurred strictly after `since_time`."""
    closed_candles = _closed_candles_only(candles)
    if not closed_candles:
        return None

    norm_dir = direction.strip().lower()
    if norm_dir not in ("bullish", "bearish"):
        return None
    target_dir: SignalDirection = norm_dir  # type: ignore[assignment]

    since_utc = _as_utc(since_time)
    snapshot = analyze_market_structure(
        closed_candles,
        symbol=symbol,
        timeframe=timeframe,
    )

    for brk in reversed(snapshot.breaks):
        broken_utc = _as_utc(brk.broken_at)
        if brk.break_kind == "BOS" and brk.direction == target_dir and broken_utc > since_utc:
            close_val = float(brk.close_price)
            lvl_val = float(brk.level_price)
            return StrategySignal(
                symbol=symbol.strip().upper(),
                timeframe=timeframe.strip().lower(),
                direction=target_dir,
                timestamp=broken_utc,
                price=close_val,
                level_price=lvl_val,
                message=(
                    f"{timeframe.strip().upper()} {target_dir.capitalize()} BOS "
                    f"at {close_val} (level {lvl_val})"
                ),
            )

    return None

def check_bos_monitor(
    symbol: str,
    timeframe: str,
    candles: Sequence[Any],
    direction: str = "any",
    since_time: datetime | None = None,
) -> StrategySignal | None:
    """Detect a closed-candle BOS on `timeframe` matching `direction` ('bullish'|'bearish'|'any')."""
    closed_candles = _closed_candles_only(candles)
    if not closed_candles:
        return None

    norm_dir = direction.strip().lower()
    if norm_dir not in ("bullish", "bearish", "any"):
        return None

    since_utc = _as_utc(since_time) if since_time is not None else None
    snapshot = analyze_market_structure(
        closed_candles,
        symbol=symbol,
        timeframe=timeframe,
    )

    for brk in reversed(snapshot.breaks):
        if brk.break_kind != "BOS":
            continue
        if norm_dir != "any" and brk.direction != norm_dir:
            continue

        broken_utc = _as_utc(brk.broken_at)
        if since_utc is not None and broken_utc <= since_utc:
            continue

        brk_dir: SignalDirection = "bullish" if brk.direction == "bullish" else "bearish"
        close_val = float(brk.close_price)
        lvl_val = float(brk.level_price)
        return StrategySignal(
            symbol=symbol.strip().upper(),
            timeframe=timeframe.strip().lower(),
            direction=brk_dir,
            timestamp=broken_utc,
            price=close_val,
            level_price=lvl_val,
            message=(
                f"{timeframe.strip().upper()} {brk_dir.capitalize()} BOS "
                f"at {close_val} (broke {lvl_val})"
            ),
        )

    return None