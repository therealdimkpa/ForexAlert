# periodic background checks

import logging
from collections import defaultdict
from datetime import datetime, timezone

from telegram.ext import ContextTypes  # type: ignore[import-not-found]

from config import settings
from market.client import MarketDataError, fetch_latest_price_async
from market.evaluator import PriceRule, evaluate_price_rule
from storage.db import AlertDatabase

logger = logging.getLogger(__name__)


def _format_alert_message(rule: PriceRule, price: float, reason: str) -> str:
    mode_tag = "ONE-SHOT" if rule.one_shot else f"CD {rule.cooldown_minutes}m"
    return (
        f"Price Alert [{mode_tag}] — Rule #{rule.rule_id}\n"
        f"Symbol: {rule.symbol}\n"
        f"Condition: {rule.direction.upper()} {rule.target_price}\n"
        f"Current Price: {price}\n"
        f"Detail: {reason}"
    )


async def run_price_scan(context: ContextTypes.DEFAULT_TYPE, db: AlertDatabase) -> None:
    """Fetch latest prices for active rules, evaluate triggers, and send Telegram alerts."""
    active_rows = db.list_rules(only_enabled=True)
    if not active_rows:
        return

    grouped: dict[str, list[tuple[PriceRule, float | None, datetime | None]]] = defaultdict(list)
    for rule, last_price, last_alert_at in active_rows:
        grouped[rule.symbol].append((rule, last_price, last_alert_at))

    now_utc = datetime.now(timezone.utc)

    for symbol, entries in grouped.items():
        try:
            price = await fetch_latest_price_async(symbol)
        except MarketDataError as exc:
            logger.warning("Skipping %s after market data error: %s", symbol, exc)
            continue
        except Exception:
            logger.exception("Unexpected error fetching price for %s", symbol)
            continue

        for rule, last_price, last_alert_at in entries:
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

            text = _format_alert_message(rule, price, result.reason)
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