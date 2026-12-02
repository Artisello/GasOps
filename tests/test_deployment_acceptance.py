from copy import deepcopy
from datetime import datetime,timedelta,timezone
import json
import pytest
from gasops_app.italian_network import load_network_assets
from gasops_app.gas_calendar import closed_gas_day
from gasops_app.system_status import build_status,StatusPolicy
from gasops_app.operational_snapshot import freeze,digest
from gasops_app.deployment_acceptance import capture,export
from scripts.deployment_acceptance import audit

NOW=datetime(2026,12,1,12,tzinfo=timezone.utc)
DAY=closed_gas_day(NOW)


def fixture():
    network=load_network_assets()
    policy=StatusPolicy()
    status=freeze(build_status(network,(),{},NOW,gas_day=DAY,policy=policy),NOW,"live_cache",policy)
    context={"first":DAY-timedelta(days=13),"last":DAY,"snapshots":()}
    return json.loads(export(capture(status,context,network,{},None,NOW)))


def test_empty_cache_can_pass_integrity_but_not_coverage():
    payload=fixture()
    result=audit(payload,NOW)
    assert result["capture_integrity_passed"]
    assert result["entsog_cache"]=={"projected":0,"expected":224,"full_14_day_numeric_grid":False,
                                   "journal_observed_not_projected":0}
    assert not result["operational_certification"]
    assert not result["piombino"]["response_available"]
    snapshot=payload["acceptance"]["snapshot"]
    for artifact in (payload["cache_audit"],payload["piombino"]):
        assert all(artifact[k]==snapshot[k] for k in ("snapshot_id","captured_at","snapshot_scope"))


@pytest.mark.parametrize("defect",["digest","timestamp","denominator","point","day","journal","certification","snapshot"])
def test_inconsistent_capture_rejected(defect):
    payload=fixture()
    cache=payload["cache_audit"]
    if defect=="digest":payload["scope"]="altered"
    elif defect=="timestamp":cache["checked_at"]=(NOW-timedelta(seconds=1)).isoformat()
    elif defect=="denominator":cache["expected"]-=1
    elif defect=="point":cache["points"][0]["point_direction"]=cache["points"][1]["point_direction"]
    elif defect=="day":cache["points"][0]["projected_days"]=[str(DAY+timedelta(days=1))]
    elif defect=="journal":cache["points"][0]["journal_observed_not_projected"]=[str(DAY)]
    elif defect=="certification":payload["operational_certification"]=True
    elif defect=="snapshot":cache["snapshot_id"]="other-capture"
    if defect!="digest":payload["capture_digest"]=digest({k:v for k,v in payload.items() if k!="capture_digest"})
    with pytest.raises(ValueError):audit(payload,NOW)


def test_legacy_capture_without_artifact_ids_remains_compatible():
    payload=fixture()
    for artifact in (payload["cache_audit"],payload["piombino"]):
        for key in ("snapshot_id","captured_at","snapshot_scope"):
            artifact.pop(key)
    payload["capture_digest"]=digest({k:v for k,v in payload.items() if k!="capture_digest"})
    assert audit(payload,NOW)["capture_integrity_passed"]


def test_full_numeric_grid_does_not_promote_qualification():
    payload=fixture()
    cache=payload["cache_audit"]
    for row in cache["points"]:
        row["projected_days"]=row["missing_projected_days"]
        row["missing_projected_days"]=[]
    cache["projected"]=224
    payload["capture_digest"]=digest({k:v for k,v in payload.items() if k!="capture_digest"})
    result=audit(payload,NOW)
    assert result["entsog_cache"]["full_14_day_numeric_grid"]
    assert result["balance"]["qualified"]==0 and not result["operational_certification"]
