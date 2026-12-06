# This initialises the environment variables, and ensures everything is in order

from dataclasses import dataclass
import os

from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Settings:
    telegram_bot_token: str
    telegram_chat_id: int | str
    allowed_user_id: int | None
    db_path: str
    poll_interval_seconds: float
    request_timeout_seconds: float
    telegram_proxy_url: str | None


def _parse_chat_id(raw: str) -> int | str:
    cleaned = raw.strip()
    if not cleaned:
        raise ValueError("TELEGRAM_CHAT_ID is required in .env.")
    return int(cleaned) if cleaned.lstrip("-").isdigit() else cleaned


def _parse_optional_int(raw: str | None) -> int | None:
    if raw is None or not raw.strip():
        return None
    return int(raw.strip())


def load_settings() -> Settings:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        raise ValueError("TELEGRAM_BOT_TOKEN is required in .env.")

    chat_id = _parse_chat_id(os.getenv("TELEGRAM_CHAT_ID", ""))
    allowed_user_id = _parse_optional_int(os.getenv("ALLOWED_USER_ID"))
    db_path = os.getenv("DB_PATH", "data/alerts.db").strip() or "data/alerts.db"
    poll_interval = float(os.getenv("POLL_INTERVAL_SECONDS", "30"))
    request_timeout = float(os.getenv("REQUEST_TIMEOUT_SECONDS", "20"))
    proxy_url = (os.getenv("TELEGRAM_PROXY_URL", "") or "").strip() or None

    return Settings(
        telegram_bot_token=token,
        telegram_chat_id=chat_id,
        allowed_user_id=allowed_user_id,
        db_path=db_path,
        poll_interval_seconds=poll_interval,
        request_timeout_seconds=request_timeout,
        telegram_proxy_url=proxy_url,
    )


settings = load_settings()