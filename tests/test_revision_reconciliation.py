from datetime import date,timedelta
from decimal import Decimal as D
from dataclasses import replace
from types import SimpleNamespace
import json
import pytest
from gasops_app.gas_calendar import gas_day_bounds
from gasops_app.italian_network import Observation,load_network_assets,verified_bindings
from gasops_app.revision_reconciliation import reconcile
from gasops_app.system_status import build_status,StatusPolicy
from gasops_app.operational_snapshot import freeze,state_export

DAY=date(2026,11,27)
START,STOP=gas_day_bounds(DAY)
NOW=STOP+timedelta(hours=5)

@pytest.fixture(scope="module")
def network():return load_network_assets()

def binding(n):return verified_bindings(n)[0]

def obs(b,value,*,edition=1,status="Provisional",indicator="Physical Flow"):
    return Observation(b.infrastructure_id,b.point_direction,indicator,D(str(value)),"GWh/d",START,STOP,DAY,
                       STOP+timedelta(hours=edition+1),(STOP+timedelta(hours=edition)).isoformat(),
                       "ENTSOG","https://transparency.entsog.eu/","fixture-"+str(edition),"valid",status)

def copy(b,rows,edition=1,**kw):
    d=dict(point_direction=b.point_direction,records=tuple(rows),acquired=STOP+timedelta(hours=edition+1),
           first=DAY,last=DAY,partial=False,failed=False)
    d.update(kw)
    return SimpleNamespace(**d)

def select(data,b,indicator="Physical Flow"):
    return next(r for r in data["rows"] if r["point_direction"]==b.point_direction and r["indicator"]==indicator)

def evaluate(n,b,old,new,**kw):
    return select(reconcile(n,[copy(b,old),copy(b,new,2,**kw)],DAY,NOW),b)

def test_value_revision_is_signed_and_dated(network):
    b=binding(network)
    r=evaluate(network,b,[obs(b,100)],[obs(b,90,edition=2,status="Confirmed")])
    assert r["state"]=="value_changed" and r["basis"]=="retained_copies"
    assert D(r["delta_gwh_d"])==-10 and D(r["delta_pct"])==-10
    assert r["before"]["status"]=="provisional" and r["after"]["status"]=="confirmed"

def test_status_only_and_republication(network):
    b=binding(network);a=obs(b,100)
    assert evaluate(network,b,[a],[obs(b,100,edition=2,status="Confirmed")])["state"]=="status_changed"
    assert evaluate(network,b,[a],[obs(b,100,edition=2)])["state"]=="republished"
    # The same publication was actually observed at a later acquisition.
    z=replace(a,retrieved_at=STOP+timedelta(hours=3))
    assert evaluate(network,b,[a],[z])["state"]=="unchanged"
    assert evaluate(network,b,[a],[a])["state"]=="unknown"

def test_missing_and_new_not_zero(network):
    b=binding(network);a=obs(b,100)
    r=evaluate(network,b,[a],[])
    assert r["state"]=="missing" and r["after"] is None and r["delta_gwh_d"] is None
    r=evaluate(network,b,[],[obs(b,100,edition=2)])
    assert r["state"]=="new" and r["before"] is None and r["delta_gwh_d"] is None

@pytest.mark.parametrize("flag",["partial","failed"])
def test_failed_or_partial_not_disappearance(network,flag):
    b=binding(network)
    r=evaluate(network,b,[obs(b,100)],[],**{flag:True})
    assert r["state"]=="unknown" and r["reason"]=="copia_parziale_o_fallita"

def test_same_timestamp_conflict_and_regression(network):
    b=binding(network);a=obs(b,100)
    z=replace(a,retrieved_at=STOP+timedelta(hours=3))
    assert evaluate(network,b,[a],[replace(z,value=D(90))])["state"]=="conflict"
    r=evaluate(network,b,[replace(a,observed_at=(STOP+timedelta(hours=2)).isoformat())],[z])
    assert r["state"]=="conflict" and r["delta_gwh_d"] is None

def test_tied_conflicting_copies_not_ordered(network):
    b=binding(network);a=obs(b,100)
    r=select(reconcile(network,[copy(b,[a]),copy(b,[replace(a,value=D(90))])],DAY,NOW),b)
    assert r["state"]=="unknown" and r["reason"]=="edizione_ambigua"

def test_single_copy_explicit_revision_history(network):
    b=binding(network);a=obs(b,100);z=obs(b,130,edition=2,status="Confirmed")
    def rev(o):
        return {"value":str(o.value),"observed_at":o.observed_at,"source_id":o.source_id,
                "publication_status":o.publication_status,"quality_status":"valid",
                "source_period_from":START.isoformat(),"source_period_to":STOP.isoformat()}
    z=replace(z,revisions=(rev(a),rev(z)))
    r=select(reconcile(network,[copy(b,[z],2)],DAY,NOW),b)
    assert r["basis"]=="source_revisions" and r["state"]=="value_changed"
    assert r["before"]["acquired"] is None and r["before"]["documented_in_acquisition"]
    assert D(r["delta_gwh_d"])==30

def test_single_copy_without_revisions_not_unchanged(network):
    b=binding(network)
    r=select(reconcile(network,[copy(b,[obs(b,100)])],DAY,NOW),b)
    assert r["state"]=="unknown" and r["reason"]=="seconda_edizione_mancante"

