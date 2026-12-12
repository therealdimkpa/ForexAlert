"""HTML message formatting helpers for Telegram bot replies and alerts."""

from __future__ import annotations

import html
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from market.evaluator import PriceRule


def fmt_price(value: float) -> str:
    """Format prices cleanly across FX, crypto, and commodities."""
    if abs(value) >= 100:
        return f"{value:,.2f}"
    if abs(value) >= 1:
        return f"{value:,.4f}"
    return f"{value:,.6f}"


def format_error(message: str) -> str:
    """Format user-facing error or validation feedback in HTML."""
    return f"⚠️ <b>Error:</b> {html.escape(message)}"


def format_help() -> str:
    """Format detailed usage instructions and examples for all bot commands."""
    return (
        "🤖 <b>Forex &amp; Market Alert Bot Guide</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "<b>1. Price Alerts</b>\n"
        "• <code>/add &lt;SYMBOL&gt; &lt;above|below&gt; &lt;PRICE&gt; [at &lt;TF&gt; close] [prior=above|below] [cooldown=MIN] [once]</code>\n"
        "  <i>Example:</i> <code>/add GOLD below 3715 at 30min close once</code>\n"
        "• <code>/list</code> — View all price rules and last scanned prices\n"
        "• <code>/del &lt;ID&gt;</code> — Delete a price rule by ID\n"
        "• <code>/price &lt;SYMBOL&gt;</code> — Fetch current spot price (e.g., <code>/price EURUSD</code>)\n\n"
        "<b>2. Multi-Timeframe Strategy Watches</b>\n"
        "• <code>/watch &lt;SYMBOL&gt; &lt;1|2|3&gt;</code> — Track HTF rejection -&gt; LTF BOS\n"
        "  <code>1</code>: 1W / 1D · <code>2</code>: 1D / 4H · <code>3</code>: 4H / 30m\n"
        "• <code>/watches</code> — Show active strategy watches and current state\n"
        "• <code>/unwatch &lt;ID&gt;</code> — Stop and remove a strategy watch\n\n"
        "<b>3. One-Shot BOS Monitors (Auto-Remove)</b>\n"
        "• <code>/bos &lt;SYMBOL&gt; &lt;TF&gt; [bullish|bearish|any]</code>\n"
        "  <i>Example:</i> <code>/bos EURUSD 30m bearish</code>\n"
        "• <code>/unbos &lt;ID&gt;</code> — Cancel a pending BOS monitor\n\n"
        "<b>4. Natural Language Prompts</b>\n"
        "• Alert: <code>alert me when gold closes below 3715 on 30m once</code>\n"
        "• BOS monitor: <code>monitor EURUSD 30min bearish BOS</code>"
    )

def format_strategy_watch_added(
    symbol: str,
    htf: str,
    ltf: str,
    watch_id: int | None = None,
) -> str:
    """Format confirmation after adding a strategy watch."""
    id_suffix = f" · <code>#{watch_id}</code>" if watch_id is not None else ""
    return (
        f"🎯 <b>Strategy Watch Added</b>{id_suffix}\n"
        f"• <b>Asset:</b> <code>{html.escape(symbol)}</code>\n"
        f"• <b>HTF:</b> <code>{html.escape(htf.upper())}</code> (Rejection + Trend)\n"
        f"• <b>LTF:</b> <code>{html.escape(ltf.upper())}</code> (BOS Confirmation)"
    )


def format_strategy_watches_list(watches: Sequence[Mapping[str, Any]]) -> str:
    """Format active strategy watches for /watches output."""
    if not watches:
        return "📭 <b>No active strategy scans.</b>\nUse <code>/watch</code> to start one."

    lines = [f"🔭 <b>Active Strategy Watches ({len(watches)})</b>\n"]
    for w in watches:
        raw_status = str(w["status"] or "")
        status = raw_status.replace("_", " ")
        raw_trend = w["htf_trend"] if "htf_trend" in w.keys() else None
        trend = f" ({html.escape(str(raw_trend).upper())})" if raw_trend else ""
        lines.append(
            f"<code>#{w['id']}</code> <b>{html.escape(str(w['symbol']))}</b> | "
            f"<code>{html.escape(str(w['htf_tf']).upper())}/{html.escape(str(w['ltf_tf']).upper())}</code>\n"
            f"• Status: <code>{html.escape(status)}</code>{trend}"
        )
    return "\n".join(lines)


