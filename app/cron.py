"""Lightweight, zero-dependency 5-field cron expression parser and scheduler."""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import datetime, timedelta

CRON_MACROS: dict[str, str] = {
    "@yearly": "0 0 1 1 *",
    "@annually": "0 0 1 1 *",
    "@monthly": "0 0 1 * *",
    "@weekly": "0 0 * * 0",
    "@daily": "0 0 * * *",
    "@midnight": "0 0 * * *",
    "@hourly": "0 * * * *",
}

_MONTH_NAMES: dict[str, int] = {
    "JAN": 1,
    "FEB": 2,
    "MAR": 3,
    "APR": 4,
    "MAY": 5,
    "JUN": 6,
    "JUL": 7,
    "AUG": 8,
    "SEP": 9,
    "OCT": 10,
    "NOV": 11,
    "DEC": 12,
}

_DOW_NAMES: dict[str, int] = {
    "SUN": 0,
    "MON": 1,
    "TUE": 2,
    "WED": 3,
    "THU": 4,
    "FRI": 5,
    "SAT": 6,
}

# Search at most 28 years ahead (covers leap years including century boundaries).
_MAX_SEARCH_YEARS = 28


def _parse_atom(
    token: str,
    min_value: int,
    max_value: int,
    names: dict[str, int] | None = None,
    allow_7_as_0: bool = False,
) -> int:
    upper = token.upper()
    if names and upper in names:
        return names[upper]
    try:
        value = int(token)
    except ValueError as exc:
        raise ValueError(f"Invalid cron value {token!r}.") from exc

    if allow_7_as_0 and value == 7:
        return 7
    if value < min_value or value > max_value:
        raise ValueError(
            f"Cron value {value} out of range ({min_value}-{max_value})."
        )
    return value


def _parse_field(
    field_text: str,
    field_name: str,
    min_value: int,
    max_value: int,
    names: dict[str, int] | None = None,
    allow_7_as_0: bool = False,
) -> tuple[frozenset[int], bool]:
    """Parse one cron field into (allowed_values, is_wildcard)."""
    cleaned = field_text.strip()
    if not cleaned:
        raise ValueError(f"Cron {field_name} field cannot be empty.")

    is_wildcard = cleaned == "*"
    values: set[int] = set()

    for part in cleaned.split(","):
        part = part.strip()
        if not part:
            raise ValueError(
                f"Invalid empty list item in cron {field_name} field {field_text!r}."
            )

        if "/" in part:
            pieces = part.split("/")
            if len(pieces) != 2 or not pieces[1]:
                raise ValueError(
                    f"Invalid step syntax in cron {field_name} field: {part!r}."
                )
            range_part, step_text = pieces
            try:
                step = int(step_text)
            except ValueError as exc:
                raise ValueError(
                    f"Invalid step value in cron {field_name} field: {step_text!r}."
                ) from exc
            if step <= 0:
                raise ValueError(
                    f"Step value in cron {field_name} field must be positive (got {step})."
                )
        else:
            range_part = part
            step = 1

        if range_part == "*":
            start, end = min_value, max_value
        elif "-" in range_part:
            bounds = range_part.split("-")
            if len(bounds) != 2 or not bounds[0] or not bounds[1]:
                raise ValueError(
                    f"Invalid range syntax in cron {field_name} field: {range_part!r}."
                )
            start = _parse_atom(bounds[0], min_value, max_value, names, allow_7_as_0)
            end = _parse_atom(bounds[1], min_value, max_value, names, allow_7_as_0)
            if allow_7_as_0 and start == 7:
                start = 0
                if end == 7:
                    end = 0
            if start > end:
                raise ValueError(
                    f"Invalid range in cron {field_name} field: {start} > {end}."
                )
        else:
            start = _parse_atom(range_part, min_value, max_value, names, allow_7_as_0)
            end = max_value if "/" in part else start

        for val in range(start, end + 1, step):
            if allow_7_as_0 and val == 7:
                values.add(0)
            else:
                values.add(val)

    if not values:
        raise ValueError(f"Cron {field_name} field {field_text!r} matched no values.")

    return frozenset(values), is_wildcard


