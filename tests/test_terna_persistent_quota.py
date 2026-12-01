from datetime import date, datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
import sqlite3

import pytest

from gasops_app import terna_manager as manager, terna_cache as cache, terna_power as power
from gasops_app.terna_quota import QuotaLedger
from gasops_app.public_data import SourceUnavailable

NOW=datetime(2026,11,30,10,tzinfo=timezone.utc)
DAY=date(2026,11,28)


class Clock:
    def __init__(self):
        self.now=100000.0
    def __call__(self):
        return self.now
    def pause(self,seconds):
        self.now+=seconds


def make_manager(path,clock,limit=3):
    return manager.TernaManager(clock=clock,pause=clock.pause,limit=limit,
        ledger=QuotaLedger(path,clock=clock,pause=clock.pause))


def test_budget_survives_restart_and_counts_failed_requests(tmp_path):
    clock=Clock()
    path=tmp_path/"quota.sqlite3"
    one=make_manager(path,clock)
    with one.request():
        pass
    with pytest.raises(RuntimeError):
        with one.request():
            raise RuntimeError("transport failure")
    two=make_manager(path,clock)
    assert two.status()["used"]==2
    with two.request():
        pass
    with pytest.raises(SourceUnavailable):
        with one.request():
            pytest.fail("quota bypass")
    clock.now+=86400
    assert two.status()["used"]==0


def test_committed_reservation_survives_interrupted_exchange(tmp_path):
    clock=Clock()
    path=tmp_path/"quota.sqlite3"
    ledger=QuotaLedger(path,clock=clock,pause=clock.pause)
    with ledger.transport_lock():
        ledger.reserve(1,1.1)
    restored=make_manager(path,clock,limit=1)
    assert restored.status()["used"]==1
    with pytest.raises(SourceUnavailable):
        with restored.request():
            pytest.fail("reservation lost")


def test_cross_manager_spacing_and_cooldown(tmp_path):
    clock=Clock()
    path=tmp_path/"quota.sqlite3"
    managers=[make_manager(path,clock,limit=6) for _ in range(2)]
    starts=[]
    def exchange(i):
        with managers[i%2].request():
            starts.append(clock())
            clock.now+=0.2
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(exchange,range(4)))
    assert all(b-a>=1.3-1e-8 for a,b in zip(starts,starts[1:]))
    with managers[0].request():
        managers[0].observe(429,retry_after="120")
    assert managers[1].status()["cooldown_seconds"]==120
    with pytest.raises(SourceUnavailable):
        with managers[1].request():
            pytest.fail("cross-process cooldown bypass")


def test_storage_failure_is_fail_closed(tmp_path):
    clock=Clock()
    path=tmp_path/"not_a_database.sqlite3"
    path.write_text("invalid SQLite file")
    instance=make_manager(path,clock)
    with pytest.raises(SourceUnavailable):
        with instance.request():
            pytest.fail("request issued without persistent reservation")


def observation(first,last,now):
    rows=[]
    for i in range((last-first).days+1):
        day=first+timedelta(days=i)
        for metric in (*power.SOURCES,"load"):
            slots=power.expected_slot_counts(day,metric)[-1]
            rows.append({"gas_day":str(day),"metric":metric,"gwh":10.0,
                         "valid_slots":slots,"expected_slots":slots,
                         **({"quantity_basis":power.GENERATION_BASIS_V1} if metric in power.SOURCES and slots>25 else {})})
    return {"first":first,"last":last,"acquired":now.isoformat(),"rows":rows,
            "warning":None,"service_diagnostics":{
                s:{"outcome":"acquired","http_status":200}
                for s in ("Actual Generation","Total Load")}}


