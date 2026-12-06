"""Pure rule-evaluation logic for determining whether a price alert should trigger."""

# Standard library imports for immutable rule/result records and UTC timestamp handling.
from dataclasses import dataclass
from datetime import datetime, timezone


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


@dataclass(frozen=True)
class PriceEvalResult:
    """Outcome of evaluating a PriceRule against a current market price."""

    should_alert: bool
    reason: str
    price: float


def evaluate_price_rule(
    rule: PriceRule,
    price: float,
    last_price: float | None,
    last_alert_at: datetime | None,
    now_utc: datetime | None = None,
) -> PriceEvalResult:
    """Evaluate whether a rule should fire given current price, prior state, and timestamps."""
    # Default to current UTC time and ensure timezone-aware UTC arithmetic when now_utc is naive.
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    # Disabled/paused rules never trigger alerts.
    if not rule.enabled:
        return PriceEvalResult(False, "rule disabled", price)

    # Check repeat/one-shot constraints whenever the rule has previously alerted.
    if last_alert_at is not None:
        # Ensure stored timestamps are timezone-aware UTC before computing elapsed time.
        alert_ts = (
            last_alert_at.replace(tzinfo=timezone.utc)
            if last_alert_at.tzinfo is None
            else last_alert_at
        )
        if rule.one_shot:
            return PriceEvalResult(False, "one-shot already fired", price)

        # Suppress repeat alerts until cooldown_minutes have elapsed since last_alert_at.
        elapsed = (now - alert_ts).total_seconds()
        if elapsed < rule.cooldown_minutes * 60:
            rem = int(rule.cooldown_minutes * 60 - elapsed)
            return PriceEvalResult(False, f"cooldown ({rem}s left)", price)

    # Validate rule direction before checking price levels.
    direction = rule.direction.strip().lower()
    if direction not in ("above", "below"):
        raise ValueError(f"Unsupported direction: {rule.direction!r}")

    # Optional crossover filter: require the previous observed price to start on the opposite side
    # of target_price so the alert fires on a fresh cross rather than while already past the level.
    if rule.require_prior_side == "below":
        if last_price is None or last_price >= rule.target_price:
            return PriceEvalResult(False, f"prior price ({last_price}) not below {rule.target_price}", price)
    elif rule.require_prior_side == "above":
        if last_price is None or last_price <= rule.target_price:
            return PriceEvalResult(False, f"prior price ({last_price}) not above {rule.target_price}", price)

    # Check whether the current price meets or passes the target in the configured direction.
    hit = (price >= rule.target_price) if direction == "above" else (price <= rule.target_price)
    if not hit:
        return PriceEvalResult(False, f"{price} not {direction} {rule.target_price}", price)

    return PriceEvalResult(True, f"{price} reached {direction} {rule.target_price}", price)