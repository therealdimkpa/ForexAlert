"""Key Level (KL) detection, one-time role-flip state machine, and rejection checks."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal, Protocol, Sequence

KeyShape = Literal["A", "V"]


class CandleLike(Protocol):
    """Minimal candle interface required for close-based Key Level detection."""

    close: float
    timestamp: datetime


class OhlcCandleLike(Protocol):
    """Candle interface with full OHLC fields required for rejection checks."""

    open: float
    high: float
    low: float
    close: float
    timestamp: datetime


def _as_utc(dt: datetime) -> datetime:
    """Normalize naive or offset-aware datetimes to timezone-aware UTC."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


@dataclass
class KeyLevel:
    """Represents a close-anchored structural Key Level and its flip state."""

    level_id: str
    symbol: str
    timeframe: str
    price: float
    shape: KeyShape
    initial_shape: KeyShape
    formed_at: datetime          # Timestamp of pivot candle i whose close formed the KL
    confirmed_at: datetime         # Timestamp of confirmation candle i + lookback
    flipped: bool = False
    flipped_at: datetime | None = None
    formed_bar_index: int | None = None
    confirmed_bar_index: int | None = None

    def __post_init__(self) -> None:
        self.formed_at = _as_utc(self.formed_at)
        self.confirmed_at = _as_utc(self.confirmed_at)
        if self.flipped_at is not None:
            self.flipped_at = _as_utc(self.flipped_at)

    @property
    def formed_at_iso(self) -> str:
        """Return the formation timestamp in UTC ISO-8601 format."""
        return self.formed_at.isoformat()

    @property
    def effective_at(self) -> datetime:
        """Timestamp when the current active shape role became effective.

        Uses `flipped_at` (when later than `confirmed_at`) once a one-time flip occurs,
        otherwise falls back to `confirmed_at`.
        """
        if self.flipped and self.flipped_at is not None:
            return max(self.confirmed_at, self.flipped_at)
        return self.confirmed_at

    def apply_close(self, close_price: float, bar_time: datetime) -> bool:
        """Apply a subsequent closed candle on the same timeframe.

        Returns True if the level's shape flipped on this candle; False otherwise.
        Once `flipped` is True, further closes through `self.price` never flip again.
        """
        if self.flipped:
            return False

        ts = _as_utc(bar_time)

        if self.shape == "A" and close_price > self.price:
            self.shape = "V"
            self.flipped = True
            self.flipped_at = ts
            return True

        if self.shape == "V" and close_price < self.price:
            self.shape = "A"
            self.flipped = True
            self.flipped_at = ts
            return True

        return False


@dataclass
class RejectionSignal:
    """Represents a candle rejecting a Key Level under its current active role."""

    level: KeyLevel
    rejected_at: datetime
    open: float
    high: float
    low: float
    close: float


def recency_timestamp(level: KeyLevel, *, use_flip_time: bool = True) -> datetime:
    """Return the timestamp used to rank Key Level recency."""
    if use_flip_time:
        return level.effective_at
    return level.confirmed_at


def latest_key_level(
    levels: Sequence[KeyLevel],
    *,
    use_flip_time: bool = True,
) -> KeyLevel | None:
    """Return the most recent Key Level ranked by confirmation/flip timestamp."""
    if not levels:
        return None
    return max(levels, key=lambda item: recency_timestamp(item, use_flip_time=use_flip_time))


def _extract_candle_parts(item: Any) -> tuple[datetime, float, bool]:
    """Extract (UTC timestamp, close price, is_closed) from a candle object or mapping."""
    if isinstance(item, dict):
        raw_ts = item["timestamp"]
        close_val = float(item["close"])
        is_closed = bool(item.get("is_closed", True))
    else:
        raw_ts = item.timestamp
        close_val = float(item.close)
        is_closed = bool(getattr(item, "is_closed", True))

    if isinstance(raw_ts, datetime):
        ts = _as_utc(raw_ts)
    else:
        raise TypeError(f"Unsupported timestamp type: {type(raw_ts).__name__}")

    return ts, close_val, is_closed


def _extract_ohlc_parts(item: Any) -> dict[str, Any]:
    """Extract normalized OHLC dictionary from a candle object or mapping."""
    if isinstance(item, dict):
        raw_ts = item["timestamp"]
        o = float(item["open"])
        h = float(item["high"])
        l = float(item["low"])
        c = float(item["close"])
        is_closed = bool(item.get("is_closed", True))
    else:
        raw_ts = item.timestamp
        o = float(item.open)
        h = float(item.high)
        l = float(item.low)
        c = float(item.close)
        is_closed = bool(getattr(item, "is_closed", True))

    if not isinstance(raw_ts, datetime):
        raise TypeError(f"Unsupported timestamp type: {type(raw_ts).__name__}")

    return {
        "timestamp": _as_utc(raw_ts),
        "open": o,
        "high": h,
        "low": l,
        "close": c,
        "is_closed": is_closed,
    }


