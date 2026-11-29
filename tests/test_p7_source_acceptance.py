from copy import deepcopy
from datetime import datetime,timezone,timedelta
import pytest
from gasops_app.italian_network import load_network_assets
from gasops_app.system_status import build_status,StatusPolicy
from gasops_app.operational_snapshot import freeze,state_export
from gasops_app.gas_calendar import closed_gas_day
from scripts.p7_source_acceptance import audit,compare
import json

NOW=datetime(2026,11,29,12,tzinfo=timezone.utc)

def fixture():
    day=closed_gas_day(NOW)
    policy=StatusPolicy()
    s=json.loads(state_export(freeze(build_status(load_network_assets(),(),{},NOW,gas_day=day,policy=policy),
                                    NOW,"live_cache",policy)))
    p={**deepcopy(s["operational_priorities"]),"snapshot_id":s["snapshot_id"],"snapshot_scope":"live_cache"}
    return s,p

def test_empty_live_cache_pair_is_integral_not_certified():
    s,p=fixture();r=audit(s,p,NOW)
    assert r["pair_integrity_passed"] and not r["operational_certification"]
    assert r["qualification_schema"]==1 and r["current_qualification_contract_checked"] is True
    assert r["all_selected_markers_present"] and r["balance"]["qualified"]==0
    assert r["programmed_actual"]["preliminary"]=={"Nomination":0,"Renomination":0}

@pytest.mark.parametrize("kind",["identity","priority","balance","future","event","score","preliminary","revision"])
def test_corrupt_pair_fails(kind):
    s,p=fixture()
    if kind=="identity":p["snapshot_id"]="b"*64
    elif kind=="priority":p["signals"]+=1
    elif kind=="balance":s["balance_diagnostics"]["qualified"]=9
    elif kind=="future":s["components"][0]["measure"]["retrieved_at"]=(NOW+timedelta(seconds=1)).isoformat()
    elif kind=="event":s["event_monitoring"]["active_event_count"]=0
    elif kind=="score":s["early_warning"]["rows"][0]["score"]="0"
    elif kind=="preliminary":s["programmed_actual"]["preliminary_counts"]["Nomination"]=1
    elif kind=="revision":s["revision_reconciliation"]["compared"]=1
    with pytest.raises(ValueError):audit(s,p,NOW)

def test_old_schema_is_not_latest_evidence():
    s,p=fixture();prog=s["programmed_actual"]
    prog["version"]=1;prog.pop("preliminary_counts")
    s["event_monitoring"].pop("entsog_target_day")
    r=audit(s,p,NOW)
    assert r["programmed_actual"]["preliminary"] is None and not r["all_selected_markers_present"]

def test_comparison_requires_same_day_later_capture():
    s,p=fixture();a=audit(s,p,NOW);b=deepcopy(a)
    b["captured_at"]=(NOW+timedelta(minutes=1)).isoformat()
    assert compare(a,b)["balance"]["delta"]==0
    b["gas_day"]="2026-11-25"
    with pytest.raises(ValueError):compare(a,b)


@pytest.mark.parametrize("defect",["indicator","schema","policy","cross_delta","cross_count","triage","balance_reason"])
def test_versioned_export_audit_rejects_inconsistent_evidence(defect):
    s,p=fixture()
    if defect=="indicator":s["indicator_qualifications"]["entry"]["qualified"]=True
    elif defect=="schema":s["qualification_schema"]=2
    elif defect=="policy":s["snapshot_policy_id"]=None
    elif defect=="cross_delta":s["cross_source_reconciliation"]["rows"][0]["delta"]="0"
    elif defect=="cross_count":s["cross_source_reconciliation"]["counts"]["agreement"]=1
    elif defect=="triage":
        s["operational_priorities"]["missing_evidence"]["unknown_comparisons"]+=1
        p["missing_evidence"]=deepcopy(s["operational_priorities"]["missing_evidence"])
    elif defect=="balance_reason":s["balance_diagnostics"]["components"][0]["reason_codes"]=[]
    with pytest.raises(ValueError):audit(s,p,NOW)


def test_legacy_pair_not_claimed_current_and_no_cross_contract_balance_delta():
    s,p=fixture()
    current=audit(s,p,NOW)
    s.pop("qualification_schema")
    legacy=audit(s,p,NOW)
    assert legacy["pair_integrity_passed"] and not legacy["current_qualification_contract_checked"]
    current["captured_at"]=(NOW+timedelta(minutes=1)).isoformat()
    result=compare(legacy,current)
    assert result["balance"]["delta"] is None
    assert result["balance"]["reason"]=="qualification_schema_changed"
