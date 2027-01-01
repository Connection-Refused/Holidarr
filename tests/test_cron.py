"""Unit tests for the zero-dependency 5-field cron parser and scheduler."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.cron import parse_cron


def test_parse_and_next_run_daily() -> None:
    schedule = parse_cron("0 4 * * *")
    tz = timezone.utc

    # Before 04:00 -> same day 04:00
    assert schedule.next_run(datetime(2027, 1, 1, 3, 30, 0, tzinfo=tz)) == datetime(
        2027, 1, 1, 4, 0, 0, tzinfo=tz
    )
    # Exactly at 04:00 -> strictly after -> next day 04:00
    assert schedule.next_run(datetime(2027, 1, 1, 4, 0, 0, tzinfo=tz)) == datetime(
        2027, 1, 2, 4, 0, 0, tzinfo=tz
    )
    # Seconds after 04:00 -> next day 04:00
    assert schedule.next_run(datetime(2027, 1, 1, 4, 0, 45, tzinfo=tz)) == datetime(
        2027, 1, 2, 4, 0, 0, tzinfo=tz
    )


def test_steps_ranges_lists_and_names() -> None:
    schedule = parse_cron("*/15 9-17 * JAN,JUN MON-FRI")
    tz = timezone.utc

    # 2027-01-01 is a Friday
    assert schedule.next_run(datetime(2027, 1, 1, 8, 50, tzinfo=tz)) == datetime(
        2027, 1, 1, 9, 0, tzinfo=tz
    )
    assert schedule.next_run(datetime(2027, 1, 1, 9, 0, tzinfo=tz)) == datetime(
        2027, 1, 1, 9, 15, tzinfo=tz
    )
    # Past 17:45 on Friday -> Monday 2027-01-04 09:00
    assert schedule.next_run(datetime(2027, 1, 1, 17, 45, tzinfo=tz)) == datetime(
        2027, 1, 4, 9, 0, tzinfo=tz
    )


def test_day_of_week_7_and_7_7_mean_sunday() -> None:
    tz = timezone.utc
    # 2027-01-01 is Friday; Sunday is 2027-01-03
    for expr in ("0 12 * * 0", "0 12 * * 7", "0 12 * * 7-7", "0 12 * * SUN"):
        schedule = parse_cron(expr)
        assert schedule.next_run(datetime(2027, 1, 1, 0, 0, tzinfo=tz)) == datetime(
            2027, 1, 3, 12, 0, tzinfo=tz
        )


def test_dom_and_dow_both_restricted_uses_or() -> None:
    # Run on the 1st of the month OR on Sunday at 00:00
    schedule = parse_cron("0 0 1 * 0")
    tz = timezone.utc
    # 2027-01-01 is Friday (DOM matches)
    assert schedule.next_run(datetime(2026, 12, 31, 12, 0, tzinfo=tz)) == datetime(
        2027, 1, 1, 0, 0, tzinfo=tz
    )
    # Next match is Sunday 2027-01-03 (DOW matches)
    assert schedule.next_run(datetime(2027, 1, 1, 0, 0, tzinfo=tz)) == datetime(
        2027, 1, 3, 0, 0, tzinfo=tz
    )


def test_leap_day_schedule() -> None:
    schedule = parse_cron("30 2 29 2 *")
    tz = timezone.utc
    assert schedule.next_run(datetime(2027, 1, 1, 0, 0, tzinfo=tz)) == datetime(
        2028, 2, 29, 2, 30, tzinfo=tz
    )


@pytest.mark.parametrize(
    "macro,after,expected",
    [
        ("@hourly", datetime(2027, 1, 1, 10, 15, tzinfo=timezone.utc), datetime(2027, 1, 1, 11, 0, tzinfo=timezone.utc)),
        ("@daily", datetime(2027, 1, 1, 10, 15, tzinfo=timezone.utc), datetime(2027, 1, 2, 0, 0, tzinfo=timezone.utc)),
        ("@midnight", datetime(2027, 1, 1, 10, 15, tzinfo=timezone.utc), datetime(2027, 1, 2, 0, 0, tzinfo=timezone.utc)),
        ("@weekly", datetime(2027, 1, 1, 10, 15, tzinfo=timezone.utc), datetime(2027, 1, 3, 0, 0, tzinfo=timezone.utc)),
        ("@monthly", datetime(2027, 1, 1, 10, 15, tzinfo=timezone.utc), datetime(2027, 2, 1, 0, 0, tzinfo=timezone.utc)),
        ("@yearly", datetime(2027, 1, 1, 10, 15, tzinfo=timezone.utc), datetime(2028, 1, 1, 0, 0, tzinfo=timezone.utc)),
        ("@annually", datetime(2027, 1, 1, 10, 15, tzinfo=timezone.utc), datetime(2028, 1, 1, 0, 0, tzinfo=timezone.utc)),
    ],
)
def test_macros(macro: str, after: datetime, expected: datetime) -> None:
    assert parse_cron(macro).next_run(after) == expected


@pytest.mark.parametrize(
    "bad_expr",
    [
        "",
        "   ",
        "* * * *",
        "* * * * * *",
        "60 * * * *",
        "* 24 * * *",
        "* * 0 * *",
        "* * 32 * *",
        "* * * 13 *",
        "* * * * 8",
        "*/0 * * * *",
        "5-1 * * * *",
        "0 0 31 2 *",
        "@invalid",
        "foo * * * *",
    ],
)
def test_invalid_cron_expressions_rejected(bad_expr: str) -> None:
    with pytest.raises(ValueError):
        parse_cron(bad_expr)
