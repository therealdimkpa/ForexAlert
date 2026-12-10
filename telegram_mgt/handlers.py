"""Telegram command handlers for managing price alert rules and checking spot prices."""

# Standard library and Telegram Bot API imports.
import html
import logging
from datetime import datetime, timezone

from telegram import Update
from telegram.ext import ContextTypes  # type: ignore[import-not-found]

# Application settings, market snapshot client, and SQLite rule persistence.
from config import settings
from market.client import MarketDataError, fetch_snapshot_async
from storage.db import AlertDatabase

# Module-level logger for unexpected errors in command handlers.
logger = logging.getLogger(__name__)


def fmt_price(value: float) -> str:
    """Format prices cleanly across FX, crypto, and commodities."""
    if abs(value) >= 100:
        return f"{value:,.2f}"
    if abs(value) >= 1:
        return f"{value:,.4f}"
    return f"{value:,.6f}"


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


def _format_error(message: str) -> str:
    """Format user-facing error or validation feedback in HTML."""
    return f"⚠️ <b>Error:</b> {html.escape(message)}"


def _is_authorized(update: Update) -> bool:
    """Allow all users if ALLOWED_USER_ID is unset; otherwise match sender ID."""
    if settings.allowed_user_id is None:
        return True
    user = update.effective_user
    return user is not None and user.id == settings.allowed_user_id


async def _reject_unauthorized(update: Update) -> None:
    """Send a standard HTML rejection reply when an unauthorized user invokes a command."""
    if update.effective_message:
        await update.effective_message.reply_text(
            _format_error("You are not authorized to manage alert rules."),
            parse_mode="HTML",
        )


def _parse_add_args(args: list[str]) -> tuple[str, str, float, str | None, int, bool]:
    """Parse '/add EUR/USD above 1.1000 prior=below cooldown=60 once'."""
    if len(args) < 3:
        raise ValueError(
            "Usage: /add <SYMBOL> <above|below> <PRICE> [prior=below|above] [cooldown=MIN] [once]"
        )

    symbol = args[0].strip().upper()
    direction = args[1].strip().lower()
    if direction not in ("above", "below"):
        raise ValueError("Direction must be 'above' or 'below'.")

    try:
        target_price = float(args[2])
    except ValueError as exc:
        raise ValueError(f"Invalid target price: {args[2]!r}") from exc
    if target_price <= 0:
        raise ValueError("Target price must be greater than 0.")

    require_prior_side: str | None = None
    cooldown_minutes = 60
    one_shot = False

    for token in args[3:]:
        part = token.strip().lower()
        if part == "once":
            one_shot = True
        elif part.startswith("prior="):
            side = part.split("=", 1)[1]
            if side not in ("above", "below"):
                raise ValueError("prior= must be 'above' or 'below'.")
            require_prior_side = side
        elif part.startswith("cooldown="):
            raw_cd = part.split("=", 1)[1]
            try:
                cooldown_minutes = int(raw_cd)
            except ValueError as exc:
                raise ValueError(f"Invalid cooldown minutes: {raw_cd!r}") from exc
            if cooldown_minutes < 0:
                raise ValueError("Cooldown minutes cannot be negative.")
        else:
            raise ValueError(f"Unknown option: {token!r}")

    return symbol, direction, target_price, require_prior_side, cooldown_minutes, one_shot


