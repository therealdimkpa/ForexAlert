"""Entry point for the Telegram price alert bot, background scanner job, and polling loop."""

# Standard library imports for logging configuration and WSGI placeholder import.
import logging

# Telegram Bot API types, application builder, command/job handlers, and HTTPX transport.
from telegram import Update
from telegram.ext import ApplicationBuilder, CommandHandler, ContextTypes
from telegram.request import HTTPXRequest

# Project configuration, scanner job, SQLite database layer, and command handler factory.
from config import settings
from jobs.scanner import run_price_scan
from storage.db import AlertDatabase
from telegram_mgt.handlers import make_handlers

# Configure root logging for bot lifecycle and error visibility, while quieting noisy HTTP/market logs.
logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    level=logging.INFO,
)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("yfinance").setLevel(logging.WARNING)

# Module-level logger for startup diagnostics and unhandled bot exceptions.
logger = logging.getLogger(__name__)


async def _scan_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Periodic job-queue callback that runs a single price-scan cycle against SQLite rules."""
    # Retrieve the shared AlertDatabase instance attached to bot_data during startup.
    db: AlertDatabase = context.bot_data["db"]
    await run_price_scan(context=context, db=db)


async def _error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Log uncaught handler/job exceptions and notify the user in chat when possible."""
    logger.exception("Unhandled error in Telegram bot", exc_info=context.error)
    if isinstance(update, Update) and update.effective_message:
        await update.effective_message.reply_text("An error occurred while processing your request.")


def main() -> None:
    """Initialize storage, handlers, Telegram Application, recurring scan job, and polling."""
    # Ensure the SQLite database file and schema are ready before wiring handlers or jobs.
    db = AlertDatabase(settings.db_path)
    handlers = make_handlers(db)

    # Configure HTTPX timeouts, connection pool size, and optional proxy for Telegram API calls.
    request = HTTPXRequest(
        connection_pool_size=8,
        connect_timeout=settings.request_timeout_seconds,
        read_timeout=settings.request_timeout_seconds,
        write_timeout=settings.request_timeout_seconds,
        proxy=settings.telegram_proxy_url,
    )

    # Build the Telegram Application instance with the custom HTTPX request transport.
    app = (
        ApplicationBuilder()
        .token(settings.telegram_bot_token)
        .request(request)
        .build()
    )
    # Share the database instance across command handlers and job callbacks via bot_data.
    app.bot_data["db"] = db

    # Register bot commands and the fallback error handler.
    app.add_handler(CommandHandler("start", handlers["start"]))
    app.add_handler(CommandHandler("add", handlers["add"]))
    app.add_handler(CommandHandler("list", handlers["list"]))
    app.add_handler(CommandHandler("del", handlers["del"]))
    app.add_handler(CommandHandler("price", handlers["price"]))
    app.add_error_handler(_error_handler)

    # Fail fast with a clear install hint if optional [job-queue] dependencies are missing.
    if app.job_queue is None:
        raise RuntimeError(
            "JobQueue is unavailable. Install with: pip install 'python-telegram-bot[job-queue]'"
        )

    # Schedule recurring background scans (first run after 5s, then every poll_interval_seconds).
    app.job_queue.run_repeating(
        callback=_scan_job,
        interval=settings.poll_interval_seconds,
        first=5.0,
        name="price_scanner",
    )

    logger.info(
        "Starting price alert bot (interval=%ss, timeout=%ss, db=%s)",
        settings.poll_interval_seconds,
        settings.request_timeout_seconds,
        settings.db_path,
    )
    # Start long polling and block until interrupted (e.g., Ctrl+C).
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    # Guard ensures main() runs only when executing main.py directly, not when importing it.
    main()