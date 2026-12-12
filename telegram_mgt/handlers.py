"""Telegram command handlers for managing price alert rules, strategy watches, and BOS monitors."""

from __future__ import annotations

import logging
import re

from telegram import Update  # type: ignore[import-not-found]
from telegram.ext import ContextTypes  # type: ignore[import-not-found]

from config import settings
from market.client import MarketDataError, fetch_snapshot_async
from storage.db import AlertDatabase
from telegram_mgt.formatters import (
    format_bos_monitor_added,
    format_error,
    format_help,
    format_rule_armed,
    format_rules_list,
    format_spot_price,
    format_strategy_watch_added,
    format_strategy_watches_list,
    format_triggered_alert,
)

__all__ = [
    "format_triggered_alert",
    "make_handlers",
    "parse_natural_alert",
    "parse_natural_bos_monitor",
]

logger = logging.getLogger(__name__)

_STRATEGY_PAIR_PRESETS: dict[str, tuple[str, str]] = {
    "1": ("1w", "1d"),
    "2": ("1d", "4h"),
    "3": ("4h", "30m"),
}

_TF_ALIASES: dict[str, str] = {
    "15m": "15m",
    "15min": "15m",
    "15mins": "15m",
    "30m": "30m",
    "30min": "30m",
    "30mins": "30m",
    "1h": "1h",
    "1hr": "1h",
    "1hour": "1h",
    "4h": "4h",
    "4hr": "4h",
    "4hours": "4h",
    "1d": "1d",
    "1day": "1d",
    "daily": "1d",
}

_ALIAS_PATTERN = re.compile(
    r"\b(crude oil|natural gas|gold|silver|oil|crude|wti|brent|copper|platinum|palladium|"
    r"bitcoin|ethereum|solana|xau/usd|xauusd|xag/usd|xagusd|xau|xag|dxy|us30|us100|us500|sp500|nasdaq|dow)\b",
    re.IGNORECASE,
)
_PAIR_OR_TICKER_PATTERN = re.compile(
    r"\b([A-Za-z0-9]{2,10}(?:[=/_-][A-Za-z0-9]{2,6})?)\b"
)
_TF_PATTERN = re.compile(
    r"\b(15m|15mins?|30m|30mins?|1h|1hr|1hour|4h|4hr|4hours|1d|1day|daily)\b",
    re.IGNORECASE,
)
_TF_NUMBER_PATTERN = re.compile(
    r"(?<!\w)(\d{1,3}(?:,\d{3})*(?:\.\d+)?|\d+(?:\.\d+)?)(?=(?:mins?|hrs?|hours?|days?|[mhd])\b)",
    re.IGNORECASE,
)
_PRICE_PATTERN = re.compile(r"(?<!\w)(\d{1,3}(?:,\d{3})*(?:\.\d+)?|\d+(?:\.\d+)?)(?!\w)")
_BOS_MONITOR_PATTERN = re.compile(
    r"\b(?:monit(?:or|on)|watch|check|alert(?:\s+me)?)\b.*\bbos\b",
    re.IGNORECASE,
)


def _normalize_timeframe(token: str) -> str | None:
    """Normalize timeframe strings like '30min', '4hr', or 'tf=4h' into '15m'|'30m'|'1h'|'4h'|'1d'."""
    cleaned = token.strip().lower()
    if cleaned.startswith("tf="):
        cleaned = cleaned.split("=", 1)[1]
    return _TF_ALIASES.get(cleaned)


def parse_natural_bos_monitor(text: str) -> dict[str, str] | None:
    """Parse phrases like 'monitor EURUSD 30min bearish BOS' or 'moniton EURUSD 30m bos'."""
    cleaned = text.strip()
    if not cleaned or not _BOS_MONITOR_PATTERN.search(cleaned):
        return None

    lower = cleaned.lower()
    if re.search(r"\b(bearish|sell|short|down)\b", lower):
        direction = "bearish"
    elif re.search(r"\b(bullish|buy|long|up)\b", lower):
        direction = "bullish"
    else:
        direction = "any"

    tf_match = _TF_PATTERN.search(lower)
    timeframe = _normalize_timeframe(tf_match.group(1)) if tf_match else None
    if timeframe is None:
        return None

    alias_match = _ALIAS_PATTERN.search(cleaned)
    if alias_match:
        symbol = alias_match.group(1).upper()
    else:
        stop_words = {
            "MONITOR", "MONITON", "WATCH", "ALERT", "CHECK", "ME", "FOR", "ON", "A", "AN",
            "THE", "BOS", "BREAK", "STRUCTURE", "BEARISH", "BULLISH", "SELL",
            "BUY", "LONG", "SHORT", "ANY", "WHEN", "THERE", "IS",
        }
        candidates = [
            m.group(1).upper()
            for m in _PAIR_OR_TICKER_PATTERN.finditer(cleaned)
            if m.group(1).upper() not in stop_words
            and not re.fullmatch(r"\d+(?:mins?|hrs?|hours?|days?|[mhd])", m.group(1), re.I)
        ]
        if not candidates:
            return None
        symbol = candidates[0]

    return {
        "symbol": symbol,
        "timeframe": timeframe,
        "direction": direction,
    }


