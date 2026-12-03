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


def test_automatic_recovery_keeps_native_wind_civil_preview_after_gas_day_rejection(monkeypatch):
    from gasops_app import terna_recovery as recovery,terna_history,terna_civil_availability as civil
    monkeypatch.setattr(terna_history,"sync_private",lambda *a:([],"unavailable"))
    monkeypatch.setattr(f,"get_token",lambda *a:"fixture")
    calls=[]
    def request(method,url,**kw):
        calls.append(url)
        rows=fixture()
        for r in rows:r["forecast"]="700" if r["zone"]=="Italy" else "100"
        return {"result":{"status":"Completed"},"native_wind":rows} if url==f.WIND else {"result":{"status":"Completed"}}
    monkeypatch.setattr(f,"_json_request",request)
    result=recovery.acquire("fixture","fixture",("forward",),clock=lambda:NOW)
    assert calls==[f.LOAD,f.WIND] and not result["items"]
    assert result["attempts"]["forward"]["outcome"]=="partial"
    state={}
    recovery.apply(state,result,NOW)
    row=next(r for r in civil.rows(state,NOW) if r["kind"]=="wind" and r["civil_day"]==str(DAY))
    assert row["display_state"]=="available" and row["value_gwh"]>0
    assert row["reference_exact_match"] is False
    assert f.STATE not in state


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


def reference_csv(rows):
    import csv
    from io import StringIO
    out=StringIO()
    w=csv.writer(out)
    w.writerow(["reference_date","session","zone","forecast_MW"])
    for row in rows:
        t=datetime.fromisoformat(row["reference_date"]+row["date_offset"])
        w.writerow([t.isoformat(),"MSD1",row["zone"],row["forecast"]])
    return out.getvalue().encode()


def test_explicit_mw_reference_matches_all_768_slots_but_does_not_promote():
    rows=fixture()
    for r in rows:r["forecast"]="700" if r["zone"]=="Italy" else "100"
    raw=reference_csv(rows)
    ev={}
    with pytest.raises(ValueError):
        f.parse({"result":{"status":"Completed"},"native_unknown_array":rows},"wind",
                DAY,DAY,NOW,evidence=ev,wind_reference=raw)
    report=ev["native_wind_diagnostic"]["mw_reference_comparison"]
    assert report["expected"]==report["compared"]==report["exact_matches"]==768
    assert report["outcome"]=="exact_match"
    assert not report["operational_eligible"]
    assert not ev["native_wind_diagnostic"]["operational_eligible"]
    assert ev["native_wind_diagnostic"]["quantity_unit"]=="unverified"


def test_reference_mismatch_and_missing_native_slot():
    rows=fixture()
    for r in rows:r["forecast"]="700" if r["zone"]=="Italy" else "100"
    raw=reference_csv(rows)
    rows[0]["forecast"]="123"
    rows.pop(1)
    report=n.inspect(rows,DAY,DAY,NOW,f.ZONES,reference=raw)["mw_reference_comparison"]
    assert report["expected"]==768 and report["compared"]==767
    assert report["exact_matches"]==766
    assert report["outcome"]=="incomplete_or_mismatch"


@pytest.mark.parametrize("defect",["missing","duplicate","wrong_session","wrong_offset","national"])
def test_reference_rejects_bad_grid_or_scope(defect):
    rows=fixture()
    for r in rows:r["forecast"]="700" if r["zone"]=="Italy" else "100"
    ref=[dict(r) for r in rows]
    if defect=="missing":ref.pop()
    elif defect=="duplicate":ref.append(dict(ref[0]))
    elif defect=="wrong_offset":ref[0]["date_offset"]="+03:00"
    elif defect=="national":ref[-1]["forecast"]="999"
    raw=reference_csv(ref)
    if defect=="wrong_session":raw=raw.replace(b",MSD1,",b",MSD2,",1)
    report=n.inspect(rows,DAY,DAY,NOW,f.ZONES,reference=raw)["mw_reference_comparison"]
    assert report=={"outcome":"invalid_reference","operational_eligible":False}


@pytest.mark.parametrize("form",["iso_T","fraction_zero","minutes","embedded","compact_offset","hour_offset"])
def test_equivalent_native_timestamp_spellings_compare_exactly(form):
    rows=fixture()
    for r in rows:r["forecast"]="700" if r["zone"]=="Italy" else "100"
    raw=reference_csv(rows)
    for r in rows:
        if form=="iso_T":r["reference_date"]=r["reference_date"].replace(" ","T")
        elif form=="fraction_zero":r["reference_date"]+=".000"
        elif form=="minutes":r["reference_date"]=r["reference_date"][:-3]
        elif form=="embedded":r["reference_date"]=r["reference_date"].replace(" ","T")+r["date_offset"]
        elif form=="compact_offset":r["date_offset"]=r["date_offset"].replace(":","")
        elif form=="hour_offset":r["date_offset"]=r["date_offset"][:3]
    report=n.inspect(rows,DAY,DAY,NOW,f.ZONES,reference=raw)
    assert report["rejected_by_reason"]=={}
    assert report["mw_reference_comparison"]["exact_matches"]==768
    assert not report["operational_eligible"]


