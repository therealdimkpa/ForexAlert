"""Entry point for the Telegram price alert bot, split scanner jobs, and polling loop."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from telegram import Update
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)
from telegram.request import HTTPXRequest

import jobs.scanner as scanner_mod
from config import settings
from jobs.scanner import (
    _TF_CONFIGS,
    _extract_closed_candles_for_tf,
    _format_strategy_message,
    run_price_scan,
)
from market.client import MarketDataError, fetch_snapshot_async
from market.schedule import is_market_open
from market.strategy import check_htf_rejection, check_ltf_bos
from storage.db import AlertDatabase
from telegram_mgt.handlers import make_handlers

logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    level=logging.INFO,
)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("yfinance").setLevel(logging.WARNING)

logger = logging.getLogger(__name__)

UNIVERSE_SCAN_INTERVAL_SECONDS = 30 * 60  # 1800s (30 minutes)

SCAN_UNIVERSE: list[str] = [
    # Major FX pairs
    "EURUSD",
    "GBPUSD",
    "AUDUSD",
    # Minor FX pairs
    "EURGBP",
    "EURAUD",
    "EURCAD",
    "GBPAUD",
    "GBPCAD",
    "AUDCAD",
    "AUDNZD",
    "NZDJPY",
    "CADJPY",
    # Popular stock indices
    "US30",
    "US100",
    # Metals
    "GOLD",
    "SILVER",
    # Crypto
    "BTCUSD",
    "ETHUSD",
]

TF_PAIRS: list[tuple[str, str]] = [
    ("1w", "1d"),
    ("1d", "4h"),
    ("4h", "30m"),
]


def _resolve_tf_config(tf: str) -> dict[str, str]:
    key = "1wk" if tf.lower() == "1w" else tf.lower()
    return _TF_CONFIGS.get(key, {"period": "60d", "interval": key})


def _build_universe_dedup_key(
    symbol: str,
    htf_tf: str,
    ltf_tf: str,
    direction: str,
    signal_ts: datetime,
) -> str:
    """Build a unique key tied to pair, timeframe combo, direction, and closed candle time."""
    ts_iso = (
        signal_ts.astimezone(timezone.utc).isoformat()
        if signal_ts.tzinfo is not None
        else signal_ts.replace(tzinfo=timezone.utc).isoformat()
    )
    return f"{symbol.upper()}|{htf_tf.lower()}|{ltf_tf.lower()}|{direction.lower()}|{ts_iso}"


async def _price_alert_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Fast job-queue callback for price alerts, watches, and BOS monitors."""
    db: AlertDatabase = context.bot_data["db"]
    await run_price_scan(context=context, db=db)


