from datetime import datetime,timedelta,timezone
from gasops_app import event_recovery as r
from gasops_app.italian_network import load_network_assets,verified_bindings
from gasops_app.gas_calendar import closed_gas_day,gas_day_bounds
from gasops_app.system_status import build_status

NOW=datetime(2026,11,29,12,tzinfo=timezone.utc)
DAY=closed_gas_day(NOW)

def fixture():
    network=load_network_assets()
    bindings=sorted(verified_bindings(network),key=lambda b:b.point_direction)
    copies={b.point_direction:dict(point_direction=b.point_direction,first=DAY,last=DAY,
             acquired=NOW-timedelta(hours=1),records=(),partial=False,failed=False) for b in bindings}
    return network,bindings,copies

def test_fifteen_complete_copies_only_missing_point_retried():
    n,b,c=fixture()
    missing=b[-1].point_direction
    del c[missing]
    tasks=r.plan(n,{},NOW,day=DAY,copies=c)
    assert [binding.point_direction for _,binding,_ in tasks]==[missing]
    status=build_status(n,(),{},NOW,gas_day=DAY,interruptions=tuple(c.values()))
    assert status.event_coverage.valid==len(b)-1
    gaps=[x for x in status.event_monitoring["entsog_points"] if x["state"]!="complete"]
    assert len(gaps)==1 and gaps[0]["point_direction"]==missing
    assert status.event_monitoring["active_event_count"] is None

def test_missing_cache_despite_recent_success_retries_after_partial_interval():
    n,b,c=fixture()
    point=b[-1].point_direction
    del c[point]
    saved={"event_attempts":{"interruptions:"+point:{"period":str(DAY),"at":(NOW-timedelta(minutes=14)).isoformat(),"outcome":"complete"}}}
    assert not r.plan(n,saved,NOW,day=DAY,copies=c)
    assert len(r.plan(n,saved,NOW+timedelta(minutes=1),day=DAY,copies=c))==1

def test_failure_backoff_and_provider_pause_preserved():
    n,b,c=fixture()
    point=b[-1].point_direction
    saved={"event_attempts":{"interruptions:"+point:{"period":str(DAY),"at":NOW.isoformat(),"outcome":"failed","http_status":403}}}
    assert not r.plan(n,saved,NOW,day=DAY,copies=c)
    row=next(x for x in r.point_diagnostics(n,saved,DAY,NOW,c) if x["point_direction"]==point)
    assert row["state"]=="stale" and row["reasons"]==["refresh_failed"]
    assert row["next_retry_at"]==(NOW+timedelta(hours=6)).isoformat()
    saved["provider_throttle"]={"entsog":NOW.isoformat()}
    assert not r.plan(n,saved,NOW,day=DAY,copies={},force=True)

def test_partial_quantity_and_expired_copies_not_qualified():
    n,b,c=fixture()
    start,stop=gas_day_bounds(DAY)
    c[b[0].point_direction]["records"]=({"value":None,"period_from":start,"period_to":stop},)
    c[b[1].point_direction]["partial"]=True
    c[b[2].point_direction]["acquired"]=NOW-timedelta(hours=13)
    rows=r.point_diagnostics(n,{},DAY,NOW,c)
    assert [x["state"] for x in rows[:3]]==["partial","partial","stale"]
    assert rows[0]["reasons"]==["quantity_missing"]
    assert len(r.plan(n,{},NOW,day=DAY,copies=c))==3

def test_manual_complete_refresh_does_not_displace_missing_point():
    n,b,c=fixture()
    point=b[-1].point_direction
    del c[point]
    tasks=r.plan(n,{},NOW,day=DAY,copies=c,force=True)
    assert len(tasks)<=r.MAX_POINTS and tasks[0][1].point_direction==point