@pytest.mark.parametrize("change,reason",[
    ({"session_type":"MSD2"},"session"),
    ({"zone":"private_unknown_label"},"zone"),
    ({"date_tz":"UTC"},"timezone_label"),
    ({"reference_date":"private_unknown_date"},"timestamp_format"),
    ({"reference_date":"2026-11-30T00:00:00.001"},"interval_alignment"),
    ({"reference_date":"2026-11-30T00:00:01"},"interval_alignment"),
    ({"reference_date":"2026-11-30T00:01:00"},"interval_alignment"),
    ({"reference_date":"2026-11-30T00:00:00+02:00"},"rome_offset_mismatch"),
    ({"date_offset":"+0200"},"rome_offset_mismatch"),
    ({"date_offset":"private_unknown_offset"},"offset_format"),
])
def test_specific_native_rejection_without_raw_values(change,reason):
    rows=fixture()
    rows[0].update(change)
    report=n.inspect(rows,DAY,DAY,NOW,f.ZONES)
    assert report["rejected_by_reason"]=={reason:1}
    assert "private_unknown" not in json.dumps(report)
    assert not report["operational_eligible"]


def test_zero_comparable_slots_is_not_a_numeric_mismatch():
    rows=fixture()
    for r in rows:r["forecast"]="700" if r["zone"]=="Italy" else "100"
    raw=reference_csv(rows)
    for r in rows:r["date_tz"]="UTC"
    report=n.inspect(rows,DAY,DAY,NOW,f.ZONES,reference=raw)
    assert report["reference_format_counts"]["date_tz"]=={"UTC":768}
    assert report["rejected_by_reason"]=={"timezone_label":768}
    assert report["mw_reference_comparison"]["outcome"]=="no_comparable_slots"


def test_civil_preview_integrates_national_once_with_empirical_basis():
    rows=fixture()
    for r in rows:r["forecast"]="700" if r["zone"]=="Italy" else "100"
    preview=[]
    report=n.inspect(rows,DAY,DAY,NOW,f.ZONES,reference=reference_csv(rows),civil_preview=preview)
    assert preview==[{"civil_day":str(DAY),"wind_gwh":16.8,"slots_per_zone":96,"zones":7,
        "quantity_basis":n.WIND_MW_BASIS_V1,"reference_exact_match":True,"issue_timestamp_verified":False}]
    assert not report["operational_eligible"]
    assert "wind_gwh" not in json.dumps(report)
    preview=[]
    n.inspect(rows,DAY,DAY,NOW,f.ZONES,civil_preview=preview)
    assert preview[0]["wind_gwh"]==16.8 and not preview[0]["reference_exact_match"]


@pytest.mark.parametrize("defect",["missing","duplicate","national","reference","offset"])
def test_civil_wind_preview_fail_closed(defect):
    rows=fixture()
    for r in rows:r["forecast"]="700" if r["zone"]=="Italy" else "100"
    raw=reference_csv(rows) if defect=="reference" else None
    if defect=="missing":rows.pop()
    elif defect=="duplicate":rows.append(dict(rows[0]))
    elif defect=="national":rows[-1]["forecast"]="701"
    elif defect=="reference":
        for r in rows:r["forecast"]="1400" if r["zone"]=="Italy" else "200"
    else:rows[0]["date_offset"]="+03:00"
    preview=[]
    n.inspect(rows,DAY,DAY,NOW,f.ZONES,reference=raw,civil_preview=preview)
    assert preview==[]


def test_native_wind_preview_does_not_create_gas_day_rows():
    rows=fixture()
    for r in rows:r["forecast"]="700" if r["zone"]=="Italy" else "100"
    preview=[];ev={}
    with pytest.raises(ValueError):
        f.parse({"result":{"status":"Completed"},"native_unknown_array":rows},"wind",
            DAY,DAY,NOW,evidence=ev,civil_preview=preview)
    assert preview[0]["wind_gwh"]==16.8
    assert ev["native_wind_diagnostic"]["civil_preview_available"]
    assert not ev["native_wind_diagnostic"]["operational_eligible"]


def test_publication_chronology_is_conditional_not_issue_verification():
    rows=fixture()
    for r in rows:r["publication_date"]="2026-11-29T15:00:00"
    report=n.inspect(rows,DAY,DAY,NOW,f.ZONES)
    assert report["publication_chronology"]=={"not_after_acquisition_or_interval":768}
    assert report["civil_days"][0]["distinct_publication_labels"]==1
    assert report["publication_local_timezone_hypothesis"]=="Europe/Rome"
    assert not report["issue_timestamp_verified"]
    assert "2026-11-29T15:00:00" not in json.dumps(report)