def format_rule_armed(rule: PriceRule) -> str:
    """Format confirmation message after a rule is persisted."""
    cond_extra = (
        f"\n• <b>Candle:</b> <code>{html.escape(rule.timeframe.upper())} {'Close' if rule.close_only else 'Live'}</code>"
        if rule.timeframe
        else ""
    )
    mode_text = "One-shot (auto-delete)" if rule.one_shot else f"Cooldown {rule.cooldown_minutes}m"
    prior_text = (
        f"\n• <b>Prior Side:</b> <code>{html.escape(rule.require_prior_side)}</code>"
        if rule.require_prior_side
        else ""
    )
    return (
        f"✅ <b>Alert Armed</b> · <code>#{rule.rule_id}</code>\n"
        f"• <b>Asset:</b> <code>{html.escape(rule.symbol)}</code>\n"
        f"• <b>Target:</b> {html.escape(rule.direction.upper())} <b>{fmt_price(rule.target_price)}</b>"
        f"{cond_extra}\n"
        f"• <b>Mode:</b> {html.escape(mode_text)}{prior_text}"
    )


def format_rules_list(
    rows: Sequence[tuple[PriceRule, float | None, datetime | None, datetime | None]],
) -> str:
    """Format stored rules for /list output."""
    if not rows:
        return "📭 <b>No price rules configured yet.</b>\nUse <code>/add</code> to create one."

    lines = [f"📋 <b>Configured Price Rules ({len(rows)})</b>\n"]
    for rule, last_price, _, _ in rows:
        status_badge = "🟢 ON" if rule.enabled else "⏸ OFF"
        last_str = fmt_price(last_price) if last_price is not None else "n/a"
        prior_str = f" · <i>prior={html.escape(rule.require_prior_side)}</i>" if rule.require_prior_side else ""
        tf_str = (
            f" · <i>{html.escape(rule.timeframe.upper())} {'close' if rule.close_only else 'live'}</i>"
            if rule.timeframe
            else ""
        )
        mode_str = " · <i>once</i>" if rule.one_shot else f" · <i>cd={rule.cooldown_minutes}m</i>"
        lines.append(
            f"<code>#{rule.rule_id}</code> {status_badge} <b>{html.escape(rule.symbol)}</b> "
            f"{html.escape(rule.direction.upper())} <b>{fmt_price(rule.target_price)}</b>"
            f"{tf_str}{prior_str}{mode_str} | Last: <code>{last_str}</code>"
        )
    return "\n".join(lines)


def format_spot_price(
    *,
    symbol: str,
    yf_symbol: str,
    price: float,
    interval: str,
    fetched_at: datetime,
) -> str:
    """Format an immediate market quote response for /price."""
    fetched_utc = fetched_at.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    return (
        f"💹 <b>{html.escape(symbol)}</b> (<code>{html.escape(yf_symbol)}</code>) — "
        f"<b>{fmt_price(price)}</b>\n"
        f"🕒 <i>{html.escape(interval)} · {fetched_utc} UTC</i>"
    )


def format_triggered_alert(
    *,
    rule_id: int,
    symbol: str,
    direction: str,
    target_price: float,
    observed_price: float,
    timeframe: str | None = None,
    close_only: bool = False,
    candle_close_utc: datetime | None = None,
    auto_deleted: bool = True,
) -> str:
    """Build a clean HTML Telegram alert message."""
    arrow = "📈" if direction == "above" else "📉"
    cond_label = f"{timeframe.upper()} Candle Close" if (close_only and timeframe) else "Spot Price"
    ts_utc = (candle_close_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    lifecycle_note = "🗑 Auto-removed after trigger" if auto_deleted else "🔁 Active"

    return (
        f"{arrow} <b>ALERT TRIGGERED</b> · <code>#{rule_id}</code>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"<b>Asset:</b> <code>{html.escape(symbol)}</code>\n"
        f"<b>Condition:</b> {html.escape(direction.upper())} <b>{fmt_price(target_price)}</b> ({html.escape(cond_label)})\n"
        f"<b>Trigger Price:</b> <b>{fmt_price(observed_price)}</b>\n"
        f"<b>Time (UTC):</b> <code>{ts_utc.strftime('%Y-%m-%d %H:%M')}</code>\n"
        f"<b>Status:</b> {html.escape(lifecycle_note)}"
    )
    
# In telegram_ui/formatters.py
def format_bos_monitor_added(
    monitor_id: int,
    symbol: str,
    timeframe: str,
    direction: str,
) -> str:
    """Format confirmation for a one-shot BOS monitor."""
    return (
        f"📡 <b>BOS Monitor Armed</b> · <code>#{monitor_id}</code>\n"
        f"• <b>Asset:</b> <code>{html.escape(symbol)}</code>\n"
        f"• <b>Timeframe:</b> <code>{html.escape(timeframe.upper())}</code>\n"
        f"• <b>Direction:</b> <code>{html.escape(direction.upper())}</code>\n"
        f"• <b>Lifecycle:</b> <i>Auto-removes after first BOS</i>"
    )
    
