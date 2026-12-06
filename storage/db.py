# Database of rules, and levels

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from market.evaluator import PriceRule


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_iso_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


class AlertDatabase:
    """SQLite persistence for price alert rules and runtime alert state."""

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS price_rules (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol TEXT NOT NULL,
                    direction TEXT NOT NULL CHECK (direction IN ('above', 'below')),
                    target_price REAL NOT NULL,
                    require_prior_side TEXT CHECK (require_prior_side IN ('above', 'below')),
                    cooldown_minutes INTEGER NOT NULL DEFAULT 60,
                    one_shot INTEGER NOT NULL DEFAULT 0,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    last_price REAL,
                    last_alert_at TEXT,
                    created_at TEXT NOT NULL
                )
                """
            )

    def add_rule(
        self,
        symbol: str,
        direction: str,
        target_price: float,
        require_prior_side: str | None = None,
        cooldown_minutes: int = 60,
        one_shot: bool = False,
    ) -> PriceRule:
        normalized_symbol = symbol.strip().upper()
        normalized_dir = direction.strip().lower()
        normalized_prior = require_prior_side.strip().lower() if require_prior_side else None
        created_at = _utc_now_iso()

        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO price_rules (
                    symbol, direction, target_price, require_prior_side,
                    cooldown_minutes, one_shot, enabled, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, 1, ?)
                """,
                (
                    normalized_symbol,
                    normalized_dir,
                    float(target_price),
                    normalized_prior,
                    int(cooldown_minutes),
                    1 if one_shot else 0,
                    created_at,
                ),
            )
            rule_id = int(cursor.lastrowid)

        return PriceRule(
            rule_id=rule_id,
            symbol=normalized_symbol,
            direction=normalized_dir,
            target_price=float(target_price),
            require_prior_side=normalized_prior,
            cooldown_minutes=int(cooldown_minutes),
            one_shot=one_shot,
            enabled=True,
        )

    def list_rules(self, only_enabled: bool = False) -> list[tuple[PriceRule, float | None, datetime | None]]:
        query = "SELECT * FROM price_rules"
        params: tuple[object, ...] = ()
        if only_enabled:
            query += " WHERE enabled = 1"
        query += " ORDER BY id ASC"

        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()

        results: list[tuple[PriceRule, float | None, datetime | None]] = []
        for row in rows:
            rule = PriceRule(
                rule_id=int(row["id"]),
                symbol=str(row["symbol"]),
                direction=str(row["direction"]),
                target_price=float(row["target_price"]),
                require_prior_side=row["require_prior_side"],
                cooldown_minutes=int(row["cooldown_minutes"]),
                one_shot=bool(row["one_shot"]),
                enabled=bool(row["enabled"]),
            )
            last_price = float(row["last_price"]) if row["last_price"] is not None else None
            last_alert_at = _parse_iso_dt(row["last_alert_at"])
            results.append((rule, last_price, last_alert_at))
        return results

    def delete_rule(self, rule_id: int) -> bool:
        with self._connect() as conn:
            cursor = conn.execute("DELETE FROM price_rules WHERE id = ?", (int(rule_id),))
            return cursor.rowcount > 0

    def update_last_price(self, rule_id: int, price: float) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE price_rules SET last_price = ? WHERE id = ?",
                (float(price), int(rule_id)),
            )

    def record_alert_triggered(self, rule_id: int, price: float, one_shot: bool, triggered_at: datetime | None = None) -> None:
        ts = (triggered_at or datetime.now(timezone.utc)).isoformat()
        with self._connect() as conn:
            if one_shot:
                conn.execute(
                    """
                    UPDATE price_rules
                    SET last_price = ?, last_alert_at = ?, enabled = 0
                    WHERE id = ?
                    """,
                    (float(price), ts, int(rule_id)),
                )
            else:
                conn.execute(
                    """
                    UPDATE price_rules
                    SET last_price = ?, last_alert_at = ?
                    WHERE id = ?
                    """,
                    (float(price), ts, int(rule_id)),
                )