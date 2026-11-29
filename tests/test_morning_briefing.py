from datetime import datetime,timedelta,timezone,date
from copy import deepcopy
import json
import pytest
from gasops_app.morning_briefing import build,markdown
from gasops_app.gas_calendar import closed_gas_day
from gasops_app.system_status import build_status,StatusPolicy
from gasops_app.italian_network import load_network_assets
from gasops_app.operational_snapshot import freeze
from gasops_app.operational_reporting import project,_comparable

NOW=datetime(2026,11,29,12,tzinfo=timezone.utc)
DAY=closed_gas_day(NOW)

def fixture():
    day=DAY.isoformat()
    return {"snapshot_id":"a"*64,"snapshot_scope":"live_cache","captured_at":NOW.isoformat(),
            "gas_day":day,"source_status":"partial",
            "balance":{"valid":2,"expected":9,"quality":{"qualified":1},"reconcilable":False,"message":"Bilancio non riconciliabile"},
            "indicators":[{"label":"Prelievi SRG","value":100,"unit":"GWh/d","period":day,"source":"ENTSOG",
                           "source_id":"ENTSOG:SRG:sectors","scope":"SRG","status":"observed","freshness":"fresh",
                           "valid":3,"expected":3,"delta_d1":-10,"d1":{"value":110},"evidence_ids":["fixture"]}],
            "events":{"valid":15,"expected":16,"iip_status":"window_unverified"},
            "operational_priorities":{"groups":1,"rows":[{"title":"Copertura","rank":2,"next_check":"Verificare",
                "signals":[{"detail":"15/16","ref":"event-coverage","period":day,"source_id":"ENTSOG"}]}]}}

def test_public_briefing_is_frozen_compact_and_does_not_mutate():
    p=fixture();p["restricted_gme"]={"price":"PRIVATE_SENTINEL"}
    before=deepcopy(p);r=build(p,NOW);text=markdown(r)
    assert r["snapshot_id"]==p["snapshot_id"] and p==before
    assert r["indicators"][0]["delta_d1"]=="-10"
    assert "PRIVATE_SENTINEL" not in text+json.dumps(r,allow_nan=False)
    assert "15/16" in text and "non determinabile" in text and "Bilancio non riconciliabile" in text

@pytest.mark.parametrize("changes",[
    {"snapshot_scope":"bundled_archive"},{"snapshot_id":None},{"gas_day":"2026-01-01"},
    {"captured_at":(NOW+timedelta(seconds=1)).isoformat()},{"captured_at":(NOW-timedelta(minutes=6)).isoformat()}])
def test_invalid_or_historical_snapshot_not_current(changes):
    assert build({**fixture(),**changes},NOW) is None

@pytest.mark.parametrize("changes,label",[
    ({"value":None},"N/D"),({"period":"2026-11-01"},"Periodo precedente"),
    ({"status":"estimated"},"Stima"),({"freshness":"stale"},"Copia da aggiornare"),
    ({"valid":2},"Da verificare")])
def test_unqualified_measure_never_gets_comparison(changes,label):
    p=fixture();p["indicators"][0].update(changes)
    row=build(p,NOW)["indicators"][0]
    assert row["status"]==label and row["delta_d1"] is None

def test_missing_public_data_never_means_no_problems():
    n=load_network_assets();p=StatusPolicy()
    status=freeze(build_status(n,(),{},NOW,gas_day=DAY),NOW,"live_cache",p)
    before=build_status(n,(),{},NOW,gas_day=DAY-timedelta(days=1))
    data=build(project(status,before,NOW),NOW)
    assert data["balance"]["available"]==0 and not data["balance"]["reconcilable"]
    assert all(r["value"] is None for r in data["indicators"])
    assert data["events"]["active_event_count"] is None
    assert data["priorities"]

def test_dst_rate_comparison_not_stock_comparison():
    day=date(2026,10,24)
    row={"value":10,"period":day.isoformat(),"source_id":"fixture","scope":"IT","unit":"GWh/d",
         "expected":1,"valid":1,"status":"observed","freshness":"fresh"}
    prev={**row,"period":(day-timedelta(days=1)).isoformat()}
    assert not _comparable(row,prev,day)
    assert _comparable({**row,"unit":"TWh"},{**prev,"unit":"TWh"},day)
