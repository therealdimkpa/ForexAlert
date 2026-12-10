"""Pure rule-evaluation logic for determining whether a price alert should trigger."""

# Standard library imports for immutable rule/result records and UTC timestamp handling.
from dataclasses import dataclass
from datetime import datetime, timezone


def _as_utc(dt: datetime) -> datetime:
    """Normalize naive or aware datetimes to timezone-aware UTC."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


@dataclass(frozen=True)
class PriceRule:
    """Configuration for a single price-level alert rule."""

    rule_id: int
    symbol: str
    direction: str          # "above" or "below" target_price
    target_price: float
    require_prior_side: str | None = None  # Optional prior price side ("below" or "above") to detect crossings
    cooldown_minutes: int = 60
    one_shot: bool = False
    enabled: bool = True
    timeframe: str | None = None           # e.g., "15m", "1h", "4h", "1d" (None = live/latest)
    close_only: bool = False               # True = evaluate only completed candle close prices


@dataclass(frozen=True)
class PriceEvalResult:
    """Outcome of evaluating a PriceRule against a market price or closed candle."""

    should_alert: bool
    reason: str
    price: float
    evaluated_bar_at: datetime | None = None


def evaluate_price_rule(
    rule: PriceRule,
    price: float,
    last_price: float | None,
    last_alert_at: datetime | None,
    now_utc: datetime | None = None,
    *,
    candle_close_utc: datetime | None = None,
    last_closed_bar_at: datetime | None = None,
) -> PriceEvalResult:
    """Evaluate whether a rule should fire given current price/candle, prior state, and timestamps."""
    now = _as_utc(now_utc) if now_utc is not None else datetime.now(timezone.utc)

    # Disabled/paused rules never trigger alerts.
    if not rule.enabled:
        return PriceEvalResult(False, "rule disabled", price)

    # Validate rule direction before checking price levels or bar states.
    direction = rule.direction.strip().lower()
    if direction not in ("above", "below"):
        raise ValueError(f"Unsupported direction: {rule.direction!r}")

    # Candle-close mode: evaluate only a completed candle close, once per closed bar.
    bar_ts: datetime | None = None
    if rule.close_only:
        if candle_close_utc is None:
            return PriceEvalResult(False, "no completed candle available", price)

        bar_ts = _as_utc(candle_close_utc)
        if last_closed_bar_at is not None and _as_utc(last_closed_bar_at) >= bar_ts:
            return PriceEvalResult(
                False,
                f"candle at {bar_ts.isoformat()} already checked",
                price,
                evaluated_bar_at=bar_ts,
            )

    # Check repeat/one-shot constraints whenever the rule has previously alerted.
    if last_alert_at is not None:
        alert_ts = _as_utc(last_alert_at)
        if rule.one_shot:
            return PriceEvalResult(False, "one-shot already fired", price, evaluated_bar_at=bar_ts)

        # Suppress repeat alerts until cooldown_minutes have elapsed since last_alert_at.
        elapsed = (now - alert_ts).total_seconds()
        if elapsed < rule.cooldown_minutes * 60:
            rem = int(rule.cooldown_minutes * 60 - elapsed)
            return PriceEvalResult(
                False,
                f"cooldown ({rem}s left)",
                price,
                evaluated_bar_at=bar_ts,
            )

    # Optional crossover filter: require the previous observed price to start on the opposite side
    # of target_price so the alert fires on a fresh cross rather than while already past the level.
    if rule.require_prior_side == "below":
        if last_price is None or last_price >= rule.target_price:
            return PriceEvalResult(
                False,
                f"prior price ({last_price}) not below {rule.target_price}",
                price,
                evaluated_bar_at=bar_ts,
            )
    elif rule.require_prior_side == "above":
        if last_price is None or last_price <= rule.target_price:
            return PriceEvalResult(
                False,
                f"prior price ({last_price}) not above {rule.target_price}",
                price,
                evaluated_bar_at=bar_ts,
            )

    # Check whether the evaluated price meets or passes the target in the configured direction.
    hit = (price >= rule.target_price) if direction == "above" else (price <= rule.target_price)
    if not hit:
        return PriceEvalResult(
            False,
            f"{price} not {direction} {rule.target_price}",
            price,
            evaluated_bar_at=bar_ts,
        )

    return PriceEvalResult(
        True,
        f"{price} reached {direction} {rule.target_price}",
        price,
        evaluated_bar_at=bar_ts,
    )