async def _universe_scan_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """30-minute job-queue callback scanning SCAN_UNIVERSE across TF_PAIRS."""
    db: AlertDatabase = context.bot_data["db"]
    seen_fallback: set[str] = context.bot_data.setdefault("seen_universe_signals", set())
    now_utc = datetime.now(timezone.utc)
    chart_fn = getattr(scanner_mod, "render_structure_chart_bytes", None)

    for symbol in SCAN_UNIVERSE:
        if not is_market_open(symbol, now_utc):
            logger.debug("Skipping %s in universe scan: market closed", symbol)
            continue

        for htf_tf, ltf_tf in TF_PAIRS:
            try:
                htf_cfg = _resolve_tf_config(htf_tf)
                htf_snap = await fetch_snapshot_async(
                    symbol, period=htf_cfg["period"], interval=htf_cfg["interval"]
                )
                htf_candles = _extract_closed_candles_for_tf(htf_snap, htf_tf, now_utc)
                htf_sig = check_htf_rejection(symbol, htf_tf, htf_candles)
                if htf_sig is None:
                    continue

                ltf_cfg = _resolve_tf_config(ltf_tf)
                ltf_snap = await fetch_snapshot_async(
                    symbol, period=ltf_cfg["period"], interval=ltf_cfg["interval"]
                )
                ltf_candles = _extract_closed_candles_for_tf(ltf_snap, ltf_tf, now_utc)
                bos_sig = check_ltf_bos(
                    symbol, ltf_tf, ltf_candles, htf_sig.direction, htf_sig.timestamp
                )
                if bos_sig is None:
                    continue

                dedup_key = _build_universe_dedup_key(
                    symbol=symbol,
                    htf_tf=htf_tf,
                    ltf_tf=ltf_tf,
                    direction=bos_sig.direction,
                    signal_ts=bos_sig.timestamp,
                )

                already_sent = (
                    db.has_sent_universe_signal(dedup_key)
                    if hasattr(db, "has_sent_universe_signal")
                    else dedup_key in seen_fallback
                )
                if already_sent:
                    continue

                msg = _format_strategy_message(
                    bos_sig,
                    stage_label="LTF BOS Confirmed",
                    htf_tf=htf_tf,
                    ltf_tf=ltf_tf,
                )
                chart_bytes = (
                    chart_fn(
                        symbol=symbol,
                        timeframe=ltf_tf,
                        candles=ltf_candles,
                        signal=bos_sig,
                    )
                    if callable(chart_fn)
                    else None
                )

                if chart_bytes:
                    await context.bot.send_photo(
                        chat_id=settings.telegram_chat_id,
                        photo=chart_bytes,
                        caption=msg,
                        parse_mode="HTML",
                    )
                else:
                    await context.bot.send_message(
                        chat_id=settings.telegram_chat_id,
                        text=msg,
                        parse_mode="HTML",
                    )

                if hasattr(db, "mark_universe_signal_sent"):
                    db.mark_universe_signal_sent(
                        dedup_key=dedup_key,
                        symbol=symbol,
                        htf_tf=htf_tf,
                        ltf_tf=ltf_tf,
                        direction=bos_sig.direction,
                        signal_ts=bos_sig.timestamp.isoformat(),
                    )
                seen_fallback.add(dedup_key)

                logger.info(
                    "Universe signal sent: %s (%s->%s) %s @ %s",
                    symbol,
                    htf_tf,
                    ltf_tf,
                    bos_sig.direction,
                    bos_sig.timestamp.isoformat(),
                )
            except MarketDataError as exc:
                logger.warning(
                    "Market data error scanning %s (%s->%s): %s",
                    symbol,
                    htf_tf,
                    ltf_tf,
                    exc,
                )
            except Exception:
                logger.exception("Error scanning %s (%s->%s)", symbol, htf_tf, ltf_tf)


async def _error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Log uncaught handler/job exceptions and notify the user in chat when possible."""
    logger.exception("Unhandled error in Telegram bot", exc_info=context.error)
    if isinstance(update, Update) and update.effective_message:
        await update.effective_message.reply_text("An error occurred while processing your request.")


def main() -> None:
    """Initialize storage, handlers, Telegram Application, split scan jobs, and polling."""
    db = AlertDatabase(settings.db_path)
    handlers = make_handlers(db)

    request = HTTPXRequest(
        connection_pool_size=8,
        connect_timeout=settings.request_timeout_seconds,
        read_timeout=settings.request_timeout_seconds,
        write_timeout=settings.request_timeout_seconds,
        proxy=settings.telegram_proxy_url,
    )

    app = (
        ApplicationBuilder()
        .token(settings.telegram_bot_token)
        .request(request)
        .build()
    )
    app.bot_data["db"] = db

    for cmd_name in (
        "start",
        "help",
        "add",
        "list",
        "del",
        "price",
        "watch",
        "watches",
        "unwatch",
        "bos",
        "unbos",
    ):
        if cmd_name in handlers:
            app.add_handler(CommandHandler(cmd_name, handlers[cmd_name]))

    if "natural" in handlers:
        app.add_handler(
            MessageHandler(filters.TEXT & ~filters.COMMAND, handlers["natural"])
        )

    app.add_error_handler(_error_handler)

    if app.job_queue is None:
        raise RuntimeError(
            "JobQueue is unavailable. Install with: pip install 'python-telegram-bot[job-queue]'"
        )

    # Fast loop for price alerts, watches, and one-shot BOS monitors
    app.job_queue.run_repeating(
        callback=_price_alert_job,
        interval=settings.poll_interval_seconds,
        first=5.0,
        name="price_scanner",
    )

    # 30-minute loop for full-universe multi-timeframe structure scan
    app.job_queue.run_repeating(
        callback=_universe_scan_job,
        interval=UNIVERSE_SCAN_INTERVAL_SECONDS,
        first=15.0,
        name="universe_scanner",
    )

    logger.info(
        "Starting bot (price_interval=%ss, universe_interval=%ss, symbols=%s, db=%s)",
        settings.poll_interval_seconds,
        UNIVERSE_SCAN_INTERVAL_SECONDS,
        len(SCAN_UNIVERSE),
        settings.db_path,
    )
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()