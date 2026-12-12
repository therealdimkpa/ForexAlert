"""Structural-level market structure state machine anchored to active HH/HL and LH/LL levels."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Sequence

from market.key_level import CandleLike, _as_utc, _extract_candle_parts

SwingKind = Literal["high", "low"]
SwingLabel = Literal["HH", "HL", "LH", "LL"]
TrendState = Literal["bullish", "bearish", "range"]
BreakKind = Literal["BOS", "CHoCH"]
BreakDirection = Literal["bullish", "bearish"]


@dataclass
class SwingPoint:
    """Confirmed swing high or swing low on closed candles."""

    kind: SwingKind
    price: float
    formed_at: datetime
    confirmed_at: datetime
    formed_bar_index: int
    confirmed_bar_index: int
    label: SwingLabel | None = None


@dataclass
class StructureBreak:
    """Structural break or trend shift recorded when a key structural level is violated."""

    break_kind: BreakKind
    direction: BreakDirection
    broken_level: SwingPoint
    trigger_swing: SwingPoint | None
    broken_at: datetime
    broken_bar_index: int
    trigger_price: float
    trend_before: TrendState
    trend_after: TrendState


@dataclass
class MarketStructureSnapshot:
    """Current structural levels, labeled structural swings, and breaks."""

    symbol: str
    timeframe: str
    trend: TrendState
    swings: list[SwingPoint]
    breaks: list[StructureBreak]
    active_hh: SwingPoint | None = None
    active_hl: SwingPoint | None = None
    active_lh: SwingPoint | None = None
    active_ll: SwingPoint | None = None
    last_break: StructureBreak | None = None


def detect_raw_swings(
    candles: Sequence[CandleLike] | Sequence[dict[str, Any]],
    *,
    lookback: int = 2,
    strict: bool = True,
) -> list[SwingPoint]:
    """Detect candidate pivot highs and lows only after right-side bar `i + lookback` is closed."""
    if lookback < 1:
        raise ValueError("lookback must be at least 1.")

    n = len(candles)
    min_required = 2 * lookback + 1
    if n < min_required:
        return []

    parsed: list[tuple[datetime, float, bool]] = [_extract_candle_parts(c) for c in candles]
    raw_swings: list[SwingPoint] = []

    for i in range(lookback, n - lookback):
        confirm_idx = i + lookback
        formed_at, pivot_close, _ = parsed[i]
        confirmed_at, _, confirm_closed = parsed[confirm_idx]

        if not confirm_closed:
            continue

        left_closes = [parsed[j][1] for j in range(i - lookback, i)]
        right_closes = [parsed[j][1] for j in range(i + 1, confirm_idx + 1)]

        if strict:
            is_high = all(pivot_close > c for c in left_closes) and all(
                pivot_close > c for c in right_closes
            )
            is_low = all(pivot_close < c for c in left_closes) and all(
                pivot_close < c for c in right_closes
            )
        else:
            is_high = all(pivot_close >= c for c in left_closes) and all(
                pivot_close >= c for c in right_closes
            )
            is_low = all(pivot_close <= c for c in left_closes) and all(
                pivot_close <= c for c in right_closes
            )

        kind: SwingKind | None = "high" if is_high else ("low" if is_low else None)
        if kind is not None:
            raw_swings.append(
                SwingPoint(
                    kind=kind,
                    price=pivot_close,
                    formed_at=formed_at,
                    confirmed_at=confirmed_at,
                    formed_bar_index=i,
                    confirmed_bar_index=confirm_idx,
                )
            )

    return raw_swings


def analyze_market_structure(
    candles: Sequence[CandleLike] | Sequence[dict[str, Any]],
    *,
    symbol: str,
    timeframe: str,
    lookback: int = 2,
    strict: bool = True,
) -> MarketStructureSnapshot:
    """Track structural HH/HL and LH/LL levels without recording noise pivots.

    - In bullish structure: a new HH is recorded only when a confirmed swing high forms
      above `active_hh`. Structure stays bullish until a confirmed swing low forms
      below `active_hl`, recording an LL and flipping trend to bearish.
    - In bearish structure: a new LL is recorded only when a confirmed swing low forms
      below `active_ll`. Structure stays bearish until a confirmed swing high forms
      above `active_lh`, recording an HH and flipping trend to bullish.
    """
    norm_symbol = symbol.strip().upper()
    norm_tf = timeframe.strip().lower()

    raw_swings = detect_raw_swings(candles, lookback=lookback, strict=strict)
    ordered_swings = sorted(raw_swings, key=lambda s: (s.confirmed_at, s.formed_bar_index))

    trend: TrendState = "range"
    structural_swings: list[SwingPoint] = []
    breaks: list[StructureBreak] = []

    active_hh: SwingPoint | None = None
    active_hl: SwingPoint | None = None
    active_lh: SwingPoint | None = None
    active_ll: SwingPoint | None = None

    seed_high: SwingPoint | None = None
    seed_low: SwingPoint | None = None

    for sw in ordered_swings:
        if trend == "range":
            if sw.kind == "high":
                if seed_high is None or sw.price >= seed_high.price:
                    seed_high = sw
            elif sw.kind == "low":
                if seed_low is None or sw.price <= seed_low.price:
                    seed_low = sw

            # Establish initial bias once both an initial high and low exist.
            if seed_high is not None and seed_low is not None:
                if seed_high.confirmed_at >= seed_low.confirmed_at and sw.kind == "high":
                    sw.label = "HH"
                    active_hh = sw
                    active_hl = seed_low
                    seed_low.label = "HL"
                    structural_swings.extend([seed_low, sw])
                    trend = "bullish"
                elif seed_low.confirmed_at >= seed_high.confirmed_at and sw.kind == "low":
                    sw.label = "LL"
                    active_ll = sw
                    active_lh = seed_high
                    seed_high.label = "LH"
                    structural_swings.extend([seed_high, sw])
                    trend = "bearish"
            continue

        if trend == "bullish":
            if sw.kind == "high":
                # Only record a new HH when price breaks above the active HH.
                if active_hh is not None and sw.price > active_hh.price:
                    sw.label = "HH"
                    breaks.append(
                        StructureBreak(
                            break_kind="BOS",
                            direction="bullish",
                            broken_level=active_hh,
                            trigger_swing=sw,
                            broken_at=_as_utc(sw.confirmed_at),
                            broken_bar_index=sw.confirmed_bar_index,
                            trigger_price=sw.price,
                            trend_before="bullish",
                            trend_after="bullish",
                        )
                    )
                    active_hh = sw
                    structural_swings.append(sw)

            elif sw.kind == "low":
                # Bullish remains intact until a swing low forms below active_hl.
                if active_hl is not None and sw.price < active_hl.price:
                    sw.label = "LL"
                    breaks.append(
                        StructureBreak(
                            break_kind="CHoCH",
                            direction="bearish",
                            broken_level=active_hl,
                            trigger_swing=sw,
                            broken_at=_as_utc(sw.confirmed_at),
                            broken_bar_index=sw.confirmed_bar_index,
                            trigger_price=sw.price,
                            trend_before="bullish",
                            trend_after="bearish",
                        )
                    )
                    active_ll = sw
                    active_lh = active_hh
                    active_hh = None
                    active_hl = None
                    trend = "bearish"
                    structural_swings.append(sw)
                elif active_hl is None or sw.price >= active_hl.price:
                    sw.label = "HL"
                    active_hl = sw
                    structural_swings.append(sw)

        elif trend == "bearish":
            if sw.kind == "low":
                # Only record a new LL when price breaks below the active LL.
                if active_ll is not None and sw.price < active_ll.price:
                    sw.label = "LL"
                    breaks.append(
                        StructureBreak(
                            break_kind="BOS",
                            direction="bearish",
                            broken_level=active_ll,
                            trigger_swing=sw,
                            broken_at=_as_utc(sw.confirmed_at),
                            broken_bar_index=sw.confirmed_bar_index,
                            trigger_price=sw.price,
                            trend_before="bearish",
                            trend_after="bearish",
                        )
                    )
                    active_ll = sw
                    structural_swings.append(sw)

            elif sw.kind == "high":
                # Bearish remains intact until a swing high forms above active_lh.
                if active_lh is not None and sw.price > active_lh.price:
                    sw.label = "HH"
                    breaks.append(
                        StructureBreak(
                            break_kind="CHoCH",
                            direction="bullish",
                            broken_level=active_lh,
                            trigger_swing=sw,
                            broken_at=_as_utc(sw.confirmed_at),
                            broken_bar_index=sw.confirmed_bar_index,
                            trigger_price=sw.price,
                            trend_before="bearish",
                            trend_after="bullish",
                        )
                    )
                    active_hh = sw
                    active_hl = active_ll
                    active_ll = None
                    active_lh = None
                    trend = "bullish"
                    structural_swings.append(sw)
                elif active_lh is None or sw.price <= active_lh.price:
                    sw.label = "LH"
                    active_lh = sw
                    structural_swings.append(sw)

    return MarketStructureSnapshot(
        symbol=norm_symbol,
        timeframe=norm_tf,
        trend=trend,
        swings=structural_swings,
        breaks=breaks,
        active_hh=active_hh,
        active_hl=active_hl,
        active_lh=active_lh,
        active_ll=active_ll,
        last_break=breaks[-1] if breaks else None,
    )