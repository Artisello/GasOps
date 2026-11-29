from datetime import date,timedelta
from dataclasses import replace
from decimal import Decimal
from gasops_app.gas_calendar import gas_day_bounds
from gasops_app.italian_network import Observation,load_network_assets,verified_bindings
from gasops_app.italian_network_sources import Snapshot
from gasops_app.revision_history import retain,previous
from gasops_app.store import Store
from gasops_app.system_status import build_status

DAY=date(2026,11,26)
START,STOP=gas_day_bounds(DAY)
NOW=STOP+timedelta(hours=5)

def fixture():
    n=load_network_assets();b=verified_bindings(n)[0]
    def make(hours,value,status="Provisional"):
        at=STOP+timedelta(hours=hours)
        o=Observation(b.infrastructure_id,b.point_direction,"Physical Flow",Decimal(value),"GWh/d",
                      START,STOP,DAY,at,(at-timedelta(minutes=1)).isoformat(),
                      "ENTSOG","https://transparency.entsog.eu/","fixture","valid",status)
        return Snapshot(b.point_direction,(o,),DAY,DAY,at)
    return n,b,make

def test_persistent_reopen_revision_only(tmp_path):
    n,b,make=fixture();store=Store(tmp_path/"s.db")
    a=make(1,100);z=make(3,110,"Confirmed")
    assert retain(store,a) and retain(store,a) and retain(store,z)
    store=Store(store.path)
    with store.read_snapshot() as view:
        copies,diag=previous(view,n,(z,),DAY,NOW)
    assert copies==(a,) and diag["copies"]==1
    state={"entsog_revision_history":copies,"entsog_revision_history_diagnostics":diag}
    status=build_status(n,(z,),state,NOW,gas_day=DAY)
    row=next(r for r in status.revision_reconciliation["rows"] if r["point_direction"]==b.point_direction and r["indicator"]=="Physical Flow")
    assert row["state"]=="value_changed" and Decimal(row["delta_gwh_d"])==10
    assert row["before"]["acquired"]==a.acquired.isoformat()
    without=build_status(n,(z,),{},NOW,gas_day=DAY)
    assert status.components==without.components and status.programmed_actual==without.programmed_actual
    assert previous(store,n,(),DAY,NOW)[0]==()

def test_no_failed_cached_or_inconsistent_vintage(tmp_path):
    _,_,make=fixture();store=Store(tmp_path/"s.db");a=make(1,100)
    for s in (replace(a,cached=True),replace(a,failed=True),replace(a,partial=True),
              replace(a,acquired=a.acquired+timedelta(minutes=1))):
        assert not retain(store,s)
    assert store.retained_entsog_editions(a.point_direction,DAY,NOW)==[]

def test_retention_and_tied_conflicts(tmp_path):
    n,b,make=fixture();store=Store(tmp_path/"s.db")
    for h in range(1,7):assert retain(store,make(h,h))
    assert retain(store,make(6,999))
    rows=store.retained_entsog_editions(b.point_direction,DAY,STOP+timedelta(hours=7))
    assert len(rows)==3 and len({r[2] for r in rows})==2
    assert len(store.retained_entsog_editions(b.point_direction,DAY,STOP+timedelta(hours=3)))==0
    z=make(7,7)
    copies,diag=previous(store,n,(z,),DAY,STOP+timedelta(hours=8))
    assert diag["copies"]==3
    status=build_status(n,(z,),{"entsog_revision_history":copies},STOP+timedelta(hours=8),gas_day=DAY)
    row=next(r for r in status.revision_reconciliation["rows"] if r["point_direction"]==b.point_direction and r["indicator"]=="Physical Flow")
    assert row["state"]=="unknown" and row["reason"]=="edizione_ambigua"

def test_read_budget_never_splits_tied_group(tmp_path):
    _,b,make=fixture();store=Store(tmp_path/"s.db")
    assert retain(store,make(1,100)) and retain(store,make(1,101))
    rows=store.retained_entsog_editions(b.point_direction,DAY,NOW)
    assert len(rows)==2
    assert not store.retained_entsog_editions(b.point_direction,DAY,NOW,max_bytes=len(rows[0][4].encode("utf-8")))