def parse_natural_alert(text: str) -> dict[str, object] | None:
    """Parse natural-language alert requests; return None if no clear price/direction is found."""
    cleaned = text.strip()
    if not cleaned:
        return None

    lower = cleaned.lower()

    if re.search(r"\b(below|under)\b", lower):
        direction = "below"
    elif re.search(r"\b(above|over)\b", lower):
        direction = "above"
    else:
        return None

    alias_match = _ALIAS_PATTERN.search(cleaned)
    if alias_match:
        raw_symbol = alias_match.group(1).upper()
    else:
        stop_words = {
            "ALERT", "ME", "WHEN", "AT", "ON", "THE", "A", "AN", "IS", "CLOSES",
            "CLOSE", "CLOSING", "CANDLE", "BAR", "ABOVE", "BELOW", "OVER", "UNDER",
            "ONCE", "ONE-SHOT", "ONESHOT", "PRIOR", "COOLDOWN", "FOR", "TO", "PRICE",
            "MARKET", "DAILY",
        }
        candidates = [
            m.group(1).upper()
            for m in _PAIR_OR_TICKER_PATTERN.finditer(cleaned)
            if m.group(1).upper() not in stop_words
            and not re.fullmatch(r"\d+(?:mins?|hrs?|hours?|days?|[mhd])", m.group(1), re.I)
        ]
        if not candidates:
            return None
        raw_symbol = candidates[0]

    without_tf_nums = _TF_NUMBER_PATTERN.sub(" ", cleaned)
    prices = [float(m.group(1).replace(",", "")) for m in _PRICE_PATTERN.finditer(without_tf_nums)]
    if not prices:
        return None
    target_price = prices[-1]
    if target_price <= 0:
        return None

    tf_match = _TF_PATTERN.search(lower)
    timeframe = _normalize_timeframe(tf_match.group(1)) if tf_match else None
    close_only = bool(re.search(r"\b(close|closes|closing)\b", lower))
    if close_only and timeframe is None:
        timeframe = "1h"

    one_shot = bool(re.search(r"\b(once|one-shot|oneshot)\b", lower))

    prior_match = re.search(r"\bprior[=\s]+(above|below)\b", lower)
    require_prior_side = prior_match.group(1) if prior_match else None

    return {
        "symbol": raw_symbol,
        "direction": direction,
        "target_price": target_price,
        "timeframe": timeframe,
        "close_only": close_only,
        "one_shot": one_shot,
        "require_prior_side": require_prior_side,
    }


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
            format_error("You are not authorized to manage alert rules."),
            parse_mode="HTML",
        )


def _parse_add_args(
    args: list[str],
) -> tuple[str, str, float, str | None, int, bool, str | None, bool]:
    """Parse '/add GOLD below 3715 at 30min close' or '/add EUR/USD above 1.1000 prior=below cooldown=60 once'."""
    if len(args) < 3:
        raise ValueError(
            "Usage: /add <SYMBOL> <above|below> <PRICE> [at <TF> close] [prior=below|above] [cooldown=MIN] [once]"
        )

    symbol = args[0].strip().upper()
    direction = args[1].strip().lower()
    if direction not in ("above", "below"):
        raise ValueError("Direction must be 'above' or 'below'.")

    try:
        target_price = float(args[2].replace(",", ""))
    except ValueError as exc:
        raise ValueError(f"Invalid target price: {args[2]!r}") from exc
    if target_price <= 0:
        raise ValueError("Target price must be greater than 0.")

    require_prior_side: str | None = None
    cooldown_minutes = 60
    one_shot = False
    timeframe: str | None = None
    close_only = False

    filler_words = {"at", "on", "the", "candle", "bar"}

    for token in args[3:]:
        part = token.strip().lower()
        if part in filler_words:
            continue
        if part == "once":
            one_shot = True
        elif part in ("close", "closes", "closing"):
            close_only = True
        elif _normalize_timeframe(part) is not None:
            timeframe = _normalize_timeframe(part)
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

    if close_only and timeframe is None:
        timeframe = "1h"

    return (
        symbol,
        direction,
        target_price,
        require_prior_side,
        cooldown_minutes,
        one_shot,
        timeframe,
        close_only,
    )