def test_unqualified_conflict_withheld(network):
    b=binding(network);a=obs(b,100)
    r=evaluate(network,b,[a],[replace(a,quality_status="conflict",value=None)])
    assert r["state"]=="unknown" and r["delta_gwh_d"] is None

def test_zero_base_and_future_acquisition(network):
    b=binding(network)
    r=evaluate(network,b,[obs(b,0)],[obs(b,10,edition=2)])
    assert r["delta_gwh_d"]=="10" and r["delta_pct"] is None
    r=select(reconcile(network,[copy(b,[obs(b,100)]),copy(b,[obs(b,130,edition=2)],2,acquired=NOW+timedelta(seconds=1))],DAY,NOW),b)
    assert r["state"]=="unknown" and r["retained_acquisitions"]==1

def test_frozen_export_and_archive(network):
    b=binding(network);p=StatusPolicy()
    status=build_status(network,[copy(b,[obs(b,100)]),copy(b,[obs(b,130,edition=2)],2)],{},NOW,gas_day=DAY,policy=p)
    live=freeze(status,NOW,"live_cache",p)
    r=select(json.loads(state_export(live))["revision_reconciliation"],b)
    assert r["state"]=="value_changed" and D(r["delta_gwh_d"])==30
    assert freeze(status,NOW,"bundled_archive",p).revision_reconciliation=={}


def test_revision_uses_local_indicator_scope_without_certifying_missing(network):
    b=binding(network)
    bad=replace(obs(b,20,indicator="Nomination"),quality_status="conflict")
    old=[obs(b,100),bad];new=[obs(b,110,edition=2),bad]
    opts={"partial":True,"partial_reasons":("conflicting_record",)}
    r=select(reconcile(network,[copy(b,old,**opts),copy(b,new,2,**opts)],DAY,NOW),b)
    assert r["state"]=="value_changed" and D(r["delta_gwh_d"])==10
    r=select(reconcile(network,[copy(b,old,**opts),copy(b,[bad],2,**opts)],DAY,NOW),b)
    assert r["state"]=="unknown" and r["delta_gwh_d"] is None


def test_older_conflict_remains_visible_after_unchanged_latest_pair(network):
    b=binding(network)
    a=obs(b,100)
    z=replace(a,value=D(90),retrieved_at=STOP+timedelta(hours=3))
    same=replace(z,retrieved_at=STOP+timedelta(hours=4))
    copies=[copy(b,[a]),copy(b,[z],2),copy(b,[same],3)]
    result=reconcile(network,copies,DAY,NOW)
    row=select(result,b)
    assert row["state"]=="unchanged"
    assert row["lineage"]["older_conflicts"]==1
    assert result["lineage_summary"]["older_conflict_rows"]==1
    assert [t["state"] for t in row["lineage"]["transitions"]]==["conflict","unchanged"]
    status=build_status(network,copies,{},NOW,gas_day=DAY)
    frozen=freeze(status,NOW,"live_cache",StatusPolicy())
    signals=[s for g in frozen.operational_priorities["rows"] for s in g["signals"]]
    assert any(s["ref"]=="revision-lineage:"+b.point_direction+":Physical Flow" for s in signals)


def test_return_to_original_value_does_not_hide_intermediate_change(network):
    b=binding(network)
    copies=[copy(b,[obs(b,v,edition=i)],i) for i,v in enumerate((100,130,100),1)]
    row=select(reconcile(network,copies,DAY,NOW),b)
    assert row["delta_gwh_d"]=="-30"
    assert row["absolute_gwh_d"]=="30"
    assert row["materiality"]=="not_assessed"
    lineage=row["lineage"]
    assert lineage["older_changes"]==1
    assert [D(t["delta_gwh_d"]) for t in lineage["transitions"]]==[D(30),D(-30)]
    ids=[e["evidence_id"] for e in lineage["acquisitions"]]
    assert len(set(ids))==3 and all(len(x)==64 for x in ids)
    assert lineage["transitions"][0]["after_id"]==lineage["transitions"][1]["before_id"]
    assert select(reconcile(network,list(reversed(copies)),DAY,NOW),b)==row


def test_unqualified_middle_edition_never_bridged(network):
    b=binding(network)
    copies=[copy(b,[obs(b,100)]),copy(b,[obs(b,120,edition=2)],2,failed=True),
            copy(b,[obs(b,130,edition=3)],3)]
    row=select(reconcile(network,copies,DAY,NOW),b)
    assert row["state"]=="unknown"
    assert [e["state"] for e in row["lineage"]["acquisitions"]]==["documented","unqualified","documented"]
    assert all(t["state"]=="unknown" and t["delta_gwh_d"] is None for t in row["lineage"]["transitions"])


def test_lineage_limit_does_not_claim_complete_history(network):
    b=binding(network)
    copies=[copy(b,[obs(b,i,edition=i)],i) for i in range(1,7)]
    data=reconcile(network,copies,DAY,STOP+timedelta(hours=8))
    row=select(data,b)
    assert row["retained_acquisitions"]==6
    lineage=row["lineage"]
    assert len(lineage["acquisitions"])==4 and len(lineage["transitions"])==3
    assert lineage["truncated"] and not lineage["complete_history"]
    assert not data["complete_revision_history"]


def test_zero_base_revision_has_no_percent_or_materiality(network):
    b=binding(network)
    row=evaluate(network,b,[obs(b,0)],[obs(b,10,edition=2)])
    assert row["absolute_gwh_d"]=="10" and row["absolute_pct"] is None
    assert row["materiality"]=="not_assessed"
