from datetime import datetime,timezone,date
from dataclasses import replace
import json
import pytest
from gasops_app.regulatory_deadlines import calendar,CATALOG

NOW=datetime(2026,11,29,12,tzinfo=timezone.utc)

def test_actual_published_calendar_and_consultation_separate():
    data=calendar(NOW)
    assert data["next_operator_date"]=="2026-12-15"
    assert data["upcoming_count"]==1
    assert data["upcoming_review_required"]==0
    assert {r["due"] for r in data["rows"] if r["kind"]=="operator_calendar"}=={
        "2026-10-15","2026-10-22","2026-11-15","2026-12-15"}
    assert all(r["completion"]=="unknown" for r in data["rows"])
    assert not data["coverage_complete"] and not data["automatic_updates"]
    assert data["rows"][-1]["kind"]=="consultation"
    assert data["rows"][-1]["timing"]=="past"
    json.dumps(data,allow_nan=False)

def test_local_rome_day_and_review_after_14_days():
    a=calendar(datetime(2026,12,14,23,30,tzinfo=timezone.utc))
    assert a["local_date"]=="2026-12-15"
    row=next(r for r in a["rows"] if r["id"].endswith("physical-final"))
    assert row["days_remaining"]==0 and row["timing"]=="today"
    assert row["review_required"] and a["upcoming_review_required"]==1
    b=calendar(datetime(2026,12,13,12,tzinfo=timezone.utc))
    assert b["upcoming_review_required"]==0

def test_past_date_never_declares_missed_or_completed():
    data=calendar(datetime(2026,12,16,12,tzinfo=timezone.utc))
    assert data["next_operator_date"] is None and data["upcoming_count"]==0
    assert all(r["timing"]=="past" and r["completion"]=="unknown" for r in data["rows"])

def test_horizon_not_complete_coverage():
    data=calendar(NOW,horizon_days=7)
    assert data["upcoming_count"]==0 and data["next_operator_date"]=="2026-12-15"
    assert not data["coverage_complete"]

def test_no_backdating_unreviewed_catalog():
    data=calendar(datetime(2026,11,28,12,tzinfo=timezone.utc))
    assert data["rows"]==[] and data["next_operator_date"] is None

@pytest.mark.parametrize("horizon",[0,366,True,30.5])
def test_invalid_horizon(horizon):
    with pytest.raises(ValueError):calendar(NOW,horizon_days=horizon)

def test_invalid_chronology_duplicate_and_unknown_kind():
    for entries in ((CATALOG[0],CATALOG[0]),(replace(CATALOG[0],checked=date(2020,1,1)),),
                    (replace(CATALOG[0],kind="binding"),)):
        with pytest.raises(ValueError):calendar(NOW,entries=entries)

def test_naive_timestamp_rejected():
    with pytest.raises(ValueError):calendar(NOW.replace(tzinfo=None))
