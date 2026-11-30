from copy import deepcopy
from datetime import datetime,timedelta,timezone
import json
import pytest
from gasops_app.italian_network import load_network_assets
from gasops_app.system_status import build_status,StatusPolicy
from gasops_app.operational_snapshot import freeze,state_export
from gasops_app.gas_calendar import closed_gas_day
from scripts.p0_recovery_audit import review,source_rows

NOW=datetime(2026,11,30,12,tzinfo=timezone.utc)

def fixture(at):
    policy=StatusPolicy()
    s=json.loads(state_export(freeze(build_status(load_network_assets(),(),{},at,gas_day=closed_gas_day(at),policy=policy),
                                    at,"live_cache",policy)))
    p={**deepcopy(s["operational_priorities"]),"snapshot_id":s["snapshot_id"],"snapshot_scope":"live_cache"}
    return s,p

def row(s,name):
    return next(r for r in s["source_health"] if r["source"]==name)

def test_new_attempt_is_not_recovered_data():
    s,p=fixture(NOW);at=NOW+timedelta(minutes=30)
    t,q=fixture(at)
    r=row(t,"Eurostat · consumo")
    r.update(attempt=at.isoformat(),attempt_outcome="failed",attempt_basis="monthly_background")
    out=review(s,t,p,q,at)
    x=next(x for x in out["sources"] if x["source"]=="Eurostat · consumo")
    assert x["evidence"]=="new_attempt_only" and not x["observations_recovered"]
    assert out["current_counts"]["unavailable"]>=1
    assert not out["deployment_attested"] and not out["operational_certification"]

def test_new_acquisition_requires_actual_observations_and_matching_scope():
    s,p=fixture(NOW);at=NOW+timedelta(minutes=30)
    t,q=fixture(at)
    r=row(t,"ARERA · CMEM,m")
    r.update(valid=6,expected=6,status="Copertura verificata",acquired=at.isoformat(),latest="2026-10-01")
    out=review(s,t,p,q,at)
    x=next(x for x in out["sources"] if x["source"]=="ARERA · CMEM,m")
    assert x["evidence"]=="new_acquisition" and x["observations_recovered"]
    assert out["current_counts"]["verified_coverage"]==1
    r["scope"]="Other"
    x=next(x for x in review(s,t,p,q,at)["sources"] if x["source"]=="ARERA · CMEM,m")
    assert x["coverage_count_delta"] is None and not x["observations_recovered"]

def test_unsupported_coverage_and_future_attempt_rejected():
    s,_=fixture(NOW)
    r=row(s,"Eurostat · consumo")
    r.update(status="Copertura verificata")
    with pytest.raises(ValueError):source_rows(s)
    r.update(status="Non disponibile nel periodo",attempt=(NOW+timedelta(minutes=1)).isoformat())
    with pytest.raises(ValueError):source_rows(s)

def test_duplicate_or_missing_core_series_rejected():
    s,_=fixture(NOW)
    r=row(s,"Eurostat · consumo")
    s["source_health"].append(deepcopy(r))
    with pytest.raises(ValueError):source_rows(s)
    s["source_health"]=[x for x in s["source_health"] if x["source"]!="Eurostat · consumo"]
    with pytest.raises(ValueError):source_rows(s)
