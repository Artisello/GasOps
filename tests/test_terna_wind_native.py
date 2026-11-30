from datetime import date,datetime,timedelta,timezone,time
import json
import pytest
from gasops_app import terna_forward as f,terna_wind_native as n
from gasops_app.data import ROME

DAY=date(2026,11,30)
NOW=datetime(2026,11,30,18,53,tzinfo=timezone.utc)

def fixture(day=DAY):
    start=datetime.combine(day,time.min,ROME).astimezone(timezone.utc)
    end=datetime.combine(day+timedelta(days=1),time.min,ROME).astimezone(timezone.utc)
    return [{"publication_date":str(day-timedelta(days=1)),
        "reference_date":(t:= (start+timedelta(minutes=15*i)).astimezone(ROME)).strftime("%Y-%m-%d %H:%M:%S"),
        "date_tz":"Europe/Rome","date_offset":t.isoformat()[-6:],"zone":z,
        "session_type":"MSD1","forecast":"701.234567" if z=="Italy" else "100.1763667142857142857142857"}
        for i in range(int((end-start).total_seconds()/900)) for z in (*sorted(f.REQUIRED),"Italy")]

def test_native_response_recognized_but_never_promoted():
    rows=fixture()
    ev={}
    with pytest.raises(ValueError):
        f.parse({"result":{"status":"Completed"},"native_unknown_array":rows},"wind",DAY,DAY,NOW,evidence=ev)
    assert ev["schema"]=="native_forecast_unit_unverified"
    report=ev["native_wind_diagnostic"]
    assert report["received"]==768
    assert report["publication_formats"]=={"date_only":768}
    assert report["civil_days"][0]["seven_zone_grid_complete"]
    assert report["civil_days"][0]["national_grid_complete"]
    assert report["civil_days"][0]["comparable_slots"]==96
    assert report["quantity_unit"]=="unverified"
    assert not report["operational_eligible"] and not report["issue_timestamp_verified"]
    assert "701.234567" not in json.dumps(ev)
    assert "native_unknown_array" not in json.dumps(ev)

def test_national_is_separate_and_exact_comparison_not_unit_proof():
    rows=fixture()
    for r in rows:r["forecast"]="700" if r["zone"]=="Italy" else "100"
    report=n.inspect(rows,DAY,DAY,NOW,f.ZONES)
    assert report["civil_days"][0]["exact_national_sum_matches"]==96
    assert not report["national_label_summed_into_zones"]
    assert not report["operational_eligible"]
    rows[0]["forecast"]="1"
    assert n.inspect(rows,DAY,DAY,NOW,f.ZONES)["civil_days"][0]["exact_national_sum_matches"]==95

@pytest.mark.parametrize("defect",["duplicate","missing","offset","value","future_publication"])
def test_bad_native_grid_cannot_be_complete(defect):
    rows=fixture()
    if defect=="duplicate":rows.append(dict(rows[0]))
    elif defect=="missing":rows.pop(0)
    elif defect=="offset":rows[0]["date_offset"]="+03:00"
    elif defect=="value":rows[0]["forecast"]="NaN"
    else:rows[0]["publication_date"]="2026-12-01"
    r=n.inspect(rows,DAY,DAY,NOW,f.ZONES)
    assert not r["civil_days"][0]["seven_zone_grid_complete"]
    assert not r["operational_eligible"]

def test_dst_civil_grid_with_explicit_offsets():
    day=date(2026,10,25)
    r=n.inspect(fixture(day),day,day,NOW,f.ZONES)
    assert r["civil_days"][0]["expected_slots_per_zone"]==100
    assert r["civil_days"][0]["seven_zone_grid_complete"]
