from datetime import datetime,timedelta,timezone
from decimal import Decimal
import json
import pytest
from gasops_app import terna_power as power,terna_acceptance as a
from gasops_app.public_data import cached_only
from gasops_app.source_health import session_health

NOW=datetime(2026,11,29,12,tzinfo=timezone.utc)

def fixture(first,last,now,missing=False):
    rows=[]
    for i in range(14):
        day=first+timedelta(days=i)
        for metric,slots in (("Thermal",24),("load",96)):
            if missing and metric=="load":continue
            rows.append({"gas_day":str(day),"metric":metric,"gwh":Decimal("12"),
                         "valid_slots":slots,"expected_slots":slots})
    diag={name:power.service_diagnostic(name,now) for name in a.METRICS}
    if missing:diag["Total Load"]=power.service_diagnostic("Total Load",now,error=power.TernaHTTPError(403,"Total Load"),outcome="failed")
    return {"rows":rows,"first":first,"last":last,"acquired":now.isoformat(),"warning":None,"service_diagnostics":diag}

@pytest.mark.parametrize("missing",[False,True])
def test_current_window_evidence_and_monitor(monkeypatch,missing):
    calls=[]
    def load(client,secret,first,last,*,now):
        calls.append((first,last))
        return fixture(first,last,now,missing)
    monkeypatch.setattr(power,"load_power",load)
    state={}
    report=a.verify(state,"private-id","private-secret",NOW)
    assert calls==[(power.latest_day(NOW)-timedelta(days=13),power.latest_day(NOW))]
    assert report["coverage_passed"] is not missing
    assert report["services"]["Actual Generation"]["valid"]==14
    assert report["services"]["Total Load"]["valid"]==(0 if missing else 14)
    assert "private" not in json.dumps(report) and "rows" not in json.dumps(report)
    assert a.verify(state,"private-id","private-secret",NOW+timedelta(seconds=30)) is None
    rows={r["source"]:r for r in session_health(state,NOW)}
    assert rows["Terna · generazione termica"]["valid"]==14
    assert rows["Terna · fabbisogno"]["valid"]==(0 if missing else 14)

def test_oauth_denial_marks_services_deferred_without_cache_loss(monkeypatch):
    end=power.latest_day(NOW)
    old=fixture(end-timedelta(days=13),end,NOW-timedelta(hours=2))
    state={a.SNAPSHOT:old}
    diag=power.service_diagnostic("OAuth",NOW,error=power.TernaHTTPError(403,power._SERVICES[power.TOKEN]),outcome="failed",stage="oauth")
    def fail(*args,**kw):
        raise power.TernaBatchError(["OAuth"],{"OAuth":diag})
    monkeypatch.setattr(power,"load_power",fail)
    report=a.verify(state,"id","secret",NOW)
    assert report["oauth"]["http_status"]==403
    assert all(r["outcome"]=="deferred" and r["http_status"] is None and r["valid"]==0 for r in report["services"].values())
    assert state[a.SNAPSHOT] is old
    assert not report["coverage_passed"]

def test_never_acquires_without_configuration_or_network(monkeypatch):
    monkeypatch.setattr(power,"load_power",lambda *a,**kw:pytest.fail("Unexpected request"))
    assert a.verify({},"","",NOW) is None
    with cached_only():
        assert a.verify({},"id","secret",NOW) is None

def test_invalid_slot_count_cannot_pass():
    end=power.latest_day(NOW)
    item=fixture(end-timedelta(days=13),end,NOW)
    item["rows"][0]["valid_slots"]=item["rows"][0]["expected_slots"]=1
    assert a._coverage(item,"Thermal",end-timedelta(days=13),end)["valid"]==13