@pytest.mark.parametrize("value,reason",[
    ("2026-11-30T23:00:00","after_acquisition"),
    ("2026-11-30T01:00:00","after_interval_start"),
    ("2026-10-25T02:30:00","rome_local_ambiguous_or_missing"),
    ("2026-03-29T02:30:00","rome_local_ambiguous_or_missing"),
    ("2026-11-29","date_only"),
])
def test_publication_chronology_distinguishes_time_ambiguity(value,reason):
    target=datetime(2026,11,29,23,tzinfo=timezone.utc)
    assert n.publication_chronology(value,NOW,target)==reason


def test_next_civil_native_wind_preview_without_archive_promotion(monkeypatch):
    target=DAY+timedelta(days=1)
    rows=fixture(target)
    for r in rows:r["forecast"]="700" if r["zone"]=="Italy" else "100"
    monkeypatch.setattr(f,"get_token",lambda *a:"test-token")
    def request(method,url,**kw):
        assert kw["params"]["dateFrom"]==kw["params"]["dateTo"]=="01/12/2026"
        if url==f.LOAD:return {"result":{"status":"Completed"},"forecast_load":[]}
        return {"result":{"status":"Completed"},"native_unknown_array":rows}
    monkeypatch.setattr(f,"_json_request",request)
    report,previews=f.probe_next_civil("id","secret",DAY,NOW,lambda:NOW)
    assert previews["wind"]["rows"][0]["wind_gwh"]==16.8
    assert report["services"]["Wind Production Forecast"]["civil_preview_available"]
    assert report["services"]["Wind Production Forecast"]["http_status"]==200
    assert not report["archive_modified"]
    assert not report["services"]["Wind Production Forecast"]["forecast_diagnostic"]["native_wind_diagnostic"]["operational_eligible"]
    assert "wind_gwh" not in json.dumps(report)


def test_native_civil_preview_is_partial_not_missing_schema(monkeypatch):
    rows=fixture()
    for r in rows:r["forecast"]="700" if r["zone"]=="Italy" else "100"
    monkeypatch.setattr(f,"get_token",lambda *a:"test-token")
    def request(method,url,**kw):
        if url==f.LOAD:return {"result":{"status":"Completed"},"forecast_load":[]}
        return {"result":{"status":"Completed"},"native_unknown_array":rows}
    monkeypatch.setattr(f,"_json_request",request)
    diagnostics={};preview={}
    with pytest.raises(f.TernaBatchError):
        f.acquire("id","secret",DAY,DAY,NOW,lambda:NOW,service_records=diagnostics,wind_preview=preview)
    record=diagnostics["Wind Production Forecast"]
    assert record["outcome"]=="partial" and record["http_status"]==200
    assert record["reason_code"]=="no_observation"
    assert record["civil_preview_available"] and preview["rows"][0]["wind_gwh"]==16.8


def test_native_wind_gas_day_coverage_and_sample_unit_evidence():
    rows=fixture()
    for r in rows:r["forecast"]="700" if r["zone"]=="Italy" else "100"
    report=n.inspect(rows,DAY,DAY,NOW,f.ZONES,reference=reference_csv(rows))
    gas=report["gas_days"][0]
    assert gas["expected_slots_per_zone"]==96
    assert set(gas["valid_slots_by_zone"].values())=={72}
    assert set(gas["next_civil_day_valid_by_zone"].values())=={0}
    assert gas["coverage_state"]=="missing_next_civil_tail"
    assert gas["comparable_slots"]==gas["exact_national_sum_matches"]==72
    assert report["empirical_unit_evidence"]=={"unit":"MW","civil_day":str(DAY),
        "basis":"exact_match_operator_reference","provider_certified":False}
    assert not gas["operational_eligible"] and not report["issue_timestamp_verified"]


def test_native_complete_same_response_grid_remains_unqualified():
    rows=fixture()+fixture(DAY+timedelta(days=1))
    for r in rows:r["forecast"]="700" if r["zone"]=="Italy" else "100"
    report=n.inspect(rows,DAY,DAY,NOW,f.ZONES)
    gas=report["gas_days"][0]
    assert gas["coverage_state"]=="complete"
    assert gas["seven_zone_grid_complete"] and gas["national_grid_complete"]
    assert gas["comparable_slots"]==gas["exact_national_sum_matches"]==96
    assert "empirical_unit_evidence" not in report
    assert not gas["operational_eligible"] and not report["operational_eligible"]


@pytest.mark.parametrize("day,expected,tail",[(date(2026,10,24),100,28),(date(2026,3,28),92,20)])
def test_native_gas_day_dst_denominator(day,expected,tail):
    report=n.inspect(fixture(day),day,day,NOW,f.ZONES)
    gas=report["gas_days"][0]
    assert gas["expected_slots_per_zone"]==expected
    assert gas["next_civil_day_slots_per_zone"]==tail
    assert gas["coverage_state"]=="missing_next_civil_tail"
    assert not gas["operational_eligible"]
