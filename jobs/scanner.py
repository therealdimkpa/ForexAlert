"""Periodic background scanner for price rules, strategy watches, and BOS monitors."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from io import BytesIO
import logging
from typing import Any

import matplotlib
import matplotlib.pyplot as plt  # type: ignore[import-not-found]
import pandas as pd  # type: ignore[import-not-found]
from telegram.ext import ContextTypes  # type: ignore[import-not-found]

from config import settings
from market.client import MarketDataError, MarketSnapshot, fetch_snapshot_async
from market.evaluator import PriceRule, evaluate_price_rule
from market.key_level import _as_utc, _extract_ohlc_parts
from market.schedule import is_market_open
from market.strategy import (
    StrategySignal,
    check_bos_monitor,
    check_htf_rejection,
    check_ltf_bos,
)
from storage.db import AlertDatabase, _parse_iso_dt

logger = logging.getLogger(__name__)
matplotlib.use("Agg")

_TF_CONFIGS: dict[str, dict[str, str]] = {
    "1wk": {"period": "max", "interval": "1wk"},
    "1d": {"period": "max", "interval": "1d"},
    "4h": {"period": "730d", "interval": "1h"},
    "1h": {"period": "730d", "interval": "1h"},
    "30m": {"period": "60d", "interval": "30m"},
}


def render_structure_chart_bytes(
    symbol: str,
    timeframe: str,
    candles: list[dict[str, Any]],
    signal: StrategySignal | None = None,
) -> BytesIO | None:
    """Render recent closed candles and optional signal levels into an in-memory PNG."""
    recent = candles[-60:] if len(candles) > 60 else candles
    if not recent:
        return None

    highs = [float(c["high"]) for c in recent]
    lows = [float(c["low"]) for c in recent]
    closes = [float(c["close"]) for c in recent]
    xs = list(range(len(recent)))

    fig, ax = plt.subplots(figsize=(8, 4), dpi=130)
    fig.patch.set_facecolor("#11151c")
    ax.set_facecolor("#11151c")

    ax.vlines(xs, lows, highs, color="#6b7280", linewidth=1.0, alpha=0.85)
    ax.plot(xs, closes, color="#38bdf8", linewidth=1.6, label=f"{timeframe.upper()} Close")

    if signal is not None:
        line_color = "#22c55e" if signal.direction == "bullish" else "#ef4444"
        ax.axhline(
            float(signal.price),
            color=line_color,
            linestyle="--",
            linewidth=1.2,
            label=f"Signal: {signal.price}",
        )
        if signal.level_price is not None:
            ax.axhline(
                float(signal.level_price),
                color="#f59e0b",
                linestyle=":",
                linewidth=1.2,
                label=f"Level: {signal.level_price}",
            )

    title_suffix = f" · {signal.direction.upper()} ({signal.message})" if signal else ""
    ax.set_title(
        f"{symbol.upper()} · {timeframe.upper()}{title_suffix}",
        color="#f9fafb",
        fontsize=10,
    )
    ax.tick_params(colors="#d1d5db", labelsize=8)
    for spine in ax.spines.values():
        spine.set_color("#374151")
    ax.legend(facecolor="#1f2937", edgecolor="#374151", labelcolor="#f9fafb", fontsize=8)

    buf = BytesIO()
    fig.tight_layout()
    fig.savefig(buf, format="png", facecolor=fig.get_facecolor())
    plt.close(fig)
    buf.seek(0)
    return buf


def _resample_4h_closed(
    hourly_candles: list[dict[str, Any]],
    now_utc: datetime,
) -> list[dict[str, Any]]:
    """Aggregate closed 1h candles into complete 4h bars anchored at 00:00 UTC."""
    closed_1h = [
        c for c in hourly_candles if c.get("is_closed") and _as_utc(c["timestamp"]) < now_utc
    ]
    if not closed_1h:
        return []

    df = pd.DataFrame(closed_1h)
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
    df = df.sort_values("timestamp").set_index("timestamp")

    resampled = df.resample("4h", origin="epoch", offset="0h").agg(
        open=("open", "first"),
        high=("high", "max"),
        low=("low", "min"),
        close=("close", "last"),
        count=("close", "count"),
    )

    closed_4h: list[dict[str, Any]] = []
    for bucket_start, row in resampled.iterrows():
        bucket_utc = _as_utc(bucket_start.to_pydatetime())
        end_utc = bucket_utc + timedelta(hours=4)
        if (
            end_utc <= now_utc
            and int(row["count"]) >= 4
            and pd.notna(row["open"])
            and pd.notna(row["high"])
            and pd.notna(row["low"])
            and pd.notna(row["close"])
        ):
            closed_4h.append(
                {
                    "timestamp": bucket_utc,
                    "open": float(row["open"]),
                    "high": float(row["high"]),
                    "low": float(row["low"]),
                    "close": float(row["close"]),
                    "is_closed": True,
                }
            )
    return closed_4h


def _extract_closed_candles_for_tf(
    snapshot: MarketSnapshot,
    timeframe: str,
    now_utc: datetime,
) -> list[dict[str, Any]]:
    """Extract strictly closed candles for `timeframe` from a snapshot."""
    raw_candles = getattr(snapshot, "candles", None)
    if raw_candles is None:
        return []

    items: list[dict[str, Any]] = []
    if hasattr(raw_candles, "iterrows") and hasattr(raw_candles, "columns"):
        cols = set(raw_candles.columns)
        for idx, row in raw_candles.iterrows():
            ts_raw = row["timestamp"] if "timestamp" in cols else idx
            if hasattr(ts_raw, "to_pydatetime"):
                ts_raw = ts_raw.to_pydatetime()
            if not isinstance(ts_raw, datetime):
                continue
            ts_utc = _as_utc(ts_raw)
            row_closed = bool(row["is_closed"]) if "is_closed" in cols else True
            is_closed = row_closed and (ts_utc < now_utc)
            if not is_closed:
                continue

            o_val = row["Open"] if "Open" in cols else row.get("open")
            h_val = row["High"] if "High" in cols else row.get("high")
            l_val = row["Low"] if "Low" in cols else row.get("low")
            c_val = row["Close"] if "Close" in cols else row.get("close")
            if None in (o_val, h_val, l_val, c_val):
                continue

            items.append(
                {
                    "timestamp": ts_utc,
                    "open": float(o_val),
                    "high": float(h_val),
                    "low": float(l_val),
                    "close": float(c_val),
                    "is_closed": True,
                }
            )
    else:
        for entry in raw_candles:
            parsed = _extract_ohlc_parts(entry)
            ts_utc = _as_utc(parsed["timestamp"])
            if bool(parsed.get("is_closed")) and ts_utc < now_utc:
                parsed["timestamp"] = ts_utc
                parsed["is_closed"] = True
                items.append(parsed)

    items.sort(key=lambda c: c["timestamp"])
    if timeframe.strip().lower() == "4h":
        return _resample_4h_closed(items, now_utc)
    return items


def _format_alert_message(rule: PriceRule, snapshot: MarketSnapshot, reason: str) -> str:
    """Build a human-readable Telegram alert message for a triggered price rule."""
    return (
        f"Price Alert — Rule #{rule.rule_id}\n"
        f"Symbol: {rule.symbol} ({snapshot.yf_symbol})\n"
        f"Condition: {rule.direction.upper()} {rule.target_price}\n"
        f"Current Price: {snapshot.latest_price}\n"
        f"Detail: {reason}"
    )


def _format_strategy_message(
    signal: StrategySignal,
    *,
    stage_label: str,
    htf_tf: str | None = None,
    ltf_tf: str | None = None,
) -> str:
    """Build a human-readable Telegram alert message for a strategy signal."""
    emoji = "🚀" if signal.direction == "bullish" else "📉"
    pair_line = ""
    if htf_tf and ltf_tf:
        pair_line = f"Pair: {htf_tf.upper()} -> {ltf_tf.upper()}\n"
    level_line = (
        f"Reference Level: {signal.level_price}\n" if signal.level_price is not None else ""
    )
    return (
        f"{emoji} Strategy Alert ({stage_label}) — {signal.symbol}\n"
        f"{pair_line}"
        f"Timeframe: {signal.timeframe.upper()}\n"
        f"Event: {signal.message}\n"
        f"{level_line}"
        f"Timestamp: {signal.timestamp.strftime('%Y-%m-%d %H:%M UTC')}"
    )


async def run_strategy_scan(
    context: ContextTypes.DEFAULT_TYPE,
    db: AlertDatabase,
    now_utc: datetime | None = None,
) -> None:
    """Scan active strategy watches for HTF rejections and LTF BOS confirmations."""
    watches = db.list_strategy_watches()
    if not watches:
        return

    scan_now = _as_utc(now_utc or datetime.now(timezone.utc))

    for watch in watches:
        watch_id = int(watch["id"])
        symbol = str(watch["symbol"])
        htf_tf = str(watch["htf_tf"])
        ltf_tf = str(watch["ltf_tf"])
        status = str(watch["status"])

        if not is_market_open(symbol, scan_now):
            logger.debug("Skipping strategy watch #%s (%s): market closed", watch_id, symbol)
            continue

        try:
            if status == "PENDING_REJECTION":
                cfg = _TF_CONFIGS.get(htf_tf, {"period": "max", "interval": htf_tf})
                snapshot = await fetch_snapshot_async(
                    symbol, period=cfg["period"], interval=cfg["interval"]
                )
                closed_candles = _extract_closed_candles_for_tf(snapshot, htf_tf, scan_now)
                signal = check_htf_rejection(symbol, htf_tf, closed_candles)
                if signal is not None:
                    msg = _format_strategy_message(
                        signal,
                        stage_label="HTF Rejection",
                        htf_tf=htf_tf,
                        ltf_tf=ltf_tf,
                    )
                    await context.bot.send_message(
                        chat_id=settings.telegram_chat_id, text=msg
                    )
                    db.update_strategy_status(
                        watch_id,
                        status="WAITING_FOR_BOS",
                        htf_trend=signal.direction,
                        rejection_time=signal.timestamp,
                        rejection_direction=signal.direction,
                    )

            elif status == "WAITING_FOR_BOS":
                since_time = _parse_iso_dt(watch["rejection_time"])
                rejection_dir = watch["rejection_direction"]
                if since_time is None or not rejection_dir:
                    db.update_strategy_status(watch_id, status="PENDING_REJECTION")
                    continue

                cfg = _TF_CONFIGS.get(ltf_tf, {"period": "60d", "interval": ltf_tf})
                snapshot = await fetch_snapshot_async(
                    symbol, period=cfg["period"], interval=cfg["interval"]
                )
                closed_candles = _extract_closed_candles_for_tf(snapshot, ltf_tf, scan_now)
                signal = check_ltf_bos(
                    symbol, ltf_tf, closed_candles, str(rejection_dir), since_time
                )
                if signal is not None:
                    msg = _format_strategy_message(
                        signal,
                        stage_label="LTF BOS Confirmed",
                        htf_tf=htf_tf,
                        ltf_tf=ltf_tf,
                    )
                    await context.bot.send_message(
                        chat_id=settings.telegram_chat_id, text=msg
                    )
                    db.update_strategy_status(watch_id, status="PENDING_REJECTION")

        except MarketDataError as exc:
            logger.warning("MarketDataError on strategy watch #%s (%s): %s", watch_id, symbol, exc)
        except Exception:
            logger.exception("Error processing strategy watch #%s for %s", watch_id, symbol)


async def run_bos_monitors(
    context: ContextTypes.DEFAULT_TYPE,
    db: AlertDatabase,
    now_utc: datetime | None = None,
) -> None:
    """Evaluate active one-shot BOS monitors on closed candles, send alert, and remove."""
    monitors = db.list_bos_monitors()
    if not monitors:
        return

    scan_now = _as_utc(now_utc or datetime.now(timezone.utc))

    for mon in monitors:
        monitor_id = int(mon["id"])
        symbol = str(mon["symbol"])
        tf = str(mon["timeframe"])
        direction = str(mon["direction"])
        created_at = _parse_iso_dt(mon["created_at"])

        if not is_market_open(symbol, scan_now):
            logger.debug("Skipping BOS monitor #%s (%s): market closed", monitor_id, symbol)
            continue

        try:
            cfg = _TF_CONFIGS.get(tf, {"period": "60d", "interval": tf})
            snapshot = await fetch_snapshot_async(
                symbol, period=cfg["period"], interval=cfg["interval"]
            )
            closed_candles = _extract_closed_candles_for_tf(snapshot, tf, scan_now)
            signal = check_bos_monitor(
                symbol=symbol,
                timeframe=tf,
                candles=closed_candles,
                direction=direction,
                since_time=created_at,
            )
            if signal is None:
                continue

            caption = _format_strategy_message(signal, stage_label="BOS Monitor")
            sent = False

            chart_fn = globals().get("render_structure_chart_bytes")
            if callable(chart_fn):
                try:
                    chart_bytes = chart_fn(
                        symbol=symbol,
                        timeframe=tf,
                        candles=closed_candles,
                        signal=signal,
                    )
                    if chart_bytes:
                        await context.bot.send_photo(
                            chat_id=settings.telegram_chat_id,
                            photo=chart_bytes,
                            caption=caption,
                        )
                        sent = True
                except Exception:
                    logger.warning(
                        "Chart render/send failed for BOS monitor #%s; falling back to text",
                        monitor_id,
                    )

            if not sent:
                await context.bot.send_message(
                    chat_id=settings.telegram_chat_id,
                    text=caption,
                )

            db.delete_bos_monitor(monitor_id)

        except MarketDataError as exc:
            logger.warning("MarketDataError on BOS monitor #%s (%s): %s", monitor_id, symbol, exc)
        except Exception:
            logger.exception("Error processing BOS monitor #%s for %s", monitor_id, symbol)


async def run_price_scan(context: ContextTypes.DEFAULT_TYPE, db: AlertDatabase) -> None:
    """Fetch latest market snapshots for active rules, evaluate triggers, and send Telegram alerts."""
    now_utc = datetime.now(timezone.utc)
    await run_strategy_scan(context, db, now_utc=now_utc)
    await run_bos_monitors(context, db, now_utc=now_utc)

    active_rows = db.list_rules(only_enabled=True)
    if not active_rows:
        return

    grouped: dict[
        str, list[tuple[PriceRule, float | None, datetime | None, datetime | None]]
    ] = defaultdict(list)
    for rule, last_price, last_alert_at, last_closed_bar_at in active_rows:
        grouped[rule.symbol].append((rule, last_price, last_alert_at, last_closed_bar_at))

    for symbol, entries in grouped.items():
        if not is_market_open(symbol, now_utc):
            # Allow close_only rules to still check if a candle closed since last_closed_bar_at
            has_pending_close_rule = any(
                rule.close_only and last_closed_bar_at is None for rule, _, _, last_closed_bar_at in entries
            )
            if not has_pending_close_rule:
                logger.debug("Skipping price scan for %s: market closed", symbol)
                continue

        try:
            snapshot = await fetch_snapshot_async(symbol)
        except MarketDataError as exc:
            logger.warning("Skipping %s after market data error: %s", symbol, exc)
            continue
        except Exception:
            logger.exception("Unexpected error fetching snapshot for %s", symbol)
            continue

        price = snapshot.latest_price

        for rule, last_price, last_alert_at, _last_closed_bar_at in entries:
            result = evaluate_price_rule(
                rule=rule,
                price=price,
                last_price=last_price,
                last_alert_at=last_alert_at,
                now_utc=now_utc,
            )

            if not result.should_alert:
                db.update_last_price(rule.rule_id, price)
                continue

            text = _format_alert_message(rule, snapshot, result.reason)
            try:
                await context.bot.send_message(
                    chat_id=settings.telegram_chat_id,
                    text=text,
                )
            except Exception:
                logger.exception("Failed sending Telegram alert for rule #%s", rule.rule_id)
                db.update_last_price(rule.rule_id, price)
                continue

            db.record_alert_triggered(
                rule_id=rule.rule_id,
                price=price,
                one_shot=rule.one_shot,
                triggered_at=now_utc,
            )