"""Periodic background scanner for evaluating price alert rules and sending Telegram notifications."""

# Standard library imports for grouping rules by symbol, UTC timestamps, and structured logging.
import logging
from collections import defaultdict
from datetime import datetime, timezone

# Telegram job callback context used to send outbound alert messages.
from telegram.ext import ContextTypes

# Application configuration, market data client/snapshot models, rule evaluator, and SQLite store.
from config import settings
from market.client import MarketDataError, MarketSnapshot, fetch_snapshot_async
from market.evaluator import PriceRule, evaluate_price_rule
from storage.db import AlertDatabase

# Module-level logger for tracking fetch warnings, send failures, and unexpected scan errors.
logger = logging.getLogger(__name__)


def _format_alert_message(rule: PriceRule, snapshot: MarketSnapshot, reason: str) -> str:
    """Build a human-readable Telegram alert message for a triggered price rule."""
    # Label whether the rule disables after firing ("ONE-SHOT") or enforces a repeat cooldown ("CD <N>m").
    mode_tag = "ONE-SHOT" if rule.one_shot else f"CD {rule.cooldown_minutes}m"
    return (
        f"Price Alert [{mode_tag}] — Rule #{rule.rule_id}\n"
        f"Symbol: {rule.symbol} ({snapshot.yf_symbol})\n"
        f"Condition: {rule.direction.upper()} {rule.target_price}\n"
        f"Current Price: {snapshot.latest_price}\n"
        f"Detail: {reason}"
    )


async def run_price_scan(context: ContextTypes.DEFAULT_TYPE, db: AlertDatabase) -> None:
    """Fetch latest market snapshots for active rules, evaluate triggers, and send Telegram alerts."""
    # Pull only enabled rules so paused or completed one-shot rules are skipped.
    active_rows = db.list_rules(only_enabled=True)
    if not active_rows:
        return

    # Group multiple rules sharing the same symbol so yfinance is queried once per symbol per scan.
    grouped: dict[str, list[tuple[PriceRule, float | None, datetime | None]]] = defaultdict(list)
    for rule, last_price, last_alert_at in active_rows:
        grouped[rule.symbol].append((rule, last_price, last_alert_at))

    # Capture a single UTC scan timestamp for consistent cooldown comparisons across rules.
    now_utc = datetime.now(timezone.utc)

    for symbol, entries in grouped.items():
        # Fetch market data off the event loop via async wrapper; isolate failures per symbol
        # so one bad symbol or transient network issue does not block other symbols.
        try:
            snapshot = await fetch_snapshot_async(symbol)
        except MarketDataError as exc:
            logger.warning("Skipping %s after market data error: %s", symbol, exc)
            continue
        except Exception:
            logger.exception("Unexpected error fetching snapshot for %s", symbol)
            continue

        price = snapshot.latest_price

        # Evaluate every active rule watching this symbol against the newly fetched price.
        for rule, last_price, last_alert_at in entries:
            result = evaluate_price_rule(
                rule=rule,
                price=price,
                last_price=last_price,
                last_alert_at=last_alert_at,
                now_utc=now_utc,
            )

            # When no alert is needed, still record the latest observed price for next-scan comparisons.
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
                # If Telegram delivery fails, update last_price and skip record_alert_triggered
                # so the rule can retry on a subsequent scan instead of locking out or disabling early.
                logger.exception("Failed sending Telegram alert for rule #%s", rule.rule_id)
                db.update_last_price(rule.rule_id, price)
                continue

            # Persist trigger timestamp, latest price, and one-shot disable state after successful send.
            db.record_alert_triggered(
                rule_id=rule.rule_id,
                price=price,
                one_shot=rule.one_shot,
                triggered_at=now_utc,
            )
            
# Delete the rule only after Telegram confirms delivery so failed sends can retry.
            deleted = db.delete_rule(rule.rule_id)
            if not deleted:
                logger.warning("Rule #%s was already removed before post-alert deletion", rule.rule_id)            