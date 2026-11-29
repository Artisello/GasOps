from datetime import datetime,timezone,timedelta
import json
import pytest
from scripts.p4_acceptance import audit_snapshot,read_snapshot,BALANCE_IDS

NOW=datetime(2026,11,29,12,tzinfo=timezone.utc)
SHA="a"*40


def fixture():
    rows=[{"id":key,"state":"qualified" if i==0 else "missing"} for i,key in enumerate(sorted(BALANCE_IDS))]
    return {"gas_day":"2026-11-28","source_coverage":{"valid":1,"expected":9},
            "event_coverage":{"valid":11,"expected":16},"reconcilable":False,
            "balance_diagnostics":{"available":1,"qualified":1,"expected":9,"components":rows},
            "source_health":[{"source":"Terna · fabbisogno","valid":14,"expected":14,
                              "acquired":NOW.isoformat(),"status":"Copertura verificata","note":"PRIVATE_FIXTURE"}]}


def test_snapshot_report_distinguishes_evidence_from_certification():
    result=audit_snapshot(fixture(),SHA,NOW,NOW)
    assert result["gates"]["latest_closed_gas_day"]
    assert not result["gates"]["reported_balance_components_complete"]
    assert not result["gates"]["reported_selected_sources_complete"]
    assert result["sources"]["Terna · fabbisogno"]["status"]=="reported_complete"
    assert result["sources"]["Terna · generazione termica"]["status"]=="not_evidenced"
    assert result["jarvis"]["status"]=="blocked"
    assert not result["operational_certification"] and not result["independent_live_verification"]
    assert "PRIVATE_FIXTURE" not in json.dumps(result)


@pytest.mark.parametrize("defect",["wrong_count","duplicate_component","future_source","duplicate_source","reconciliation","bad_sha","future_capture"])
def test_snapshot_rejects_incoherent_evidence(defect):
    data=fixture();sha=SHA;capture=NOW
    if defect=="wrong_count":data["balance_diagnostics"]["qualified"]=9
    elif defect=="duplicate_component":data["balance_diagnostics"]["components"][0]=data["balance_diagnostics"]["components"][1]
    elif defect=="future_source":data["source_health"][0]["acquired"]=(NOW+timedelta(seconds=1)).isoformat()
    elif defect=="duplicate_source":data["source_health"]*=2
    elif defect=="reconciliation":data["reconcilable"]=True
    elif defect=="bad_sha":sha="main"
    elif defect=="future_capture":capture=NOW+timedelta(seconds=1)
    with pytest.raises(ValueError):audit_snapshot(data,sha,capture,NOW)


def test_old_capture_is_not_current():
    result=audit_snapshot(fixture(),SHA,NOW,NOW+timedelta(days=2))
    assert not result["gates"]["recent_capture"]


def test_snapshot_size_and_hash(tmp_path):
    from hashlib import sha256
    path=tmp_path/"status.json"
    raw=json.dumps(fixture()).encode()
    path.write_bytes(raw)
    assert read_snapshot(path)==(fixture(),sha256(raw).hexdigest())
