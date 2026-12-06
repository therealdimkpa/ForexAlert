"""Telegram command handlers for managing price alert rules and checking spot prices."""

# Standard library and Telegram Bot API imports.
import logging

from telegram import Update
from telegram.ext import ContextTypes  # type: ignore[import-not-found]

# Application settings, market snapshot client, and SQLite rule persistence.
from config import settings
from market.client import MarketDataError, fetch_snapshot_async
from storage.db import AlertDatabase

# Module-level logger for unexpected errors in command handlers.
logger = logging.getLogger(__name__)


def _is_authorized(update: Update) -> bool:
    """Allow all users if ALLOWED_USER_ID is unset; otherwise match sender ID."""
    # Open access when no restriction is configured in settings.
    if settings.allowed_user_id is None:
        return True
    user = update.effective_user
    return user is not None and user.id == settings.allowed_user_id


async def _reject_unauthorized(update: Update) -> None:
    """Send a standard rejection reply when an unauthorized user invokes a command."""
    if update.effective_message:
        await update.effective_message.reply_text("You are not authorized to manage alert rules.")


def _parse_add_args(args: list[str]) -> tuple[str, str, float, str | None, int, bool]:
    """Parse '/add EUR/USD above 1.1000 prior=below cooldown=60 once'."""
    # Require at least <SYMBOL>, <direction>, and <target_price>.
    if len(args) < 3:
        raise ValueError(
            "Usage: /add <SYMBOL> <above|below> <PRICE> [prior=below|above] [cooldown=MINUTES] [once]"
        )

    symbol = args[0].strip().upper()
    direction = args[1].strip().lower()
    if direction not in ("above", "below"):
        raise ValueError("Direction must be 'above' or 'below'.")

    # Parse and validate a positive numeric target price.
    try:
        target_price = float(args[2])
    except ValueError as exc:
        raise ValueError(f"Invalid target price: {args[2]!r}") from exc
    if target_price <= 0:
        raise ValueError("Target price must be greater than 0.")

    # Default options for repeating rules with a 60-minute cooldown and no prior-side gate.
    require_prior_side: str | None = None
    cooldown_minutes = 60
    one_shot = False

    # Parse optional trailing modifiers in any order.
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
            "Price Alert Bot Commands:\n"
            "/add <SYMBOL> <above|below> <PRICE> [prior=below|above] [cooldown=MIN] [once]\n"
            "/list — Show all alert rules\n"
            "/del <ID> — Delete a rule by ID"
        )
        await update.effective_message.reply_text(msg)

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
            # Persist the new rule in the shared SQLite database instance.
            rule = db.add_rule(
                symbol=symbol,
                direction=direction,
                target_price=target_price,
                require_prior_side=prior_side,
                cooldown_minutes=cooldown,
                one_shot=one_shot,
            )
        except ValueError as exc:
            await update.effective_message.reply_text(f"Invalid input: {exc}")
            return

        mode_text = "one-shot" if rule.one_shot else f"cooldown {rule.cooldown_minutes}m"
        prior_text = f", prior={rule.require_prior_side}" if rule.require_prior_side else ""
        await update.effective_message.reply_text(
            f"Rule #{rule.rule_id} added: {rule.symbol} {rule.direction} {rule.target_price} ({mode_text}{prior_text})"
        )

    async def list_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """List all stored rules (both enabled and disabled) along with their latest price."""
        if not _is_authorized(update):
            await _reject_unauthorized(update)
            return
        if not update.effective_message:
            return

        rows = db.list_rules(only_enabled=False)
        if not rows:
            await update.effective_message.reply_text("No price rules configured yet. Use /add to create one.")
            return

        lines = ["Configured Price Rules:"]
        for rule, last_price, _ in rows:
            status = "ON" if rule.enabled else "OFF"
            last_str = f"{last_price}" if last_price is not None else "n/a"
            prior_str = f" [prior={rule.require_prior_side}]" if rule.require_prior_side else ""
            once_str = " [once]" if rule.one_shot else f" [cd={rule.cooldown_minutes}m]"
            lines.append(
                f"#{rule.rule_id} [{status}] {rule.symbol} {rule.direction} {rule.target_price}"
                f"{prior_str}{once_str} | last={last_str}"
            )

        await update.effective_message.reply_text("\n".join(lines))

    async def del_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Delete a rule by numeric ID and report whether it existed."""
        if not _is_authorized(update):
            await _reject_unauthorized(update)
            return
        if not update.effective_message:
            return

        args = context.args or []
        if len(args) != 1:
            await update.effective_message.reply_text("Usage: /del <RULE_ID>")
            return

        try:
            rule_id = int(args[0])
        except ValueError:
            await update.effective_message.reply_text("Rule ID must be a number.")
            return

        deleted = db.delete_rule(rule_id)
        if deleted:
            await update.effective_message.reply_text(f"Deleted rule #{rule_id}.")
        else:
            await update.effective_message.reply_text(f"Rule #{rule_id} not found.")

    async def price_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Fetch an immediate MarketSnapshot for a symbol and reply with the latest price."""
        if not update.effective_message:
            return
        if not _is_authorized(update):
            await update.effective_message.reply_text("Unauthorized user.")
            return

        args = context.args or []
        if len(args) != 1:
            await update.effective_message.reply_text(
                "Usage: /price <SYMBOL> (e.g., /price BTC/USD or /price EUR/USD)"
            )
            return

        raw_symbol = args[0].strip().upper()
        try:
            # Query market data asynchronously so polling stays responsive during network I/O.
            snapshot = await fetch_snapshot_async(raw_symbol)
        except MarketDataError as exc:
            await update.effective_message.reply_text(f"Could not fetch price for {raw_symbol}: {exc}")
            return
        except Exception:
            logger.exception("Unexpected error in /price for %s", raw_symbol)
            await update.effective_message.reply_text(f"Unexpected error fetching price for {raw_symbol}.")
            return

        await update.effective_message.reply_text(
            f"{snapshot.symbol} ({snapshot.yf_symbol}): {snapshot.latest_price:,.5f}\n"
            f"Interval: {snapshot.interval} | UTC: {snapshot.fetched_at:%Y-%m-%d %H:%M:%S}"
        )

    # Map command names to coroutines for registration in main.py.
    return {
        "start": start_cmd,
        "add": add_cmd,
        "list": list_cmd,
        "del": del_cmd,
        "price": price_cmd,
    }