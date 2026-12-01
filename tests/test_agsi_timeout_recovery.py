from datetime import datetime,timedelta,timezone
from decimal import Decimal
import pytest
from gasops_app import operational_acquisition as ops
from gasops_app.italian_network import load_network_assets
from gasops_app.store import Store
from gasops_app.gas_calendar import closed_gas_day
from gasops_app.source_health import session_health
import pandas as pd

NOW=datetime(2026,11,29,12,tzinfo=timezone.utc)
DAY=closed_gas_day(NOW)


def result(first,last):
    days=list(ops._days(first,last))
    return {"failed":False,"frame":pd.DataFrame({"gas_day":days,"stock_twh":[30]*len(days),
            "withdrawal_gwh_d":[10]*len(days),"injection_gwh_d":[8]*len(days)})}


def test_large_timeout_recovers_recent_days_in_bounded_windows(monkeypatch,tmp_path):
    store=Store(tmp_path/"state.sqlite3")
    network=load_network_assets()
    calls=[]
    def load(store,key,scope,*,first,last,**kwargs):
        calls.append((first,last))
        if (last-first).days>=7:raise ops.SourceUnavailable("tempo di risposta superato",code="timeout")
        return result(first,last)
    monkeypatch.setattr(ops,"load_agsi",load)
    opts={"api_key":"fixture","sources":("agsi",)}
    work=ops.plan(network,{},NOW,**opts)
    assert len(work)==1 and (work[0][4]-work[0][3]).days==89
    ops.synchronize(store,network,work,NOW,api_key="fixture",clock=lambda:NOW,pause=0)
    saved=ops.journal(store)
    assert saved["agsi_recovery"]["active"] and saved["agsi_recovery"]["window_days"]==7
    assert not ops.plan(network,saved,NOW+timedelta(minutes=14),**opts)
    later=NOW+timedelta(minutes=16)
    work=ops.plan(network,saved,later,**opts)
    assert len(work)==2 and work[0][4]==DAY
    assert all((b-a).days<7 for _,_,_,a,b,_ in work)
    ops.synchronize(store,network,work,later,api_key="fixture",clock=lambda:later,pause=0)
    saved=ops.journal(store)
    assert saved["agsi_recovery"]["unresolved_failed_days"]==76
    assert saved["attempts"]["agsi"][str(DAY)][1:]==[True,True]
    assert saved["attempts"]["agsi"][str(DAY-timedelta(days=20))][1:]==[False,False]
    assert "agsi" not in ops.failures(saved,DAY)
    assert len(calls)==3
    row=next(r for r in session_health({"operational_acquisition":saved},later) if r["source"]=="GIE · AGSI+")
    assert row["recovery"]["window_days"]==7


def test_repeated_timeout_reduces_to_single_day_and_defers_unattempted_work(monkeypatch,tmp_path):
    store=Store(tmp_path/"state.sqlite3")
    network=load_network_assets()
    calls=[]
    def fail(*args,**kwargs):
        calls.append(kwargs["last"])
        raise ops.SourceUnavailable("timeout",code="timeout")
    monkeypatch.setattr(ops,"load_agsi",fail)
    opts={"api_key":"fixture","sources":("agsi",)}
    for now in (NOW,NOW+timedelta(minutes=16)):
        work=ops.plan(network,ops.journal(store),now,**opts)
        ops.synchronize(store,network,work,now,api_key="fixture",clock=lambda:now,pause=0)
    saved=ops.journal(store)
    assert len(calls)==2 and saved["agsi_recovery"]["window_days"]==1
    assert saved["attempts"]["agsi"][str(DAY-timedelta(days=10))][0]==NOW.isoformat()
    work=ops.plan(network,saved,NOW+timedelta(minutes=32),**opts)
    assert len(work)==2 and all(a==b for _,_,_,a,b,_ in work)


@pytest.mark.parametrize("reason,status",[("rate_limit",429),("access_denied",403),("pagination_incomplete",None),("no_observation",None)])
def test_non_transport_error_does_not_initiate_recovery(monkeypatch,tmp_path,reason,status):
    store=Store(tmp_path/"state.sqlite3")
    network=load_network_assets()
    def fail(*args,**kwargs):
        if reason=="no_observation":raise ops.SourceNoObservation("empty")
        raise ops.SourceUnavailable("controlled",code=reason,http_status=status)
    monkeypatch.setattr(ops,"load_agsi",fail)
    opts={"api_key":"fixture","sources":("agsi",)}
    work=ops.plan(network,{},NOW,**opts)
    ops.synchronize(store,network,work,NOW,api_key="fixture",clock=lambda:NOW,pause=0)
    assert not ops.journal(store).get("agsi_recovery")


