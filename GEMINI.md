# Project Context: TelegramAlert (Forex & Commodities Market Analysis Bot)

## Overview
`TelegramAlert` is an automated Python market analysis and Telegram reporting system covering forex pairs and commodities (`AUDUSD`, `EURUSD`, `GBPUSD`, `GOLD`, `SILVER`) across higher and intraday timeframes (`Weekly` / `1w`, `Daily` / `1d`, `4Hour` / `4h`).

## Core Engineering & Data Rules
1. **Strict Closed-Bar Enforcement (Zero Look-Ahead Bias):**
   - Only process candles whose timestamps are strictly before `now_utc` and have `is_closed == True`.
   - Never evaluate swing confirmations, breakouts, role flips, rejections, or alerts on forming/unclosed candles.
2. **4H Candle Resampling:**
   - When resampling `1h` data into `4h` candles, anchor buckets at `00:00`, `04:00`, `08:00`, `12:00`, `16:00`, and `20:00` UTC.
   - Only emit a `4h` bar when all 4 constituent `1h` bars are closed and the 4-hour window has completed (`end_ts <= now_utc`).
3. **Timezones & Types:**
   - Normalize all timestamps to timezone-aware UTC (`datetime` with `timezone.utc`).
   - Keep numeric OHLC and price values explicitly cast to `float`.
4. **Headless Charting & Telegram Delivery:**
   - Always set `matplotlib.use("Agg")` before importing `matplotlib.pyplot` or `matplotlib.dates`.
   - Support `--dry-run` (local debug output and PNG saving without sending Telegram messages) in test scripts.
   - Escape dynamic values with `html.escape` when formatting HTML Telegram captions.

## Key Modules & Conventions
- `market/client.py`: Async snapshot retrieval (`fetch_snapshot_async`), symbol normalization (`normalize_symbol`), and `MarketDataError`.
- `market/key_level.py`: Key level detection, wick-pierce rejection logic, role-flip tracking, and shared candle/UTC helpers (`_as_utc`, `_extract_ohlc_parts`).
- `market/structure.py`: Market structure analysis (`analyze_market_structure`) using `smartmoneyconcepts` (`smc.swing_highs_lows`, `smc.bos_choch`) on closed candles with `close_break=True`.
- `structure_test.py`: Multi-timeframe test runner that prints closed candles, renders structure charts, and dispatches summaries/charts to Telegram.
- `telegram_mgt/formatters.py`: Price formatting helpers (`fmt_price`).

## Working Style Preferences
- Keep changes modular, typed (`from __future__ import annotations`, type hints), and well-documented with clear docstrings.
- Prefer small, targeted edits that preserve existing interfaces unless a refactor is explicitly requested.
- Before modifying structure or key-level logic, check for look-ahead bias, unclosed bar leakage, and `4h` UTC boundary alignment.
