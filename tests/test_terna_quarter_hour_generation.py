from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from gasops_app import terna_power as power, terna_acceptance as acceptance
from gasops_app import terna_diagnostics as diag, terna_history as history

NOW = datetime(2026, 11, 30, 10, tzinfo=timezone.utc)


def generation(day, step=15, metric="Thermal"):
    start, end = power._start(day), power._start(day + timedelta(days=1))
    rows = []
    for i in range(int((end-start).total_seconds() // (step*60))):
        local = (start + timedelta(minutes=i*step)).astimezone(power.ROME)
        rows.append({"date":local.strftime("%Y-%m-%d %H:%M:%S"),
                     "date_tz":"Europe/Rome","date_offset":local.isoformat()[-6:],
                     "primary_source":metric,"actual_generation_GWh":"0.5"})
    return rows


def payload(rows):
    return {"result":{"status":"Completed"},"actual_generation":rows}


@pytest.mark.parametrize("day,slots", [
    (date(2026,11,28),96),
    (date(2026,3,28),92),
    (date(2026,10,24),100),
])
def test_quarter_hour_energy_and_dst(day,slots):
    rows = power.parse_power(payload(generation(day)), "generation", day, day)
    thermal = rows[0]
    assert thermal["expected_slots"] == thermal["valid_slots"] == slots
    assert thermal["gwh"] == Decimal("0.5")*slots
    item = {"rows":rows,"first":day,"last":day,"acquired":NOW.isoformat()}
    assert acceptance._coverage(item,"Thermal",day,day)["valid"] == 1
    assert not power.quantity_usable(thermal)
    assert power.quantity_diagnostic(rows)["generation_quarter_hour_days_pending"]==1
    with pytest.raises(ValueError):
        history.make_batch(item,NOW)
    # Old archives can be retained without silently modifying their quantities.
    legacy={"day":str(day),"metric":"Thermal","slots":slots,"gwh":float(thermal["gwh"])}
    assert not power.quantity_usable(legacy)
    assert power.paired(rows,{str(day):100})==[]


def test_hourly_history_still_valid():
    day=date(2026,11,28)
    rows=power.parse_power(payload(generation(day,60)),"generation",day,day)
    assert rows[0]["expected_slots"]==24
    assert rows[0]["gwh"]==Decimal("12")
    assert power.quantity_usable(rows[0])


def test_no_hourly_downgrade_on_sparse_quarter_hour_batch():
    day=date(2026,11,27)
    next_day=day+timedelta(days=1)
    raw=generation(day)+generation(next_day,60)
    rows=power.parse_power(payload(raw),"generation",day,next_day)
    thermal=[r for r in rows if r["metric"]=="Thermal"]
    assert thermal[0]["gwh"]==Decimal("48")
    assert thermal[1]["expected_slots"]==96
    assert thermal[1]["valid_slots"]==24
    assert thermal[1]["gwh"] is None


def test_missing_or_conflicting_slots_not_interpolated():
    day=date(2026,11,28)
    raw=generation(day)
    for partial in (raw[:-1],raw+[dict(raw[3],actual_generation_GWh="4")]):
        rows=power.parse_power(payload(partial+generation(day,metric="Wind")),"generation",day,day)
        assert rows[0]["valid_slots"]==95 and rows[0]["gwh"] is None
        assert rows[1]["gwh"]==Decimal("48")


def test_probe_accepts_five_complete_quarter_hour_categories(monkeypatch):
    day=power.latest_day(NOW)
    raw=[r for metric in power.SOURCES for r in generation(day,metric=metric)]
    monkeypatch.setattr(power,"get_token",lambda *a:"fixture-token")
    monkeypatch.setattr(power,"_json_request",lambda *a,**k:payload(raw))
    result=diag.probe("id","secret","Actual Generation",now=NOW)
    assert result["status"]=="HTTP 200"
    assert result["coverage"]=={"day":str(day),"valid":5,"expected":5}
    assert result["quantity_diagnostic"]["generation_quarter_hour_days_pending"]==1


def test_wrong_grid_still_rejected():
    day=date(2026,11,28)
    raw=generation(day)
    with pytest.raises(power.TernaTimestampError):
        power.parse_power(payload(raw+[dict(raw[0],date="2026-11-28 06:05:00")]),
                          "generation",day,day)


def test_quarter_hour_generation_not_sent_to_ai_but_load_preserved():
    from gasops_app.briefing_market_sources import power_context
    day=power.latest_day(NOW)
    rows=power.parse_power(payload(generation(day)),"generation",day,day)
    rows.append({"gas_day":str(day),"metric":"load","gwh":775.235,"valid_slots":96,"expected_slots":96})
    result=power_context({"rows":rows,"acquired":NOW.isoformat()},NOW)
    assert set(result["values"])=={"load"}
    assert result["quality_review"]
    assert "base quantitativa non verificata" in result["limitation"]