def test_cache_exact_scope_and_immutable_acquisition(monkeypatch):
    monkeypatch.setattr(cache,"enabled",lambda:True)
    clock=Clock()
    instance=cache.ObservedCache(clock)
    calls=[]
    def load(client,secret,first,last,*,now):
        calls.append((client,first,last))
        return observation(first,last,now)
    result,queried=instance.acquire(load,"id","secret",DAY,DAY,now=NOW)
    assert queried
    result["rows"][0]["gwh"]=999
    clock.now+=30
    result,queried=instance.acquire(load,"id","secret",DAY,DAY,now=NOW+timedelta(seconds=30))
    assert not queried
    assert result["rows"][0]["gwh"]==10.0
    assert result["acquired"]==NOW.isoformat()
    assert len(calls)==1
    assert instance.acquire(load,"id","different",DAY,DAY,now=NOW)[1]
    assert instance.acquire(load,"id","secret",DAY-timedelta(days=1),DAY,now=NOW)[1]
    assert instance.acquire(load,"id","secret",DAY,DAY,now=NOW,reuse=False)[1]
    clock.now+=601
    assert instance.acquire(load,"id","secret",DAY,DAY,now=NOW+timedelta(seconds=631))[1]


def test_partial_or_public_observations_are_not_shared(monkeypatch):
    monkeypatch.setattr(cache,"enabled",lambda:True)
    instance=cache.ObservedCache()
    def partial(client,secret,first,last,*,now):
        item=observation(first,last,now)
        item["rows"][0]["valid_slots"]-=1
        return item
    for _ in range(2):
        assert instance.acquire(partial,"id","secret",DAY,DAY,now=NOW)[1]
    assert not instance.entries
    monkeypatch.setattr(cache,"enabled",lambda:False)
    def full(client,secret,first,last,*,now):
        return observation(first,last,now)
    for _ in range(2):
        assert instance.acquire(full,"id","secret",DAY,DAY,now=NOW)[1]
    assert not instance.entries


def test_cache_concurrent_same_window_single_loader(monkeypatch):
    monkeypatch.setattr(cache,"enabled",lambda:True)
    instance=cache.ObservedCache()
    calls=[]
    def load(client,secret,first,last,*,now):
        calls.append(1)
        return observation(first,last,now)
    with ThreadPoolExecutor(max_workers=4) as pool:
        results=list(pool.map(lambda _:instance.acquire(load,"id","secret",DAY,DAY,now=NOW),range(4)))
    assert len(calls)==1
    assert sum(queried for _,queried in results)==1


def test_current_display_survives_request_reuse_expiry_without_network(monkeypatch):
    monkeypatch.setattr(cache,"enabled",lambda:True)
    clock=Clock()
    instance=cache.ObservedCache(clock)
    end=power.latest_day(NOW);first=end-timedelta(days=13)
    calls=[]
    def load(client,secret,first,last,*,now):
        calls.append(1)
        return observation(first,last,now)
    instance.acquire(load,"id","secret",first,end,now=NOW)
    clock.now+=1800
    at=NOW+timedelta(minutes=30)
    restored=instance.current("id","secret",now=at)
    assert restored["acquired"]==NOW.isoformat()
    restored["rows"][0]["gwh"]=999
    assert instance.current("id","secret",now=at)["rows"][0]["gwh"]==10
    assert len(calls)==1
    assert instance.current("id","different",now=at) is None
    monkeypatch.setattr(cache,"enabled",lambda:False)
    assert instance.current("id","secret",now=at) is None
    monkeypatch.setattr(cache,"enabled",lambda:True)
    clock.now+=12*3600
    assert instance.current("id","secret",now=NOW+timedelta(hours=12,minutes=30)) is None


