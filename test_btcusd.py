#
import asyncio
import os

from dotenv import load_dotenv
from telegram import Bot
from telegram.request import HTTPXRequest
import yfinance as yf


def to_yf_crypto_or_fx(symbol: str) -> str:
    cleaned = symbol.strip().upper()
    if cleaned in ("BTCUSD", "BTC/USD", "BTC-USD"):
        return "BTC-USD"
    if "/" in cleaned or "-" in cleaned:
        parts = [p.strip() for p in cleaned.replace("-", "/").split("/") if p.strip()]
        if len(parts) == 2 and parts[1] == "USD" and parts[0] in ("BTC", "ETH", "SOL"):
            return f"{parts[0]}-USD"
        if len(parts) == 2:
            return f"{parts[0]}{parts[1]}=X"
    return cleaned


def fetch_btcusd_price() -> tuple[str, float]:
    yf_symbol = to_yf_crypto_or_fx("BTCUSD")
    hist = yf.Ticker(yf_symbol).history(period="1d", interval="1m")
    if hist is None or hist.empty:
        hist = yf.Ticker(yf_symbol).history(period="5d", interval="15m")
    if hist is None or hist.empty or "Close" not in hist:
        raise RuntimeError(f"No price data returned for {yf_symbol}.")
    price = float(hist["Close"].dropna().iloc[-1])
    return yf_symbol, price


async def main() -> None:
    load_dotenv()

    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    raw_chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    timeout_sec = float(os.getenv("REQUEST_TIMEOUT_SECONDS", "20"))
    proxy_url = (os.getenv("TELEGRAM_PROXY_URL", "") or "").strip() or None

    if not token or not raw_chat_id:
        raise ValueError("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID must be set in .env.")

    chat_id: int | str = int(raw_chat_id) if raw_chat_id.lstrip("-").isdigit() else raw_chat_id

    yf_symbol, price = await asyncio.to_thread(fetch_btcusd_price)
    print(f"[INFO] {yf_symbol} latest price: {price:,.2f}")

    request = HTTPXRequest(
        connection_pool_size=8,
        connect_timeout=timeout_sec,
        read_timeout=timeout_sec,
        write_timeout=timeout_sec,
        proxy=proxy_url,
    )

    bot = Bot(token=token, request=request)
    async with bot:
        msg = await bot.send_message(
            chat_id=chat_id,
            text=f"Price Check: BTCUSD ({yf_symbol}) = ${price:,.2f}",
        )
        print(f"[OK] Sent BTCUSD price to chat_id={chat_id} (message_id={msg.message_id})")


if __name__ == "__main__":
    asyncio.run(main())