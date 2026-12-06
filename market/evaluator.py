from dataclasses import dataclass
from datetime import datetime, timezone


@dataclass(frozen=True)
class PriceRule:
    rule_id: int
    symbol: str
    direction: str          # "above" or "below"
    target_price: float
    require_prior_side: str | None = None  # "below" or "above"
    cooldown_minutes: int = 60
    one_shot: bool = False
    enabled: bool = True


@dataclass(frozen=True)
class PriceEvalResult:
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
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    if not rule.enabled:
        return PriceEvalResult(False, "rule disabled", price)

    if last_alert_at is not None:
        if rule.one_shot:
            return PriceEvalResult(False, "one-shot already fired", price)
        elapsed = (now - last_alert_at).total_seconds()
        if elapsed < rule.cooldown_minutes * 60:
            rem = int(rule.cooldown_minutes * 60 - elapsed)
            return PriceEvalResult(False, f"cooldown ({rem}s left)", price)

    direction = rule.direction.strip().lower()
    if direction not in ("above", "below"):
        raise ValueError(f"Unsupported direction: {rule.direction!r}")

    if rule.require_prior_side == "below":
        if last_price is None or last_price >= rule.target_price:
            return PriceEvalResult(False, f"prior price ({last_price}) not below {rule.target_price}", price)
    elif rule.require_prior_side == "above":
        if last_price is None or last_price <= rule.target_price:
            return PriceEvalResult(False, f"prior price ({last_price}) not above {rule.target_price}", price)

    hit = (price >= rule.target_price) if direction == "above" else (price <= rule.target_price)
    if not hit:
        return PriceEvalResult(False, f"{price} not {direction} {rule.target_price}", price)

    return PriceEvalResult(True, f"{price} reached {direction} {rule.target_price}", price)