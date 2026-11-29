from datetime import datetime,timezone,timedelta
from types import SimpleNamespace
from dataclasses import replace
import json
from gasops_app.operational_priorities import build
from gasops_app.gas_calendar import closed_gas_day
from gasops_app.system_status import build_status,StatusPolicy,Attention
from gasops_app.italian_network import load_network_assets
from gasops_app.operational_snapshot import freeze,state_export
from gasops_app.operational_reporting import project,priorities,KEY

NOW=datetime(2026,11,29,12,tzinfo=timezone.utc)
DAY=closed_gas_day(NOW)

def fixture(**kw):
    d=dict(gas_day=DAY,attention=(),balance_diagnostics={},event_monitoring={},
           early_warning={},programmed_actual={},revision_reconciliation={})
    d.update(kw)
    return SimpleNamespace(**d)

def program(basis="Nomination"):
    return {"state":"high","infrastructure_id":"p","direction":"entry","label":"Point",
            "basis":basis,"delta_pct":"-30","point_direction":"p-entry"}

def revision():
    return {"state":"conflict","infrastructure_id":"p","direction":"entry","label":"Point",
            "indicator":"Physical Flow","reason":"stesso_timestamp_dati_diversi","point_direction":"p-entry"}

def test_same_point_groups_distinct_evidence_and_conflict_first():
    s=fixture(programmed_actual={"rows":[program(),program(),program("Renomination")]},
              revision_reconciliation={"rows":[revision()]})
    r=build(s,NOW)
    g=r["rows"][0]
    assert g["id"]=="point:p:entry" and g["rank"]==0
    assert g["signal_count"]==3 and g["categories"]==["revision","screening"]
    assert g["signals"][0]["ref"].startswith("revision:")
    assert not r["coverage_complete"]
    json.dumps(r,allow_nan=False)

def test_direction_kept_separate():
    s=fixture(programmed_actual={"rows":[program(),{**program(),"direction":"exit","point_direction":"p-exit"}]})
    assert len([g for g in build(s,NOW)["rows"] if g["id"].startswith("point:")])==2

def test_missing_components_group_by_source_and_structural_separate():
    def row(id,src,reason):
        return {"id":id,"label":id,"state":"missing","source_id":src,"primary_reason":reason,
                "diagnosis":"N/D","next_check":"Verify"}
    s=fixture(balance_diagnostics={"components":[row("a","GIE:AGSI+:IT","no_value"),row("b","GIE:AGSI+:IT","no_value"),
        row("production","MASE:daily","authorized_daily_source_missing"),row("linepack","SNAM:physical-linepack","physical_boundary_stocks_missing")]})
    groups={g["id"]:g for g in build(s,NOW)["rows"]}
    assert groups["source:GIE:AGSI+:IT"]["signal_count"]==2
    assert groups["structural"]["signal_count"]==2 and groups["structural"]["rank"]==4

def test_unknown_screening_not_anomaly_and_calendar_not_backdated():
    s=fixture(gas_day=DAY-timedelta(days=1),early_warning={"rows":[{"state":"unknown"}]},
              programmed_actual={"rows":[{"state":"unknown"}]},revision_reconciliation={"rows":[{"state":"unknown"}]})
    assert build(s,NOW)["rows"]==[]

def test_calendar_only_upcoming_operator_not_consultation():
    rows=build(fixture(),NOW)["rows"]
    assert len(rows)==1 and rows[0]["signals"][0]["period"]=="2026-12-15"
    assert rows[0]["signals"][0]["review_required"] is False
    later=datetime(2026,12,15,12,tzinfo=timezone.utc)
    r=build(fixture(gas_day=closed_gas_day(later)),later)["rows"][0]
    assert r["rank"]==0 and r["signals"][0]["review_required"]

def test_frozen_priority_projection_shared_and_archive_excluded():
    p=StatusPolicy();n=load_network_assets()
    status=build_status(n,(),{},NOW,gas_day=DAY,policy=p)
    before=build_status(n,(),{},NOW,gas_day=DAY-timedelta(days=1),policy=p)
    live=freeze(status,NOW,"live_cache",p)
    data=json.loads(state_export(live))
    assert data["operational_priorities"]==live.operational_priorities
    report=project(live,before,NOW)
    assert report["operational_priorities"]==data["operational_priorities"]
    missing=report["operational_priorities"]["missing_evidence"]
    assert missing["unknown_comparisons"]>0 and missing["actionable_groups"]>0
    assert all(g["id"].startswith("evidence:") for g in missing["rows"])
    run=SimpleNamespace(assumptions={KEY:report},findings=[],results={})
    assert len(priorities(run))==3
    assert freeze(status,NOW,"bundled_archive",p).operational_priorities=={}
