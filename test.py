import asyncio
import os

from dotenv import load_dotenv
from telegram import Bot
from telegram.error import TelegramError
from telegram.request import HTTPXRequest


async def verify_telegram_bot() -> None:
    load_dotenv()

    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    raw_chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    proxy_url = os.getenv("TELEGRAM_PROXY_URL", "").strip() or None

    if not token:
        raise ValueError("TELEGRAM_BOT_TOKEN is missing from .env or environment.")
    if not raw_chat_id:
        raise ValueError("TELEGRAM_CHAT_ID is missing from .env or environment.")

    chat_id: int | str = int(raw_chat_id) if raw_chat_id.lstrip("-").isdigit() else raw_chat_id

    request = HTTPXRequest(
        connection_pool_size=8,
        connect_timeout=20.0,
        read_timeout=20.0,
        write_timeout=20.0,
        proxy=proxy_url,
    )

    bot = Bot(token=token, request=request)
    async with bot:
        me = await bot.get_me()
        print(f"[OK] Connected to bot @{me.username} (id={me.id})")

        updates = await bot.get_updates(limit=5, timeout=5)
        print(f"[INFO] Found {len(updates)} recent update(s).")
        for upd in updates:
            if upd.message and upd.message.text:
                sender = upd.message.from_user.username if upd.message.from_user else "unknown"
                print(
                    f"       - Message from @{sender} (chat_id={upd.message.chat_id}): {upd.message.text!r}"
                )

        sent = await bot.send_message(
            chat_id=chat_id,
            text="Test alert: Telegram bot connection is working.",
        )
        print(f"[OK] Sent test message (message_id={sent.message_id}) to chat_id={chat_id}")


if __name__ == "__main__":
    try:
        asyncio.run(verify_telegram_bot())
    except TelegramError as exc:
        print(f"[ERROR] Telegram API error: {exc}")
        raise SystemExit(1)
    except Exception as exc:
        print(f"[ERROR] Setup check failed: {exc}")
        raise SystemExit(1)