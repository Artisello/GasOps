from datetime import date, datetime, timedelta, timezone
import json

import pytest

from gasops_app import terna_power as power, terna_acceptance as acceptance
from gasops_app import terna_diagnostics as diag

NOW = datetime(2026, 11, 30, 10, tzinfo=timezone.utc)
DAY = date(2026, 11, 28)
ROW = {"date":"2026-11-28 06:00:00","date_tz":"Europe/Rome",
       "date_offset":"+01:00","primary_source":"Thermal","actual_generation_GWh":"2"}


@pytest.mark.parametrize("changes,reason", [
    ({"date_tz":"UTC"}, "timezone_label"),
    ({"date":"invalid"}, "timestamp_format"),
    ({"date_offset":"01:00"}, "offset_format"),
    ({"date":"2026-11-31 06:00:00"}, "invalid_datetime"),
    ({"date_offset":"+02:00"}, "rome_offset_mismatch"),
    ({"date":"2026-11-28 06:15:00"}, "interval_alignment"),
])
def test_distinct_timestamp_rejection(changes, reason):
    with pytest.raises(power.TernaTimestampError) as err:
        power._timestamp(dict(ROW, **changes), 60)
    assert power.timestamp_diagnostic(err.value) == {
        "expected_minutes":60,"rejected_by_reason":{reason:1}}
    assert err.value.diagnostic_code == "invalid_date"


def test_invalid_records_are_counted_not_used():
    rows = [ROW,dict(ROW,date_offset="+02:00"),
            dict(ROW,date="2026-11-28 06:10:00"),
            dict(ROW,date="2026-11-28 06:20:00")]
    with pytest.raises(power.TernaTimestampError) as err:
        power.parse_power({"result":{"status":"Completed"},"actual_generation":rows},
                          "generation",DAY,DAY)
    assert power.timestamp_diagnostic(err.value)["rejected_by_reason"] == {
        "rome_offset_mismatch":1,"interval_alignment":2}


def test_acceptance_preserves_valid_load_and_diagnostic(monkeypatch):
    monkeypatch.setattr(power,"get_token",lambda *a:"fixture-token")
    def request(method,url,**kwargs):
        if url==power.GEN:
            return {"result":{"status":"Completed"},"actual_generation":[dict(ROW,date_offset="+02:00")]}
        rows=[]
        end=power.latest_day(NOW)
        first=end-timedelta(days=13)
        start=power._start(first)
        for i in range(14*96):
            stamp=(start+timedelta(minutes=15*i)).astimezone(power.ROME)
            rows.append({"date":stamp.strftime("%Y-%m-%d %H:%M:%S"),
                         "date_tz":"Europe/Rome","date_offset":stamp.isoformat()[-6:],
                         "bidding_zone":"Italy","total_load_MW":"1000",
                         "forecast_total_load_MW":"1000"})
        return {"result":{"status":"Completed"},"total_load":rows}
    monkeypatch.setattr(power,"_json_request",request)
    report=acceptance.verify({},"fixture-id","fixture-secret",NOW)
    gen=report["services"]["Actual Generation"]
    assert gen["http_status"]==200 and gen["valid"]==0 and gen["reason_code"]=="invalid_date"
    assert gen["timestamp_diagnostic"]["rejected_by_reason"]=={"rome_offset_mismatch":1}
    assert report["services"]["Total Load"]["valid"]==14
    assert not report["coverage_passed"]
    assert "fixture" not in json.dumps(report)
    assert "actual_generation_GWh" not in json.dumps(report)


def test_single_probe_reports_timestamp_reason(monkeypatch):
    monkeypatch.setattr(power,"get_token",lambda *a:"fixture-token")
    monkeypatch.setattr(power,"_json_request",lambda *a,**k:{
        "result":{"status":"Completed"},
        "actual_generation":[dict(ROW,date="2026-11-28 06:10:00")]})
    result=diag.probe("id","secret","Actual Generation",now=NOW)
    assert result["status"]=="HTTP 200"
    assert result["timestamp_diagnostic"]["rejected_by_reason"]=={"interval_alignment":1}
