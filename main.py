#main

import logging
from wsgiref import handlers

from telegram import Update
from telegram.ext import ApplicationBuilder, CommandHandler, ContextTypes
from telegram.request import HTTPXRequest

from config import settings
from jobs.scanner import run_price_scan
from storage.db import AlertDatabase
from telegram_mgt.handlers import make_handlers

logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    level=logging.INFO,
)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("yfinance").setLevel(logging.WARNING)

logger = logging.getLogger(__name__)


async def _scan_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    db: AlertDatabase = context.bot_data["db"]
    await run_price_scan(context=context, db=db)


async def _error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.exception("Unhandled error in Telegram bot", exc_info=context.error)
    if isinstance(update, Update) and update.effective_message:
        await update.effective_message.reply_text("An error occurred while processing your request.")


def main() -> None:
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

    app.add_handler(CommandHandler("start", handlers["start"]))
    app.add_handler(CommandHandler("add", handlers["add"]))
    app.add_handler(CommandHandler("list", handlers["list"]))
    app.add_handler(CommandHandler("del", handlers["del"]))
    app.add_handler(CommandHandler("price", handlers["price"]))
    app.add_error_handler(_error_handler)

    if app.job_queue is None:
        raise RuntimeError(
            "JobQueue is unavailable. Install with: pip install 'python-telegram-bot[job-queue]'"
        )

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
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()