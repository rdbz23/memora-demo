"""Production SM-2 spaced repetition engine with Leech detection."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from shared.config import DEFAULT_EASE_FACTOR, LEECH_FAIL_THRESHOLD, MIN_EASE_FACTOR


@dataclass(frozen=True)
class Sm2Result:
    repetitions: int
    ease_factor: float
    interval: int
    fail_count: int
    is_leech: bool
    next_review_date: str
    last_reviewed_at: str
    total_reviews: int
    success_count: int


def utc_today() -> date:
    """Return today's date in UTC for strict ISO-8601 consistency."""
    return datetime.now(timezone.utc).date()


def utc_now_iso() -> str:
    """Return the current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def compute_sm2(
    *,
    grade: int,
    repetitions: int = 0,
    ease_factor: float = DEFAULT_EASE_FACTOR,
    interval: int = 0,
    fail_count: int = 0,
    total_reviews: int = 0,
    success_count: int = 0,
    today: date | None = None,
    leech_threshold: int = LEECH_FAIL_THRESHOLD,
) -> Sm2Result:
    """Compute the next SM-2 scheduling state for a 4-grade review.

    Grades:
        0 = Again (lapse: resets repetitions, increments fail_count, stays short-term)
        1 = Hard  (passes with tighter growth and slight ease penalty)
        2 = Good  (standard SM-2 progression: 1d -> 6d -> interval * EF)
        3 = Easy  (accelerated progression + ease bonus)
    """
    if grade not in (0, 1, 2, 3):
        raise ValueError("grade must be in {0, 1, 2, 3}")

    ref_date = today or utc_today()
    ef = max(MIN_EASE_FACTOR, float(ease_factor))
    reps = max(0, int(repetitions))
    prev_interval = max(0, int(interval))
    fails = max(0, int(fail_count))
    reviews = max(0, int(total_reviews)) + 1
    successes = max(0, int(success_count))

    if grade == 0:
        reps = 0
        new_interval = 1
        fails += 1
        ef = max(MIN_EASE_FACTOR, round(ef - 0.20, 2))
    elif grade == 1:
        if reps == 0:
            new_interval = 1
        elif reps == 1:
            new_interval = 3
        else:
            new_interval = max(prev_interval + 1, round(prev_interval * 1.2))
        reps += 1
        successes += 1
        ef = max(MIN_EASE_FACTOR, round(ef - 0.15, 2))
    elif grade == 2:
        if reps == 0:
            new_interval = 1
        elif reps == 1:
            new_interval = 6
        else:
            new_interval = max(prev_interval + 1, round(prev_interval * ef))
        reps += 1
        successes += 1
        ef = max(MIN_EASE_FACTOR, round(ef, 2))
    else:  # grade == 3 (Easy)
        if reps == 0:
            new_interval = 4
        elif reps == 1:
            new_interval = 10
        else:
            new_interval = max(prev_interval + 2, round(prev_interval * ef * 1.3))
        reps += 1
        successes += 1
        ef = max(MIN_EASE_FACTOR, round(ef + 0.15, 2))

    is_leech = fails >= leech_threshold
    if is_leech:
        next_date_str = "9999-12-31"
    else:
        next_date_str = (ref_date + timedelta(days=new_interval)).isoformat()

    return Sm2Result(
        repetitions=reps,
        ease_factor=ef,
        interval=new_interval,
        fail_count=fails,
        is_leech=is_leech,
        next_review_date=next_date_str,
        last_reviewed_at=utc_now_iso(),
        total_reviews=reviews,
        success_count=successes,
    )


def preview_intervals(
    *,
    repetitions: int = 0,
    ease_factor: float = DEFAULT_EASE_FACTOR,
    interval: int = 0,
    fail_count: int = 0,
    today: date | None = None,
) -> dict:
    """Return human-readable interval previews for all 4 SM-2 grades."""
    previews = {}
    for grade in (0, 1, 2, 3):
        if grade == 0:
            previews["0"] = "< 10 min"
        else:
            res = compute_sm2(
                grade=grade,
                repetitions=repetitions,
                ease_factor=ease_factor,
                interval=interval,
                fail_count=fail_count,
                today=today,
            )
            previews[str(grade)] = f"{res.interval} j"
    return previews


def to_decimal_ef(ease_factor: float) -> Decimal:
    """Convert ease factor safely to DynamoDB Decimal."""
    return Decimal(str(round(max(MIN_EASE_FACTOR, float(ease_factor)), 2)))