def detect_key_levels(
    candles: Sequence[CandleLike] | Sequence[dict[str, Any]],
    *,
    symbol: str,
    timeframe: str,
    lookback: int = 1,
    strict: bool = True,
) -> list[KeyLevel]:
    """Detect confirmed A-shape and V-shape Key Levels from a closed-candle sequence.

    A Key Level at pivot index `i` is confirmed only when its right-side lookback
    candle at `i + lookback` is closed (`is_closed is True`).
    """
    if lookback < 1:
        raise ValueError("lookback must be at least 1.")

    n = len(candles)
    min_required = 2 * lookback + 1
    if n < min_required:
        return []

    parsed: list[tuple[datetime, float, bool]] = [_extract_candle_parts(c) for c in candles]
    norm_symbol = symbol.strip().upper()
    norm_tf = timeframe.strip().lower()
    levels: list[KeyLevel] = []

    for i in range(lookback, n - lookback):
        confirm_idx = i + lookback
        formed_at, pivot_close, _ = parsed[i]
        confirmed_at, _, confirm_closed = parsed[confirm_idx]

        # Right-side confirmation candle must be closed before the KL is confirmed.
        if not confirm_closed:
            continue

        left_closes = [parsed[j][1] for j in range(i - lookback, i)]
        right_closes = [parsed[j][1] for j in range(i + 1, confirm_idx + 1)]

        if strict:
            is_a_shape = all(pivot_close > c for c in left_closes) and all(
                pivot_close > c for c in right_closes
            )
            is_v_shape = all(pivot_close < c for c in left_closes) and all(
                pivot_close < c for c in right_closes
            )
        else:
            is_a_shape = all(pivot_close >= c for c in left_closes) and all(
                pivot_close >= c for c in right_closes
            )
            is_v_shape = all(pivot_close <= c for c in left_closes) and all(
                pivot_close <= c for c in right_closes
            )

        shape: KeyShape | None = None
        if is_a_shape:
            shape = "A"
        elif is_v_shape:
            shape = "V"

        if shape is not None:
            level_id = f"{norm_symbol}:{norm_tf}:{formed_at.isoformat()}:{shape}"
            levels.append(
                KeyLevel(
                    level_id=level_id,
                    symbol=norm_symbol,
                    timeframe=norm_tf,
                    price=pivot_close,
                    shape=shape,
                    initial_shape=shape,
                    formed_at=formed_at,
                    confirmed_at=confirmed_at,
                    formed_bar_index=i,
                    confirmed_bar_index=confirm_idx,
                )
            )

    return levels


def update_key_levels_with_closes(
    levels: Sequence[KeyLevel],
    closed_bars: Sequence[CandleLike] | Sequence[dict[str, Any]],
) -> list[KeyLevel]:
    """Advance existing KeyLevels across newly closed bars in chronological order.

    Only bars closed *after* a level's `confirmed_at` timestamp are applied so
    confirmation bars and earlier history cannot prematurely flip the level.
    """
    parsed_bars: list[tuple[datetime, float]] = sorted(
        (
            (ts, close_val)
            for ts, close_val, is_closed in (_extract_candle_parts(b) for b in closed_bars)
            if is_closed
        ),
        key=lambda pair: pair[0],
    )

    for level in levels:
        for bar_ts, close_price in parsed_bars:
            if bar_ts <= level.confirmed_at:
                continue
            level.apply_close(close_price, bar_ts)

    return list(levels)


def is_rejection_candle(
    bar: OhlcCandleLike | dict[str, Any],
    active_shape: KeyShape,
    level_price: float,
) -> bool:
    """Return True if `bar` rejects `level_price` under `active_shape`.

    - Active A-role (unflipped A, or V flipped to A):
      `open < level_price`, `high > level_price`, and `close < open`.
    - Active V-role (unflipped V, or A flipped to V):
      `open > level_price`, `low < level_price`, and `close > open`.
    """
    ohlc = _extract_ohlc_parts(bar)
    o = ohlc["open"]
    h = ohlc["high"]
    l = ohlc["low"]
    c = ohlc["close"]

    if active_shape == "A":
        return o < level_price and h > level_price and c < o
    if active_shape == "V":
        return o > level_price and l < level_price and c > o
    return False


def find_last_rejected_key_level(
    levels: Sequence[KeyLevel],
    bars: Sequence[OhlcCandleLike] | Sequence[dict[str, Any]],
    *,
    use_flip_time: bool = True,
) -> RejectionSignal | None:
    """Find the most recent closed-candle rejection across `levels` after `confirmed_at`."""
    ordered_bars = sorted(
        (b for b in (_extract_ohlc_parts(item) for item in bars) if b["is_closed"]),
        key=lambda item: item["timestamp"],
    )
    last_rejection: RejectionSignal | None = None

    for level in levels:
        for bar in ordered_bars:
            bar_ts: datetime = bar["timestamp"]
            if bar_ts <= level.confirmed_at:
                continue

            level.apply_close(bar["close"], bar_ts)

            if is_rejection_candle(bar, level.shape, level.price):
                candidate = RejectionSignal(
                    level=level,
                    rejected_at=bar_ts,
                    open=bar["open"],
                    high=bar["high"],
                    low=bar["low"],
                    close=bar["close"],
                )
                if last_rejection is None:
                    last_rejection = candidate
                else:
                    cand_rank = (
                        candidate.rejected_at,
                        recency_timestamp(candidate.level, use_flip_time=use_flip_time),
                    )
                    curr_rank = (
                        last_rejection.rejected_at,
                        recency_timestamp(last_rejection.level, use_flip_time=use_flip_time),
                    )
                    if cand_rank >= curr_rank:
                        last_rejection = candidate

    return last_rejection