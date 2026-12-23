"""Pure deadline calculations for the synthetic discharge follow-up demo.

The day counts, time zone and holidays are local, configurable demonstration
assumptions. The source URL is stored for reference only; nothing here claims
compliance with it. This module never reads the system clock or the network.
"""

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

__all__ = ["Deadlines", "Policy", "calculate"]

_ONE_DAY = timedelta(days=1)
_MIN_DAYS = 1
_MAX_DAYS = 365


def _is_plain_date(value: object) -> bool:
    # datetime is a subclass of date, so it has to be excluded explicitly.
    return isinstance(value, date) and not isinstance(value, datetime)


def _check_days(name: str, value: object) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer")
    if not _MIN_DAYS <= value <= _MAX_DAYS:
        raise ValueError(f"{name} must be between {_MIN_DAYS} and {_MAX_DAYS}")


def _load_zone(name: object) -> ZoneInfo:
    if not isinstance(name, str) or not name:
        raise ValueError("zone must be a non-empty IANA time zone name")
    try:
        return ZoneInfo(name)
    except (KeyError, ValueError, OSError) as exc:
        # ZoneInfoNotFoundError is a KeyError; directory names raise OSError.
        raise ValueError(f"unknown or unavailable time zone: {name!r}") from exc


@dataclass(frozen=True)
class Policy:
    """Local demo settings, validated on construction.

    The reference fields are fixed and are not constructor arguments.
    """

    zone: str = "America/Chicago"
    holidays: frozenset[date] = frozenset()
    due_days: int = 7
    target_days: int = 2
    source_url: str = field(
        init=False,
        default=(
            "https://www.cms.gov/medicare/payment/fee-schedules/"
            "physician-fee-schedule/advanced-primary-care-management-services"
        ),
    )
    source_checked: date = field(init=False, default=date(2026, 12, 23))
    assumptions: str = field(
        init=False,
        default=(
            "Local configurable demo assumptions: time zone, holidays, due_days "
            "and target_days. The source is a reference only, not a statement "
            "of compliance."
        ),
    )

    def __post_init__(self) -> None:
        _load_zone(self.zone)
        if not isinstance(self.holidays, frozenset):
            raise ValueError("holidays must be a frozenset of dates")
        if not all(_is_plain_date(day) for day in self.holidays):
            raise ValueError("holidays must contain only plain dates")
        _check_days("due_days", self.due_days)
        _check_days("target_days", self.target_days)


@dataclass(frozen=True)
class Deadlines:
    """Practice-local dates and date-only flags; no completion state."""

    discharged: date
    due: date
    target: date
    last_working_day: date
    overdue: bool
    notice_late: bool
    target_missed: bool


def _local_date(name: str, value: object, zone: ZoneInfo) -> date:
    if not isinstance(value, datetime):
        raise ValueError(f"{name} must be a timezone-aware datetime")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must include a time zone")
    try:
        return value.astimezone(zone).date()
    except OverflowError as exc:
        raise ValueError(f"{name} is outside the supported date range") from exc


def _is_working_day(day: date, holidays: frozenset[date]) -> bool:
    return day.weekday() < 5 and day not in holidays


def _add_working_days(start: date, count: int, holidays: frozenset[date]) -> date:
    day = start
    while count:
        day += _ONE_DAY
        if _is_working_day(day, holidays):
            count -= 1
    return day


def _working_day_on_or_before(day: date, holidays: frozenset[date]) -> date:
    while not _is_working_day(day, holidays):
        day -= _ONE_DAY
    return day


def calculate(
    discharge: date | datetime,
    received: datetime,
    today: date,
    policy: Policy,
) -> Deadlines:
    """Calculate follow-up dates and flags for one discharge.

    Aware datetimes are converted to the practice zone before their date is
    taken; a plain discharge date is already practice-local and is unchanged.
    ``today`` is a plain practice-local date supplied by the caller.

    The due date counts calendar days and is never moved. The target counts
    working days strictly after discharge. ``last_working_day`` is the latest
    working day on or before due; with a short due period or many holidays it
    can precede the discharge date.

    Raises ValueError for missing, malformed, naive or out-of-range input.
    """
    if not isinstance(policy, Policy):
        raise ValueError("policy must be a Policy")
    if not _is_plain_date(today):
        raise ValueError("today must be a plain practice-local date")

    zone = _load_zone(policy.zone)
    if _is_plain_date(discharge):
        discharged = discharge
    else:
        discharged = _local_date("discharge", discharge, zone)
    received_on = _local_date("received", received, zone)

    try:
        due = discharged + timedelta(days=policy.due_days)
        target = _add_working_days(discharged, policy.target_days, policy.holidays)
        last_working_day = _working_day_on_or_before(due, policy.holidays)
    except OverflowError as exc:
        raise ValueError("deadlines are outside the supported date range") from exc

    return Deadlines(
        discharged=discharged,
        due=due,
        target=target,
        last_working_day=last_working_day,
        overdue=today > due,
        notice_late=received_on > due,
        target_missed=today > target,
    )