@dataclass(frozen=True)
class CronSchedule:
    """Compiled 5-field cron expression."""

    expression: str
    minutes: frozenset[int]
    hours: frozenset[int]
    days_of_month: frozenset[int]
    months: frozenset[int]
    days_of_week: frozenset[int]
    dom_wildcard: bool
    dow_wildcard: bool

    def matches_day(self, year: int, month: int, day: int) -> bool:
        """Return True if the given calendar date satisfies DOM/DOW rules.

        Follows standard Vixie cron semantics: when both day-of-month and
        day-of-week are restricted (neither is '*'), a date matches if either
        matches.
        """
        dom_match = day in self.days_of_month
        # Python weekday(): Mon=0..Sat=5, Sun=6 -> cron DOW: Sun=0, Mon=1..Sat=6
        cron_dow = (calendar.weekday(year, month, day) + 1) % 7
        dow_match = cron_dow in self.days_of_week

        if self.dom_wildcard and self.dow_wildcard:
            return True
        if self.dom_wildcard:
            return dow_match
        if self.dow_wildcard:
            return dom_match
        return dom_match or dow_match

    def next_run(self, after: datetime) -> datetime:
        """Return the next matching datetime strictly after ``after``.

        Preserves ``after.tzinfo`` and sets seconds/microseconds to 0.
        """
        tz = after.tzinfo
        candidate = (after + timedelta(minutes=1)).replace(second=0, microsecond=0)
        max_year = candidate.year + _MAX_SEARCH_YEARS

        sorted_minutes = sorted(self.minutes)
        sorted_hours = sorted(self.hours)
        sorted_months = sorted(self.months)

        year = candidate.year
        month = candidate.month
        day = candidate.day
        hour = candidate.hour
        minute = candidate.minute

        while year <= max_year:
            # Find next matching month.
            next_month = next((m for m in sorted_months if m >= month), None)
            if next_month is None:
                year += 1
                month = sorted_months[0]
                day = 1
                hour = sorted_hours[0]
                minute = sorted_minutes[0]
                continue
            if next_month != month:
                month = next_month
                day = 1
                hour = sorted_hours[0]
                minute = sorted_minutes[0]

            # Find next matching day in this month.
            days_in_month = calendar.monthrange(year, month)[1]
            found_day = None
            for d in range(day, days_in_month + 1):
                if self.matches_day(year, month, d):
                    found_day = d
                    break

            if found_day is None:
                if month == 12:
                    year += 1
                    month = 1
                else:
                    month += 1
                day = 1
                hour = sorted_hours[0]
                minute = sorted_minutes[0]
                continue

            if found_day != day:
                day = found_day
                hour = sorted_hours[0]
                minute = sorted_minutes[0]

            # Find next matching hour.
            next_hour = next((h for h in sorted_hours if h >= hour), None)
            if next_hour is None:
                next_date = datetime(year, month, day) + timedelta(days=1)
                year, month, day = next_date.year, next_date.month, next_date.day
                hour = sorted_hours[0]
                minute = sorted_minutes[0]
                continue
            if next_hour != hour:
                hour = next_hour
                minute = sorted_minutes[0]

            # Find next matching minute.
            next_minute = next((m for m in sorted_minutes if m >= minute), None)
            if next_minute is None:
                next_dt = datetime(year, month, day, hour) + timedelta(hours=1)
                year, month, day, hour = (
                    next_dt.year,
                    next_dt.month,
                    next_dt.day,
                    next_dt.hour,
                )
                minute = sorted_minutes[0]
                continue

            return datetime(year, month, day, hour, next_minute, tzinfo=tz)

        raise ValueError(
            f"Cron expression {self.expression!r} has no valid run time within "
            f"{_MAX_SEARCH_YEARS} years."
        )


def parse_cron(expression: str) -> CronSchedule:
    """Parse and validate a 5-field cron expression or standard macro."""
    if not isinstance(expression, str) or not expression.strip():
        raise ValueError("Cron expression must be a non-empty string.")

    raw = expression.strip()
    expanded = CRON_MACROS.get(raw.lower(), raw)
    fields = expanded.split()
    if len(fields) != 5:
        raise ValueError(
            f"Invalid cron expression {expression!r}: expected 5 fields "
            "(minute hour day-of-month month day-of-week) or a macro "
            f"({', '.join(sorted(CRON_MACROS))})."
        )

    minutes, _ = _parse_field(fields[0], "minute", 0, 59)
    hours, _ = _parse_field(fields[1], "hour", 0, 23)
    days_of_month, dom_wildcard = _parse_field(fields[2], "day-of-month", 1, 31)
    months, _ = _parse_field(fields[3], "month", 1, 12, names=_MONTH_NAMES)
    days_of_week, dow_wildcard = _parse_field(
        fields[4],
        "day-of-week",
        0,
        6,
        names=_DOW_NAMES,
        allow_7_as_0=True,
    )

    schedule = CronSchedule(
        expression=raw,
        minutes=minutes,
        hours=hours,
        days_of_month=days_of_month,
        months=months,
        days_of_week=days_of_week,
        dom_wildcard=dom_wildcard,
        dow_wildcard=dow_wildcard,
    )

    # Verify the schedule is actually satisfiable (e.g. rejects "0 0 31 2 *").
    if dow_wildcard:
        max_days_for_any_month = max(
            calendar.monthrange(2024, m)[1] for m in months
        )
        if not any(d <= max_days_for_any_month for d in days_of_month):
            raise ValueError(
                f"Cron expression {expression!r} never matches any calendar date."
            )

    return schedule