def make_handlers(db: AlertDatabase):
    """Create bound command handler coroutines sharing an AlertDatabase instance."""

    async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Send available bot commands and usage syntax."""
        if not _is_authorized(update):
            await _reject_unauthorized(update)
            return
        if not update.effective_message:
            return

        msg = (
            "🤖 <b>Price Alert Bot Commands</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "• <code>/add &lt;SYMBOL&gt; &lt;above|below&gt; &lt;PRICE&gt; [prior=below|above] [cooldown=MIN] [once]</code>\n"
            "• <code>/list</code> — Show all alert rules\n"
            "• <code>/del &lt;ID&gt;</code> — Delete a rule by ID\n"
            "• <code>/price &lt;SYMBOL&gt;</code> — Check latest market quote"
        )
        await update.effective_message.reply_text(msg, parse_mode="HTML")

    async def add_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Validate arguments, insert a new alert rule into SQLite, and confirm creation."""
        if not _is_authorized(update):
            await _reject_unauthorized(update)
            return
        if not update.effective_message:
            return

        try:
            symbol, direction, target_price, prior_side, cooldown, one_shot = _parse_add_args(
                context.args or []
            )
            rule = db.add_rule(
                symbol=symbol,
                direction=direction,
                target_price=target_price,
                require_prior_side=prior_side,
                cooldown_minutes=cooldown,
                one_shot=one_shot,
            )
        except ValueError as exc:
            await update.effective_message.reply_text(_format_error(str(exc)), parse_mode="HTML")
            return

        mode_text = "One-shot (auto-delete)" if rule.one_shot else f"Cooldown {rule.cooldown_minutes}m"
        prior_text = f"\n• <b>Prior Side:</b> <code>{html.escape(rule.require_prior_side)}</code>" if rule.require_prior_side else ""
        msg = (
            f"✅ <b>Alert Armed</b> · <code>#{rule.rule_id}</code>\n"
            f"• <b>Asset:</b> <code>{html.escape(rule.symbol)}</code>\n"
            f"• <b>Target:</b> {html.escape(rule.direction.upper())} <b>{fmt_price(rule.target_price)}</b>\n"
            f"• <b>Mode:</b> {html.escape(mode_text)}{prior_text}"
        )
        await update.effective_message.reply_text(msg, parse_mode="HTML")

    async def list_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """List all stored rules (both enabled and disabled) along with their latest price."""
        if not _is_authorized(update):
            await _reject_unauthorized(update)
            return
        if not update.effective_message:
            return

        rows = db.list_rules(only_enabled=False)
        if not rows:
            await update.effective_message.reply_text(
                "📭 <b>No price rules configured yet.</b>\nUse <code>/add</code> to create one.",
                parse_mode="HTML",
            )
            return

        lines = [f"📋 <b>Configured Price Rules ({len(rows)})</b>\n"]
        for rule, last_price, _ in rows:
            status_badge = "🟢 ON" if rule.enabled else "⏸ OFF"
            last_str = fmt_price(last_price) if last_price is not None else "n/a"
            prior_str = f" · <i>prior={html.escape(rule.require_prior_side)}</i>" if rule.require_prior_side else ""
            mode_str = " · <i>once</i>" if rule.one_shot else f" · <i>cd={rule.cooldown_minutes}m</i>"
            lines.append(
                f"<code>#{rule.rule_id}</code> {status_badge} <b>{html.escape(rule.symbol)}</b> "
                f"{html.escape(rule.direction.upper())} <b>{fmt_price(rule.target_price)}</b>"
                f"{prior_str}{mode_str} | Last: <code>{last_str}</code>"
            )

        await update.effective_message.reply_text("\n".join(lines), parse_mode="HTML")

    async def del_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Delete a rule by numeric ID and report whether it existed."""
        if not _is_authorized(update):
            await _reject_unauthorized(update)
            return
        if not update.effective_message:
            return

        args = context.args or []
        if len(args) != 1:
            await update.effective_message.reply_text(
                _format_error("Usage: /del <RULE_ID>"),
                parse_mode="HTML",
            )
            return

        try:
            rule_id = int(args[0])
        except ValueError:
            await update.effective_message.reply_text(
                _format_error("Rule ID must be a number."),
                parse_mode="HTML",
            )
            return

        deleted = db.delete_rule(rule_id)
        if deleted:
            await update.effective_message.reply_text(
                f"🗑 <b>Deleted rule</b> <code>#{rule_id}</code>.",
                parse_mode="HTML",
            )
        else:
            await update.effective_message.reply_text(
                _format_error(f"Rule #{rule_id} not found."),
                parse_mode="HTML",
            )

    async def price_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Fetch an immediate MarketSnapshot for a symbol and reply with the latest price."""
        if not update.effective_message:
            return
        if not _is_authorized(update):
            await _reject_unauthorized(update)
            return

        args = context.args or []
        if len(args) != 1:
            await update.effective_message.reply_text(
                _format_error("Usage: /price <SYMBOL> (e.g., /price BTC/USD or /price GC=F)"),
                parse_mode="HTML",
            )
            return

        raw_symbol = args[0].strip().upper()
        try:
            snapshot = await fetch_snapshot_async(raw_symbol)
        except MarketDataError as exc:
            await update.effective_message.reply_text(
                _format_error(f"Could not fetch price for {raw_symbol}: {exc}"),
                parse_mode="HTML",
            )
            return
        except Exception:
            logger.exception("Unexpected error in /price for %s", raw_symbol)
            await update.effective_message.reply_text(
                _format_error(f"Unexpected error fetching price for {raw_symbol}."),
                parse_mode="HTML",
            )
            return

        fetched_utc = snapshot.fetched_at.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        msg = (
            f"💹 <b>{html.escape(snapshot.symbol)}</b> (<code>{html.escape(snapshot.yf_symbol)}</code>) — "
            f"<b>{fmt_price(snapshot.latest_price)}</b>\n"
            f"🕒 <i>{html.escape(snapshot.interval)} · {fetched_utc} UTC</i>"
        )
        await update.effective_message.reply_text(msg, parse_mode="HTML")

    return {
        "start": start_cmd,
        "add": add_cmd,
        "list": list_cmd,
        "del": del_cmd,
        "price": price_cmd,
    }