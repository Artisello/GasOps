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
        for metric,slots in ([ (m,24) for m in power.SOURCES]+[("load",96)]):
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
    assert report["schema_version"]==2
    assert report["quantity_gate_passed"]
    assert report["generation_coverage"]["quantitative"]["valid"]==14
    assert set(report["generation_coverage"]["categories"])==set(power.SOURCES)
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


@pytest.mark.parametrize("defect",["missing","duplicate","unmarked","wrong_basis"])
def test_acceptance_distinguishes_all_categories_and_quantity_basis(monkeypatch,defect):
    end=power.latest_day(NOW)
    first=end-timedelta(days=13)
    item=fixture(first,end,NOW)
    for r in item["rows"]:
        if r["metric"] in power.SOURCES:
            r.update(expected_slots=96,valid_slots=96,quantity_basis=power.GENERATION_BASIS_V1)
    target=next(r for r in item["rows"] if r["metric"]=="Wind" and r["gas_day"]==str(first))
    if defect=="missing":item["rows"].remove(target)
    elif defect=="duplicate":item["rows"].append(dict(target))
    elif defect=="unmarked":target.pop("quantity_basis")
    else:target["quantity_basis"]="unknown"
    monkeypatch.setattr(power,"load_power",lambda *a,**kw:item)
    report=a.verify({},"id","secret",NOW)
    temporal=report["generation_coverage"]["temporal"]
    quantitative=report["generation_coverage"]["quantitative"]
    assert temporal["valid"]==(13 if defect in ("missing","duplicate") else 14)
    assert quantitative["valid"]==13
    assert quantitative["missing_days"]==[str(first)]
    assert not report["quantity_gate_passed"]
    assert report["coverage_passed"]==(defect in ("unmarked","wrong_basis"))
    assert report["generation_coverage"]["categories"]["Thermal"]["quantitative"]["valid"]==14


def test_new_tagged_quarter_hour_all_categories_pass_quantity_gate(monkeypatch):
    end=power.latest_day(NOW)
    item=fixture(end-timedelta(days=13),end,NOW)
    for r in item["rows"]:
        if r["metric"] in power.SOURCES:
            r.update(expected_slots=96,valid_slots=96,quantity_basis=power.GENERATION_BASIS_V1)
    monkeypatch.setattr(power,"load_power",lambda *a,**kw:item)
    report=a.verify({},"id","secret",NOW)
    assert report["coverage_passed"] and report["quantity_gate_passed"]
    assert report["quantity_diagnostic"]["generation_quarter_hour_days_corrected"]==14
    assert not report["generation_coverage"]["provider_definition_confirmed"]
    assert not report["operational_certification"]


def test_summary_requires_current_separate_evidence(monkeypatch):
    end=power.latest_day(NOW)
    monkeypatch.setattr(power,"load_power",lambda *a,**kw:fixture(end-timedelta(days=13),end,NOW))
    state={}
    observed=a.verify(state,"id","secret",NOW)
    today=NOW.astimezone(power.ROME).date()
    services={"OAuth":{"status":"OK","oauth":"OK"}}
    for service in ("Actual Generation","Total Load","Load Forecast","Wind Production Forecast"):
        n=len(power.SOURCES) if service=="Actual Generation" else 1
        day=end if service in ("Actual Generation","Total Load") else today
        services[service]={"status":"HTTP 200","oauth":"OK",
                           "coverage":{"day":str(day),"valid":n,"expected":n}}
    state["terna_all_probe_v1"]={"checked_at":NOW.isoformat(),"services":services}
    report=a.acceptance_summary(state,NOW)
    assert report["all_selected_gates_passed"]
    assert not report["operational_certification"]
    services["Wind Production Forecast"]["coverage"]["valid"]=0
    report=a.acceptance_summary(state,NOW)
    assert report["services"][-1]["access_verified"] and not report["services"][-1]["coverage_verified"]
    assert not report["all_selected_gates_passed"]
    services["Wind Production Forecast"]["coverage"]["valid"]=1
    observed["schema_version"]=1
    assert not a.acceptance_summary(state,NOW)["gates"]["observed_14_days"]
    observed["schema_version"]=2
    assert not a.acceptance_summary(state,NOW+timedelta(days=1))["all_selected_gates_passed"]
    assert not a.acceptance_summary({},NOW)["all_selected_gates_passed"]