def test_display_rejects_partial_future_historical_and_older_editions(monkeypatch):
    monkeypatch.setattr(cache,"enabled",lambda:True)
    instance=cache.ObservedCache()
    end=power.latest_day(NOW);first=end-timedelta(days=13)
    item=observation(first,end,NOW)
    assert not instance.remember_current("id","secret",observation(end,end,NOW),end,end,now=NOW)
    assert not instance.remember_current("id","secret",observation(first,end,NOW+timedelta(seconds=1)),first,end,now=NOW)
    partial=observation(first,end,NOW)
    partial["rows"][0]["valid_slots"]-=1
    assert not instance.remember_current("id","secret",partial,first,end,now=NOW)
    assert instance.remember_current("id","secret",item,first,end,now=NOW)
    assert not instance.remember_current("id","secret",observation(first,end,NOW-timedelta(minutes=1)),first,end,now=NOW)
    assert instance.current("id","secret",now=NOW)["acquired"]==NOW.isoformat()


def test_restore_shared_observations_before_busy_worker_and_keep_later_failure(monkeypatch):
    from types import SimpleNamespace
    from gasops_app import terna_recovery as recovery,terna_recovery_page as page
    from gasops_app.briefing_market_sources import CACHE
    from gasops_app.source_health import session_health
    from gasops_app import operational_acquisition as ops
    monkeypatch.setattr(cache,"enabled",lambda:True)
    instance=cache.ObservedCache()
    monkeypatch.setattr(recovery,"OBSERVED",instance)
    end=power.latest_day(NOW);first=end-timedelta(days=13)
    item=observation(first,end,NOW)
    assert instance.remember_current("id","secret",item,first,end,now=NOW)
    at=NOW+timedelta(minutes=30)
    later=NOW+timedelta(minutes=10)
    failed={"at":later.isoformat(),"outcome":"failed","reason_code":"timeout","http_status":None}
    state={recovery.ATTEMPTS:{"power":failed}}
    monkeypatch.setattr(page,"st",SimpleNamespace(session_state=state,secrets={}))
    monkeypatch.setattr(page,"permitted",lambda:True)
    monkeypatch.setattr(ops,"network_allowed",lambda:True)
    monkeypatch.setattr(page,"credentials",lambda *a:("id","secret"))
    monkeypatch.setattr(recovery,"submit",lambda *a,**kw:None)
    page.launch(now=at)
    assert state[recovery.GATE]["state"]=="worker_busy"
    assert state[CACHE]["power"]["acquired"]==NOW.isoformat()
    assert state[recovery.ATTEMPTS]["power"]==failed
    rows=[r for r in session_health(state,at) if r["source"].startswith("Terna ·")]
    assert len(rows)==2 and all(r["valid"]==14 and r["restored_from_cache"] for r in rows)
    assert all(r["attempt_outcome"]=="failed" for r in rows)


def test_assistant_and_overview_reuse_current_window_across_sessions(monkeypatch):
    from gasops_app import briefing_market_sources as market,terna_recovery as recovery
    from gasops_app.source_health import session_health
    monkeypatch.setattr(cache,"enabled",lambda:True)
    clock=Clock()
    instance=cache.ObservedCache(clock)
    monkeypatch.setattr(cache,"OBSERVED",instance)
    monkeypatch.setattr(recovery,"OBSERVED",instance)
    calls=[]
    def load(client,secret,first,last,*,now):
        calls.append((first,last))
        return observation(first,last,now)
    monkeypatch.setattr(market,"load_power",load)
    assistant={}
    opts={"terna":("id","secret"),"only":{"Terna · elettricità"}}
    market.collect_market_sources(None,None,NOW,assistant,clock=lambda:NOW,**opts)
    assert len(calls)==1
    clock.now+=1800
    at=NOW+timedelta(minutes=30)
    overview={}
    assert recovery.restore_current(overview,"id","secret",at)
    rows=[r for r in session_health(overview,at) if r["source"].startswith("Terna ·")]
    assert len(rows)==2 and all(r["valid"]==14 and r["restored_from_cache"] for r in rows)
    other={}
    market.collect_market_sources(None,None,at,other,clock=lambda:at,**opts)
    assert len(calls)==1
    assert other[market.CACHE]["power"]["acquired"]==NOW.isoformat()
