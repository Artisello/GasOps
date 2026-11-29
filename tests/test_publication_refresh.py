from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from gasops_app.publication_refresh import acer_publication_check, gie_publication_check, reusable

UTC = timezone.utc
HOUR = timedelta(hours=1)


def dt(day, hour=0, minute=0):
    return datetime(2026, 11, day, hour, minute, tzinfo=UTC)


def test_acer_weekend_cache_and_monday_release():
    result = SimpleNamespace(rows=[{"date": "2026-11-27", "eu": 86}])
    at = dt(27, 18)
    assert reusable("acer", result, at, dt(29, 12), 24 * HOUR)
    assert reusable("acer", result, at, dt(30, 17, 29), 24 * HOUR)
    assert not reusable("acer", result, at, dt(30, 17, 30), 24 * HOUR)
    assert acer_publication_check(dt(29, 12)).date() == date(2026, 11, 27)


def test_acer_missing_expected_edition_retries_without_weekend_extension():
    result = SimpleNamespace(rows=[{"date": "2026-11-27", "eu": None}])
    assert not reusable("acer", result, dt(27, 18), dt(27, 20), 24 * HOUR)


def test_arera_monthly_cache_only_extended_when_expected_month_present():
    current = SimpleNamespace(rows={"2026-10-01": 88})
    missing = SimpleNamespace(rows={"2026-09-01": 79})
    assert reusable("arera", current, dt(10), dt(10, 13), 12 * HOUR)
    assert not reusable("arera", missing, dt(10), dt(10, 13), 12 * HOUR)
    assert not reusable("arera", current, dt(10), dt(11), 12 * HOUR)


@pytest.mark.parametrize("day,expected", [(10, True), (24, False)])
def test_eurostat_bounded_monthly_polling(day, expected):
    assert reusable("eurostat", None, dt(day), dt(day, 9), 8 * HOUR) is expected
    assert not reusable("eurostat", None, dt(day, 10), dt(day, 9), 8 * HOUR)


def test_gie_window_uses_gas_day_and_cet():
    assert gie_publication_check(date(2026, 11, 27)) == dt(28, 19)
    assert gie_publication_check(date(2026, 7, 27)).utcoffset() == HOUR


def test_acer_missing_friday_edition_does_not_poll_every_two_hours_on_weekend():
    result = SimpleNamespace(rows=[{"date": "2026-11-26", "eu": 85}])
    assert reusable("acer", result, dt(28, 8), dt(28, 14), 24 * HOUR)
    assert not reusable("acer", result, dt(28, 8), dt(29, 8), 24 * HOUR)
