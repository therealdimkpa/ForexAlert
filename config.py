"""Environment configuration loader and validated settings container for the bot."""

# Standard library and third-party imports for reading environment variables and .env files.
import os
from dataclasses import dataclass

from dotenv import load_dotenv

# Populate os.environ from a .env file in the working directory/project if present.
load_dotenv()


@dataclass(frozen=True)
class Settings:
    """Immutable runtime configuration parsed from environment variables."""

    telegram_bot_token: str
    telegram_chat_id: int | str
    allowed_user_id: int | None
    db_path: str
    poll_interval_seconds: float
    request_timeout_seconds: float
    telegram_proxy_url: str | None


def _parse_chat_id(raw: str) -> int | str:
    """Parse a required Telegram chat ID as an integer (including negative group IDs) or channel handle."""
    cleaned = raw.strip()
    if not cleaned:
        raise ValueError("TELEGRAM_CHAT_ID is required in .env.")
    # Strip a leading '-' so negative group/supergroup IDs (e.g., -1001234567890) parse as int.
    return int(cleaned) if cleaned.lstrip("-").isdigit() else cleaned


def _parse_optional_int(raw: str | None) -> int | None:
    """Parse an optional environment integer, returning None when blank or unset."""
    if raw is None or not raw.strip():
        return None
    return int(raw.strip())


def load_settings() -> Settings:
    """Read, validate, and normalize environment variables into a Settings object."""
    # Bot token is mandatory so python-telegram-bot can authenticate with the Telegram Bot API.
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        raise ValueError("TELEGRAM_BOT_TOKEN is required in .env.")

    chat_id = _parse_chat_id(os.getenv("TELEGRAM_CHAT_ID", ""))
    # None leaves command handlers open to any Telegram sender; an integer restricts access to one user.
    allowed_user_id = _parse_optional_int(os.getenv("ALLOWED_USER_ID"))
    db_path = os.getenv("DB_PATH", "data/alerts.db").strip() or "data/alerts.db"
    poll_interval = float(os.getenv("POLL_INTERVAL_SECONDS", "30"))
    request_timeout = float(os.getenv("REQUEST_TIMEOUT_SECONDS", "20"))
    # Normalize empty/whitespace-only proxy strings to None so HTTPXRequest skips proxy setup.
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


# Instantiate once at import time so other modules can import `settings` directly.
settings = load_settings()