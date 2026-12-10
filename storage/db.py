"""SQLite storage layer for persisting price alert rules and runtime evaluation state."""

# Standard library imports for SQLite access, UTC timestamps, filesystem paths, and domain rule model.
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from market.evaluator import PriceRule


def _utc_now_iso() -> str:
    """Return the current UTC time formatted as an ISO-8601 string."""
    return datetime.now(timezone.utc).isoformat()


def _to_utc_iso(dt: datetime | None) -> str | None:
    """Serialize a datetime to timezone-aware UTC ISO-8601 string."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.isoformat()


def _parse_iso_dt(value: str | None) -> datetime | None:
    """Parse an ISO-8601 timestamp string into a timezone-aware UTC datetime."""
    if not value:
        return None
    dt = datetime.fromisoformat(value)
    # Attach UTC if a legacy or naive timestamp lacks offset info.
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class AlertDatabase:
    """SQLite persistence for price alert rules and runtime alert state."""

    def __init__(self, db_path: str) -> None:
        """Initialize the database file directory and ensure required tables exist."""
        self.db_path = db_path
        # Create parent directories (e.g., data/) automatically if they do not exist yet.
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        """Open a SQLite connection configured to return dictionary-like Row objects."""
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _ensure_columns(self, conn: sqlite3.Connection) -> None:
        """Add candle-close columns to existing SQLite databases without losing data."""
        existing_cols = {
            str(row["name"])
            for row in conn.execute("PRAGMA table_info(price_rules)").fetchall()
        }
        migrations: dict[str, str] = {
            "timeframe": "TEXT",
            "close_only": "INTEGER NOT NULL DEFAULT 0",
            "last_closed_bar_at": "TEXT",
        }
        for col_name, col_def in migrations.items():
            if col_name not in existing_cols:
                conn.execute(f"ALTER TABLE price_rules ADD COLUMN {col_name} {col_def}")

    def _init_schema(self) -> None:
        """Create the price_rules table and enforce column constraints if absent."""
        # Using `with conn:` commits transactions automatically on normal exit and rolls back on error.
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
                    timeframe TEXT,
                    close_only INTEGER NOT NULL DEFAULT 0,
                    last_closed_bar_at TEXT,
                    last_price REAL,
                    last_alert_at TEXT,
                    created_at TEXT NOT NULL
                )
                """
            )
            self._ensure_columns(conn)

    def add_rule(
        self,
        symbol: str,
        direction: str,
        target_price: float,
        require_prior_side: str | None = None,
        cooldown_minutes: int = 60,
        one_shot: bool = False,
        timeframe: str | None = None,
        close_only: bool = False,
    ) -> PriceRule:
        """Insert a new enabled price rule into SQLite and return it as a PriceRule."""
        # Normalize strings so stored values match evaluator expectations consistently.
        normalized_symbol = symbol.strip().upper()
        normalized_dir = direction.strip().lower()
        normalized_prior = require_prior_side.strip().lower() if require_prior_side else None
        normalized_tf = timeframe.strip().lower() if timeframe else None
        effective_close_only = bool(close_only or (normalized_tf is not None and close_only))
        created_at = _utc_now_iso()

        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO price_rules (
                    symbol, direction, target_price, require_prior_side,
                    cooldown_minutes, one_shot, enabled,
                    timeframe, close_only, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, ?)
                """,
                (
                    normalized_symbol,
                    normalized_dir,
                    float(target_price),
                    normalized_prior,
                    int(cooldown_minutes),
                    1 if one_shot else 0,
                    normalized_tf,
                    1 if effective_close_only else 0,
                    created_at,
                ),
            )
            # Retrieve the auto-generated primary key assigned to the new row.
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
            timeframe=normalized_tf,
            close_only=effective_close_only,
        )

    def list_rules(
        self, only_enabled: bool = False
    ) -> list[tuple[PriceRule, float | None, datetime | None, datetime | None]]:
        """Return rules ordered by ID with last price, last alert time, and last closed bar time."""
        query = "SELECT * FROM price_rules"
        params: tuple[object, ...] = ()
        if only_enabled:
            query += " WHERE enabled = 1"
        query += " ORDER BY id ASC"

        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()

        # Rehydrate each SQLite row into a PriceRule plus runtime state used by the scanner/evaluator.
        results: list[tuple[PriceRule, float | None, datetime | None, datetime | None]] = []
        for row in rows:
            keys = set(row.keys())
            rule = PriceRule(
                rule_id=int(row["id"]),
                symbol=str(row["symbol"]),
                direction=str(row["direction"]),
                target_price=float(row["target_price"]),
                require_prior_side=row["require_prior_side"],
                cooldown_minutes=int(row["cooldown_minutes"]),
                one_shot=bool(row["one_shot"]),
                enabled=bool(row["enabled"]),
                timeframe=row["timeframe"] if "timeframe" in keys else None,
                close_only=bool(row["close_only"]) if "close_only" in keys and row["close_only"] is not None else False,
            )
            last_price = float(row["last_price"]) if row["last_price"] is not None else None
            last_alert_at = _parse_iso_dt(row["last_alert_at"])
            last_closed_bar_at = _parse_iso_dt(row["last_closed_bar_at"]) if "last_closed_bar_at" in keys else None
            results.append((rule, last_price, last_alert_at, last_closed_bar_at))
        return results

    def delete_rule(self, rule_id: int) -> bool:
        """Delete a rule by ID; return True if a row was removed, False if not found."""
        with self._connect() as conn:
            cursor = conn.execute("DELETE FROM price_rules WHERE id = ?", (int(rule_id),))
            return cursor.rowcount > 0

    def update_last_price(self, rule_id: int, price: float) -> None:
        """Persist the latest scanned price for a rule without modifying its alert timestamp."""
        with self._connect() as conn:
            conn.execute(
                "UPDATE price_rules SET last_price = ? WHERE id = ?",
                (float(price), int(rule_id)),
            )

    def update_last_closed_bar(self, rule_id: int, closed_bar_at: datetime) -> None:
        """Persist the timestamp of the most recently evaluated completed candle."""
        ts = _to_utc_iso(closed_bar_at)
        with self._connect() as conn:
            conn.execute(
                "UPDATE price_rules SET last_closed_bar_at = ? WHERE id = ?",
                (ts, int(rule_id)),
            )

    def record_alert_triggered(
        self,
        rule_id: int,
        price: float,
        one_shot: bool,
                triggered_at: datetime | None = None,
                closed_bar_at: datetime | None = None,
            ) -> None:
                """Record when an alert fired, update last_price, and disable one-shot rules."""
                # Normalize to timezone-aware UTC before serializing to ISO format.
                dt = triggered_at or datetime.now(timezone.utc)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                ts = dt.isoformat()
                bar_ts = _to_utc_iso(closed_bar_at)

                with self._connect() as conn:
                    # One-shot rules automatically turn off (`enabled = 0`) after their first alert.
                    if one_shot:
                        conn.execute(
                            """
                            UPDATE price_rules
                            SET last_price = ?, last_alert_at = ?, enabled = 0,
                                last_closed_bar_at = COALESCE(?, last_closed_bar_at)
                            WHERE id = ?
                            """,
                            (float(price), ts, bar_ts, int(rule_id)),
                        )
                    else:
                        conn.execute(
                            """
                            UPDATE price_rules
                            SET last_price = ?, last_alert_at = ?,
                                last_closed_bar_at = COALESCE(?, last_closed_bar_at)
                            WHERE id = ?
                            """,
                            (float(price), ts, bar_ts, int(rule_id)),
                        )        