@pytest.mark.parametrize("source",["agsi","alsi"])
@pytest.mark.parametrize("gap_count",[1,2])
def test_inventory_recovery_prioritizes_historical_gaps_over_due_revisions(source,gap_count):
    network=load_network_assets()
    at=(NOW-timedelta(hours=25)).isoformat()
    days=[DAY-timedelta(days=i) for i in range(90)]
    gaps=[DAY-timedelta(days=10+10*i) for i in range(gap_count)]
    history={str(d):[at,d not in gaps,d not in gaps] for d in days}
    saved={"attempts":{source:history},source+"_recovery":{"active":True,"window_days":1}}
    work=ops.plan(network,saved,NOW,api_key="fixture",sources=(source,))
    assert [(a,b) for _,_,_,a,b,_ in work]==[(d,d) for d in gaps]
    # Once gaps are cleared, ordinary recent revisions may resume.
    for d in gaps:history[str(d)]=[NOW.isoformat(),True,True]
    work=ops.plan(network,saved,NOW,api_key="fixture",sources=(source,))
    assert len(work)==2 and work[0][4]==DAY


@pytest.mark.parametrize("source",["agsi","alsi"])
def test_legacy_inventory_timeout_enables_bounded_recovery(source):
    saved={"connections":{source:{"failed":True,"reason_code":"timeout"}}}
    assert ops._inventory_recovery(saved,source)=={"active":True,"window_days":7}


@pytest.mark.parametrize("source,label",[("agsi","GIE · AGSI+"),("alsi","GIE · ALSI")])
def test_inventory_recovery_diagnostics_distinguish_missing_and_failed(source,label):
    at=NOW.isoformat()
    saved={source+"_recovery":{"active":True,"window_days":1},
           "attempts":{source:{str(DAY):[at,False,False],
                               str(DAY-timedelta(days=1)):[at,True,False],
                               str(DAY-timedelta(days=2)):[at,True,True]}}}
    row=next(r for r in session_health({"operational_acquisition":saved},NOW) if r["source"]==label)
    assert row["recovery"]["unresolved_failed_days"]==1
    assert row["recovery"]["unobserved_attempted_days"]==1
    assert row["recovery"]["unattempted_days"]==11


@pytest.mark.parametrize("source",["agsi","alsi"])
@pytest.mark.parametrize("age,hours",[(10,6),(20,24)])
def test_omitted_old_gas_day_remains_recoverable(source,age,hours):
    day=DAY-timedelta(days=age)
    history={str(DAY-timedelta(days=i)):[NOW.isoformat(),True,True] for i in range(90)}
    history[str(day)]=[NOW.isoformat(),True,False]
    saved={"attempts":{source:history}}
    options={"api_key":"fixture","sources":(source,)}
    before=ops.plan(None,saved,NOW+timedelta(hours=hours,minutes=-1),**options)
    assert all(not a<=day<=b for _,_,_,a,b,_ in before)
    after=ops.plan(None,saved,NOW+timedelta(hours=hours),**options)
    assert [(a,b) for _,_,_,a,b,_ in after if a<=day<=b]==[(day,day)]
    assert all(refresh for _,_,_,a,b,refresh in after if a<=day<=b)


@pytest.mark.parametrize("source",["agsi","alsi"])
def test_old_omitted_dates_have_bounded_fair_exact_day_retries(source):
    gaps=[DAY-timedelta(days=i) for i in (8,9,10,20)]
    history={str(DAY-timedelta(days=i)):[NOW.isoformat(),True,True] for i in range(90)}
    for i,d in enumerate(gaps):history[str(d)]=[(NOW-timedelta(hours=30+i)).isoformat(),True,False]
    saved={"attempts":{source:history}}
    options={"api_key":"fixture","sources":(source,)}
    work=ops.plan(None,saved,NOW,**options)
    assert {a for _,_,_,a,b,_ in work if a==b}==set(gaps[1:3])
    for _,_,_,a,b,_ in work:history[str(a)]=[NOW.isoformat(),True,False]
    work=ops.plan(None,saved,NOW,**options)
    assert {a for _,_,_,a,b,_ in work if a==b}=={gaps[0],gaps[3]}


@pytest.mark.parametrize("source,label",[("agsi","GIE · AGSI+"),("alsi","GIE · ALSI")])
def test_inventory_gap_diagnostic_even_without_transport_recovery(source,label):
    saved={"attempts":{source:{str(DAY):[NOW.isoformat(),True,False],
                               str(DAY-timedelta(days=1)):[NOW.isoformat(),False,False]}}}
    row=next(r for r in session_health({"operational_acquisition":saved},NOW) if r["source"]==label)
    gaps={r["gas_day"]:r for r in row["coverage_gaps"]}
    assert gaps[str(DAY)]["outcome"]=="not_observed"
    assert gaps[str(DAY-timedelta(days=1))]["outcome"]=="refresh_failed"
    assert gaps[str(DAY-timedelta(days=2))]["outcome"]=="not_attempted"
