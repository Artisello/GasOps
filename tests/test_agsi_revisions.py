from datetime import datetime,timedelta,timezone
import json

from gasops_app.agsi_revisions import record,due,review
from gasops_app.operational_sources import parse_agsi
from gasops_app.operational_acquisition import plan
from gasops_app.gas_calendar import closed_gas_day

NOW=datetime(2026,11,30,12,tzinfo=timezone.utc)
DAY=closed_gas_day(NOW)


def result(net,at=NOW,status="C",day=DAY):
    return parse_agsi(json.dumps({"last_page":1,"data":[{"code":"IT","gasDayStart":str(day),
        "status":status,"withdrawal":"738.20","injection":"11.35","netWithdrawal":net}]}),at,scope="IT")


def test_revision_reconciles_only_when_source_changes():
    saved={}
    record(saved,result("726.90"),[DAY],NOW)
    assert review(saved)["rows"][0]["latest"]["residual_gwh_d"]==-.05
    assert not due(saved,NOW+timedelta(hours=5),DAY,DAY)
    at=NOW+timedelta(hours=6)
    assert due(saved,at,DAY,DAY)==(DAY,)
    record(saved,result("726.85",at),[DAY],at)
    r=review(saved)
    assert r["rows"][0]["revision_state"]=="revision_consistent"
    assert r["rows"][0]["previous"]["net_withdrawal_gwh_d"]==726.9
    assert r["rows"][0]["latest"]["net_withdrawal_gwh_d"]==726.85
    assert not r["tolerance_changed"] and not r["cross_source_equivalence_verified"]
    assert not due(saved,at+timedelta(hours=6),DAY,DAY)


def test_failed_future_or_old_revision_never_overwrites():
    saved={}
    record(saved,result("726.90"),[DAY],NOW)
    for x in ({**result("726.85",NOW+timedelta(hours=1)),"failed":True},
              result("726.85",NOW+timedelta(hours=2)),result("726.85",NOW-timedelta(minutes=1))):
        record(saved,x,[DAY],NOW)
    assert len(saved["agsi_flow_revisions"][str(DAY)])==1
    assert review(saved)["rows"][0]["latest"]["consistency"]=="discrepancy"


def test_targeted_retry_budget_does_not_depend_on_general_coverage():
    saved={"attempts":{"agsi":{str(DAY-timedelta(days=i)):[NOW.isoformat(),True,True] for i in range(90)}}}
    for i in range(4):
        day=DAY-timedelta(days=i)
        record(saved,result("726.90",day=day),[day],NOW)
    at=NOW+timedelta(hours=6)
    tasks=plan(None,saved,at,api_key="fixture",sources=("agsi",))
    assert len(tasks)==2 and all(a==b and refresh for _,_,_,a,b,refresh in tasks)
    assert not plan(None,saved,at,sources=("agsi",))
    assert not plan(None,saved,NOW+timedelta(hours=1),api_key="fixture",sources=("agsi",))


def test_missing_net_and_older_discrepancies_remain_diagnostic_only():
    saved={"attempts":{"agsi":{str(DAY-timedelta(days=i)):[NOW.isoformat(),True,True]
                                for i in range(90)}}}
    old=DAY-timedelta(days=8)
    record(saved,result("726.90",day=old),[old],NOW)
    record(saved,result(None),[DAY],NOW)
    assert {r["latest"]["consistency"] for r in review(saved)["rows"]}=={"discrepancy","net_missing"}
    assert not plan(None,saved,NOW+timedelta(hours=6),api_key="fixture",sources=("agsi",))


def test_targeted_retry_respects_latest_day_publication_and_failure_recovery():
    from gasops_app.publication_refresh import gie_publication_check
    saved={"attempts":{"agsi":{str(DAY):[NOW.isoformat(),True,False]}}}
    record(saved,result("726.90"),[DAY],NOW)
    release=gie_publication_check(DAY)
    assert not due(saved,release-timedelta(minutes=1),DAY,DAY)
    assert due(saved,release,DAY,DAY)==(DAY,)
    saved["attempts"]["agsi"][str(DAY)]=[NOW.isoformat(),False,False]
    assert not due(saved,release,DAY,DAY)


def test_targeted_revision_does_not_replace_regular_daily_refresh():
    saved={"attempts":{"agsi":{str(DAY-timedelta(days=i)):[NOW.isoformat(),True,True]
                                for i in range(90)}}}
    record(saved,result("726.90"),[DAY],NOW)
    at=NOW+timedelta(days=1)
    tasks=plan(None,saved,at,api_key="fixture",sources=("agsi",))
    closed=closed_gas_day(at)
    assert any(first<=DAY<=last for _,_,_,first,last,_ in tasks)
    assert all(closed-timedelta(days=6)<=first<=last<=closed for _,_,_,first,last,_ in tasks)