def make_handlers(db: AlertDatabase):
    """Create bound command handler coroutines sharing an AlertDatabase instance."""

    async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Send available bot commands and usage syntax."""
        if not _is_authorized(update):
            await _reject_unauthorized(update)
            return
        if not update.effective_message:
            return

        await update.effective_message.reply_text(format_help(), parse_mode="HTML")

    async def add_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Validate arguments, insert a new alert rule into SQLite, and confirm creation."""
        if not _is_authorized(update):
            await _reject_unauthorized(update)
            return
        if not update.effective_message:
            return

        try:
            (
                symbol,
                direction,
                target_price,
                prior_side,
                cooldown,
                one_shot,
                timeframe,
                close_only,
            ) = _parse_add_args(context.args or [])
            rule = db.add_rule(
                symbol=symbol,
                direction=direction,
                target_price=target_price,
                require_prior_side=prior_side,
                cooldown_minutes=cooldown,
                one_shot=one_shot,
                timeframe=timeframe,
                close_only=close_only,
            )
        except ValueError as exc:
            await update.effective_message.reply_text(format_error(str(exc)), parse_mode="HTML")
            return

        await update.effective_message.reply_text(format_rule_armed(rule), parse_mode="HTML")

    async def list_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """List all stored rules (both enabled and disabled) along with their latest price."""
        if not _is_authorized(update):
            await _reject_unauthorized(update)
            return
        if not update.effective_message:
            return

        rows = db.list_rules(only_enabled=False)
        await update.effective_message.reply_text(format_rules_list(rows), parse_mode="HTML")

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
                format_error("Usage: /del <RULE_ID>"),
                parse_mode="HTML",
            )
            return

        try:
            rule_id = int(args[0])
        except ValueError:
            await update.effective_message.reply_text(
                format_error("Rule ID must be a number."),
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
                format_error(f"Rule #{rule_id} not found."),
                parse_mode="HTML",
            )

    async def watch_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Add a multi-timeframe strategy watch: /watch <SYMBOL> <1|2|3>."""
        if not _is_authorized(update):
            await _reject_unauthorized(update)
            return
        if not update.effective_message:
            return

        args = context.args or []
        if len(args) != 2:
            await update.effective_message.reply_text(
                format_error("Usage: /watch <SYMBOL> <1|2|3> (1: 1W/1D, 2: 1D/4H, 3: 4H/30m)"),
                parse_mode="HTML",
            )
            return

        symbol = args[0].strip().upper()
        preset_key = args[1].strip()
        pair = _STRATEGY_PAIR_PRESETS.get(preset_key)
        if pair is None:
            await update.effective_message.reply_text(
                format_error("Pair preset must be 1 (1W/1D), 2 (1D/4H), or 3 (4H/30m)."),
                parse_mode="HTML",
            )
            return

        htf_tf, ltf_tf = pair
        watch_id = db.add_strategy_watch(symbol=symbol, htf_tf=htf_tf, ltf_tf=ltf_tf)
        await update.effective_message.reply_text(
            format_strategy_watch_added(symbol, htf_tf, ltf_tf, watch_id=watch_id),
            parse_mode="HTML",
        )

    async def watches_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """List all active multi-timeframe strategy watches."""
        if not _is_authorized(update):
            await _reject_unauthorized(update)
            return
        if not update.effective_message:
            return

        watches = db.list_strategy_watches()
        await update.effective_message.reply_text(
            format_strategy_watches_list(watches),
            parse_mode="HTML",
        )

    async def unwatch_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Remove a strategy watch by numeric ID: /unwatch <ID>."""
        if not _is_authorized(update):
            await _reject_unauthorized(update)
            return
        if not update.effective_message:
            return

        args = context.args or []
        if len(args) != 1:
            await update.effective_message.reply_text(
                format_error("Usage: /unwatch <WATCH_ID>"),
                parse_mode="HTML",
            )
            return

        try:
            watch_id = int(args[0])
        except ValueError:
            await update.effective_message.reply_text(
                format_error("Watch ID must be a number."),
                parse_mode="HTML",
            )
            return

        deleted = db.delete_strategy_watch(watch_id)
        if deleted:
            await update.effective_message.reply_text(
                f"🛑 <b>Stopped strategy watch</b> <code>#{watch_id}</code>.",
                parse_mode="HTML",
            )
        else:
            await update.effective_message.reply_text(
                format_error(f"Strategy watch #{watch_id} not found."),
                parse_mode="HTML",
            )

    async def bos_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Arm a one-shot BOS monitor: /bos <SYMBOL> <TF> [bullish|bearish|any]."""
        if not _is_authorized(update):
            await _reject_unauthorized(update)
            return
        if not update.effective_message:
            return

        args = context.args or []
        if len(args) < 2 or len(args) > 3:
            await update.effective_message.reply_text(
                format_error("Usage: /bos <SYMBOL> <TF> [bullish|bearish|any]"),
                parse_mode="HTML",
            )
            return

        symbol = args[0].strip().upper()
        tf = _normalize_timeframe(args[1])
        if tf is None:
            await update.effective_message.reply_text(
                format_error(f"Unsupported timeframe: {args[1]!r} (use 15m, 30m, 1h, 4h, 1d)."),
                parse_mode="HTML",
            )
            return

        direction = args[2].strip().lower() if len(args) == 3 else "any"
        if direction not in ("bullish", "bearish", "any"):
            await update.effective_message.reply_text(
                format_error("Direction must be 'bullish', 'bearish', or 'any'."),
                parse_mode="HTML",
            )
            return

        monitor_id = db.add_bos_monitor(symbol=symbol, timeframe=tf, direction=direction)
        await update.effective_message.reply_text(
            format_bos_monitor_added(monitor_id, symbol, tf, direction),
            parse_mode="HTML",
        )

    async def unbos_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Cancel a BOS monitor by ID: /unbos <ID>."""
        if not _is_authorized(update):
            await _reject_unauthorized(update)
            return
        if not update.effective_message:
            return

        args = context.args or []
        if len(args) != 1 or not args[0].isdigit():
            await update.effective_message.reply_text(
                format_error("Usage: /unbos <MONITOR_ID>"),
                parse_mode="HTML",
            )
            return

        monitor_id = int(args[0])
        if db.delete_bos_monitor(monitor_id):
            await update.effective_message.reply_text(
                f"🗑 <b>Removed BOS monitor</b> <code>#{monitor_id}</code>.",
                parse_mode="HTML",
            )
        else:
            await update.effective_message.reply_text(
                format_error(f"BOS monitor #{monitor_id} not found."),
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
                format_error("Usage: /price <SYMBOL> (e.g., /price BTC/USD or /price GC=F)"),
                parse_mode="HTML",
            )
            return

        raw_symbol = args[0].strip().upper()
        try:
            snapshot = await fetch_snapshot_async(raw_symbol)
        except MarketDataError as exc:
            await update.effective_message.reply_text(
                format_error(f"Could not fetch price for {raw_symbol}: {exc}"),
                parse_mode="HTML",
            )
            return
        except Exception:
            logger.exception("Unexpected error in /price for %s", raw_symbol)
            await update.effective_message.reply_text(
                format_error(f"Unexpected error fetching price for {raw_symbol}."),
                parse_mode="HTML",
            )
            return

        msg = format_spot_price(
            symbol=snapshot.symbol,
            yf_symbol=snapshot.yf_symbol,
            price=snapshot.latest_price,
            interval=snapshot.interval,
            fetched_at=snapshot.fetched_at,
        )
        await update.effective_message.reply_text(msg, parse_mode="HTML")

    async def natural_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Handle plain-text natural-language BOS monitor and price alert prompts."""
        if not update.effective_message or not update.effective_message.text:
            return
        if not _is_authorized(update):
            await _reject_unauthorized(update)
            return

        text = update.effective_message.text

        bos_parsed = parse_natural_bos_monitor(text)
        if bos_parsed:
            monitor_id = db.add_bos_monitor(
                symbol=bos_parsed["symbol"],
                timeframe=bos_parsed["timeframe"],
                direction=bos_parsed["direction"],
            )
            await update.effective_message.reply_text(
                format_bos_monitor_added(
                    monitor_id,
                    bos_parsed["symbol"],
                    bos_parsed["timeframe"],
                    bos_parsed["direction"],
                ),
                parse_mode="HTML",
            )
            return

        parsed = parse_natural_alert(text)
        if not parsed:
            return

        rule = db.add_rule(
            symbol=str(parsed["symbol"]),
            direction=str(parsed["direction"]),
            target_price=float(parsed["target_price"]),
            require_prior_side=parsed["require_prior_side"] if isinstance(parsed["require_prior_side"], str) else None,
            one_shot=bool(parsed["one_shot"]),
            timeframe=parsed["timeframe"] if isinstance(parsed["timeframe"], str) else None,
            close_only=bool(parsed["close_only"]),
        )

        await update.effective_message.reply_text(format_rule_armed(rule), parse_mode="HTML")

    async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
            """Send detailed usage instructions and examples."""
            if not _is_authorized(update):
                await _reject_unauthorized(update)
                return
            if not update.effective_message:
                return

            await update.effective_message.reply_text(format_help(), parse_mode="HTML")
            
    return {
        "start": start_cmd,
        "add": add_cmd,
        "list": list_cmd,
        "del": del_cmd,
        "watch": watch_cmd,
        "watches": watches_cmd,
        "unwatch": unwatch_cmd,
        "help": help_cmd,
        "bos": bos_cmd,
        "unbos": unbos_cmd,
        "price": price_cmd,
        "natural": natural_cmd,
    }

