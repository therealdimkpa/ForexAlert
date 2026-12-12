"""Market structure detection powered by smartmoneyconcepts on strictly closed candles."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Sequence

import pandas as pd  # type: ignore[import-not-found]
from smartmoneyconcepts import smc  # type: ignore[import-not-found]

from market.key_level import _as_utc, _extract_ohlc_parts

SwingKind = Literal["high", "low"]
TrendState = Literal["bullish", "bearish", "range"]
BreakKind = Literal["BOS", "CHoCH"]
BreakDirection = Literal["bullish", "bearish"]


@dataclass
class SwingPoint:
    """Swing high or swing low detected by smartmoneyconcepts."""

    kind: SwingKind
    price: float
    formed_at: datetime
    bar_index: int


@dataclass
class StructureBreak:
    """BOS or CHoCH break detected by smartmoneyconcepts."""

    break_kind: BreakKind
    direction: BreakDirection
    level_price: float
    broken_at: datetime
    broken_bar_index: int
    close_price: float


@dataclass
class MarketStructureSnapshot:
    """Structural summary built from smartmoneyconcepts swing and break outputs."""

    symbol: str
    timeframe: str
    trend: TrendState
    swings: list[SwingPoint]
    breaks: list[StructureBreak]
    last_swing_high: SwingPoint | None = None
    last_swing_low: SwingPoint | None = None
    last_break: StructureBreak | None = None


def _to_closed_ohlc_df(
    candles: Sequence[Any],
) -> tuple[pd.DataFrame, list[datetime]]:
    """Normalize closed candles into a lowercase OHLC DataFrame and aligned UTC timestamps."""
    closed_rows: list[dict[str, Any]] = []
    for item in candles:
        parsed = _extract_ohlc_parts(item)
        if parsed["is_closed"]:
            closed_rows.append(parsed)

    closed_rows.sort(key=lambda r: r["timestamp"])
    if not closed_rows:
        return pd.DataFrame(columns=["open", "high", "low", "close"]), []

    timestamps = [_as_utc(r["timestamp"]) for r in closed_rows]
    df = pd.DataFrame(
        {
            "open": [r["open"] for r in closed_rows],
            "high": [r["high"] for r in closed_rows],
            "low": [r["low"] for r in closed_rows],
            "close": [r["close"] for r in closed_rows],
        }
    )
    return df, timestamps


def analyze_market_structure(
    candles: Sequence[Any],
    *,
    symbol: str,
    timeframe: str,
    swing_length: int = 5,
    close_break: bool = True,
) -> MarketStructureSnapshot:
    """Run smc.swing_highs_lows and smc.bos_choch on closed candles."""
    norm_symbol = symbol.strip().upper()
    norm_tf = timeframe.strip().lower()

    df, timestamps = _to_closed_ohlc_df(candles)
    if df.empty or len(df) < (2 * swing_length + 1):
        return MarketStructureSnapshot(
            symbol=norm_symbol,
            timeframe=norm_tf,
            trend="range",
            swings=[],
            breaks=[],
        )

    shl_df = smc.swing_highs_lows(df, swing_length=swing_length)
    bc_df = smc.bos_choch(df, shl_df, close_break=close_break)

    swings: list[SwingPoint] = []
    last_high: SwingPoint | None = None
    last_low: SwingPoint | None = None

    for idx in range(len(df)):
        hl_val = shl_df["HighLow"].iloc[idx] if "HighLow" in shl_df.columns else None
        lvl_val = shl_df["Level"].iloc[idx] if "Level" in shl_df.columns else None
        if pd.notna(hl_val) and pd.notna(lvl_val):
            kind: SwingKind | None = "high" if float(hl_val) > 0 else ("low" if float(hl_val) < 0 else None)
            if kind is not None:
                sp = SwingPoint(
                    kind=kind,
                    price=float(lvl_val),
                    formed_at=timestamps[idx],
                    bar_index=idx,
                )
                swings.append(sp)
                if kind == "high":
                    last_high = sp
                else:
                    last_low = sp

    breaks: list[StructureBreak] = []
    trend: TrendState = "range"

    for idx in range(len(df)):
        bos_val = bc_df["BOS"].iloc[idx] if "BOS" in bc_df.columns else None
        choch_val = bc_df["CHOCH"].iloc[idx] if "CHOCH" in bc_df.columns else None
        lvl_val = bc_df["Level"].iloc[idx] if "Level" in bc_df.columns else None
        close_val = float(df["close"].iloc[idx])

        if pd.notna(choch_val) and float(choch_val) != 0 and pd.notna(lvl_val):
            direction: BreakDirection = "bullish" if float(choch_val) > 0 else "bearish"
            breaks.append(
                StructureBreak(
                    break_kind="CHoCH",
                    direction=direction,
                    level_price=float(lvl_val),
                    broken_at=timestamps[idx],
                    broken_bar_index=idx,
                    close_price=close_val,
                )
            )
            trend = direction
        elif pd.notna(bos_val) and float(bos_val) != 0 and pd.notna(lvl_val):
            direction = "bullish" if float(bos_val) > 0 else "bearish"
            breaks.append(
                StructureBreak(
                    break_kind="BOS",
                    direction=direction,
                    level_price=float(lvl_val),
                    broken_at=timestamps[idx],
                    broken_bar_index=idx,
                    close_price=close_val,
                )
            )
            trend = direction

    return MarketStructureSnapshot(
        symbol=norm_symbol,
        timeframe=norm_tf,
        trend=trend,
        swings=swings,
        breaks=breaks,
        last_swing_high=last_high,
        last_swing_low=last_low,
        last_break=breaks[-1] if breaks else None,
    )