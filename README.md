# ForexAlert

# Price Alert Telegram Bot

An asynchronous Python bot that monitors forex and stock price levels via `yfinance`, persists alert rules in SQLite, and dispatches notifications to Telegram while allowing you to manage rules directly from chat.

---

## Features

- **Chat-Driven Rule Management:** Add, inspect, and delete alert rules directly from Telegram (`/add`, `/list`, `/del`).
- **Threshold & Prior-Side Filtering:** Trigger alerts when price moves `above` or `below` a target, with optional `prior=above|below` crossover validation.
- **Spam Protection:** Supports per-rule `cooldown=<minutes>` windows and `once` (one-shot) rules that automatically disable after firing.
- **Persistent State:** Stores rules, last-seen prices, and trigger timestamps in SQLite so state survives restarts.
- **Deduplicated Background Scanning:** Groups active rules by symbol so each ticker is fetched once per scan interval.

---

## Project Structure

```text
price_alert_bot/
├── .env
├── README.md
├── requirements.txt
├── config.py             # Typed environment configuration & validation
├── main.py               # Telegram Application & JobQueue entry point
├── storage/
│   ├── __init__.py
│   └── db.py             # SQLite schema & CRUD for rules and price state
├── market/
│   ├── __init__.py
│   ├── client.py         # yfinance symbol normalization & async price fetcher
│   └── evaluator.py      # Pure price threshold, prior-side & cooldown logic
├── telegram_ui/
│   ├── __init__.py
│   └── handlers.py       # /start, /add, /list, and /del command handlers
└── jobs/
    ├── __init__.py
    └── scanner.py        # Periodic background scanner & Telegram notifier