"""P7.3.1: same chronology for screening and storage, no network."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from gasops_app.early_warning import screen
from gasops_app.storage_intelligence import analyze, SOURCE, SCOPE
from gasops_app.system_status import Coverage, Measure
from gasops_app.temporal_provenance import closed_measure_chronology

DAY = date(2026, 11, 27)
NOW = datetime(2026, 11, 29, 12, tzinfo=timezone.utc)
ACQUIRED = NOW - timedelta(hours=2)


def measure(day, published, acquired=ACQUIRED):
    return Measure(Decimal("100"), "GWh/d", day, SOURCE, "GIE AGSI+",
                   observed_at=published, retrieved_at=acquired,
                   status="historical", freshness="fresh",
                   coverage=Coverage(1, 1), scope=SCOPE)


@pytest.mark.parametrize("published,acquired,reason", [
    (ACQUIRED + timedelta(minutes=1), ACQUIRED, "pubblicazione_non_verificata"),
    (ACQUIRED.replace(tzinfo=None), ACQUIRED, "pubblicazione_non_verificata"),
    (None, None, "acquisizione_non_verificata"),
    (None, ACQUIRED.replace(tzinfo=None), "acquisizione_non_verificata"),
    (None, NOW + timedelta(seconds=1), "acquisizione_non_verificata"),
    (ACQUIRED, ACQUIRED, None),
    (ACQUIRED - timedelta(minutes=1), ACQUIRED, None),
    (None, ACQUIRED, None),
])
def test_shared_current_qualification(published, acquired, reason):
    current = measure(DAY, published, acquired)
    previous = measure(DAY - timedelta(days=1), None)
    warning = screen(DAY, NOW, {"demand": current}, {"demand": previous}, {})
    row = next(r for r in warning["rows"] if r["id"] == "demand")
    storage = analyze(DAY, NOW, {DAY: {"withdrawal": current}})["current"]
    assert storage["issues"].get("withdrawal") == reason
    assert (storage["values"]["withdrawal"] is None) == (reason is not None)
    if reason:
        assert row["reason"] == reason
        assert row["state"] == "unknown" and row["score"] is None
    else:
        assert row["state"] == "normal" and Decimal(row["score"]) == 0


def test_bad_publication_in_baseline_not_used():
    previous = DAY - timedelta(days=1)
    result = screen(DAY, NOW, {"demand": measure(DAY, None)},
                    {"demand": measure(previous, ACQUIRED + timedelta(seconds=1))}, {})
    row = next(r for r in result["rows"] if r["id"] == "demand")
    assert row["state"] == "unknown" and row["baseline_n"] == 0
    assert row["baseline_issues"] == [{"period": str(previous), "reason": "pubblicazione_non_verificata"}]


def test_repeated_local_hour_compared_as_absolute_instants():
    zone = ZoneInfo("Europe/Rome")
    acquired = datetime(2026, 10, 25, 2, 45, tzinfo=zone, fold=0)
    published = datetime(2026, 10, 25, 2, 15, tzinfo=zone, fold=1)
    captured = datetime(2026, 10, 25, 12, tzinfo=zone)
    day = date(2026, 10, 23)
    assert closed_measure_chronology(day, captured, acquired, published) == "pubblicazione_non_verificata"
    assert closed_measure_chronology(day, captured, published, acquired) is None


def test_capture_and_closed_day_boundary():
    from gasops_app.gas_calendar import gas_day_bounds
    end = gas_day_bounds(DAY)[1]
    assert closed_measure_chronology(DAY, end, end, end) is None
    before = end - timedelta(seconds=1)
    assert closed_measure_chronology(DAY, before, before) == "giorno_non_concluso"
    with pytest.raises(ValueError):
        closed_measure_chronology(DAY, NOW.replace(tzinfo=None), ACQUIRED)
