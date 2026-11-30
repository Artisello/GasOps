from datetime import datetime,timedelta,timezone
from decimal import Decimal
import json

import pytest

from gasops_app import operational_acquisition as ops, operational_sources as sources
from gasops_app import public_data
from gasops_app.agsi_flow_audit import audit_window
from gasops_app.gas_calendar import closed_gas_day
from gasops_app.gas_data import cached_national_inventory
from gasops_app.store import Store
from gasops_app.source_health import session_health
from gasops_app import terna_recovery as tr, terna_recovery_page as page

NOW=datetime(2026,11,30,12,tzinfo=timezone.utc)
DAY=closed_gas_day(NOW)


def payload(days,values=None):
    return json.dumps({"last_page":1,"data":[{"code":"IT","gasDayStart":str(d),
        "status":"C","inventory":{"gwh":100,"lng":10},"sendOut":values[i] if values else 50,
        "dtmi":30,"dtrs":100} for i,d in enumerate(days)]})


def test_alsi_timeout_reduces_window_without_affecting_agsi(tmp_path,monkeypatch):
    store=Store(tmp_path/"db.sqlite3")
    def fail(*a,**k):
        raise public_data.SourceUnavailable("fixture",code="timeout")
    monkeypatch.setattr(ops,"load_alsi",fail)
    work=ops.plan(None,{},NOW,api_key="fixture",sources=("alsi",))
    ops.synchronize(store,None,work,NOW,api_key="fixture",clock=lambda:NOW,pause=0)
    saved=ops.journal(store)
    assert saved["alsi_recovery"]["window_days"]==7 and "agsi_recovery" not in saved
    at=NOW+timedelta(minutes=16)
    tasks=ops.plan(None,saved,at,api_key="fixture",sources=("alsi",))
    assert 0<len(tasks)<=2 and all((b-a).days<7 for _,_,_,a,b,_ in tasks)
    ops.synchronize(store,None,tasks,at,api_key="fixture",clock=lambda:at,pause=0)
    saved=ops.journal(store)
    assert saved["alsi_recovery"]["window_days"]==1
    later=ops.plan(None,saved,at+timedelta(minutes=16),api_key="fixture",sources=("alsi",))
    assert 0<len(later)<=2 and all(a==b for _,_,_,a,b,_ in later)


def test_partial_new_window_preserves_original_observed_day(tmp_path):
    store=Store(tmp_path/"db.sqlite3")
    prior=DAY-timedelta(days=1)
    old=NOW-timedelta(hours=2)
    store.cache(f"alsi-public-range-v1:IT:{prior}:{prior}",old.isoformat(),payload([prior]))
    store.cache(f"alsi-public-range-v1:IT:{prior}:{DAY}",NOW.isoformat(),payload([DAY],[70]))
    result=cached_national_inventory(store,"ALSI",NOW)
    assert result["frame"].set_index("gas_day").sendout_gwh_d.to_dict()=={prior:50.,DAY:70.}
    assert result["acquired_by_day"][prior]==old
    assert result["acquired_by_day"][DAY]==NOW


def test_exact_window_backup_retains_omitted_days(tmp_path,monkeypatch):
    store=Store(tmp_path/"db.sqlite3")
    prior=DAY-timedelta(days=1)
    old=NOW-timedelta(hours=2)
    key=f"alsi-public-range-v1:IT:{prior}:{DAY}"
    store.cache(key,old.isoformat(),payload([prior,DAY]))
    def retrieve(store,**kwargs):
        raw=payload([DAY],[70])
        result=kwargs["parse"](raw,NOW)
        store.cache(kwargs["key"],NOW.isoformat(),raw)
        return result
    monkeypatch.setattr(sources,"retrieve",retrieve)
    sources.load_alsi(store,"fixture","IT",now=NOW,first=prior,last=DAY,refresh=True)
    backup=store.cached(f"alsi-public-range-backup-v1:IT:{prior}:{DAY}")
    assert backup[0]==old.isoformat()
    result=cached_national_inventory(store,"ALSI",NOW)
    assert result["frame"].set_index("gas_day").sendout_gwh_d.to_dict()=={prior:50.,DAY:70.}
    assert result["acquired_by_day"][prior]==old


@pytest.mark.parametrize("gate",["historical_selection","credentials_missing","profile_not_authorized","offline"])
def test_terna_gate_not_falsely_recorded_as_api_attempt(gate):
    state={tr.GATE:{"state":gate,"at":NOW.isoformat()}}
    rows=[r for r in session_health(state,NOW) if r["source"].startswith("Terna ·")]
    assert len(rows)==2
    assert all(r["recovery_gate"]["state"]==gate and r["attempt_outcome"]=="not_recorded" for r in rows)


def test_terna_background_failure_is_visible_without_service_diagnostics():
    state={tr.ATTEMPTS:{"power":{"at":NOW.isoformat(),"outcome":"failed","reason_code":"timeout"}}}
    rows=[r for r in session_health(state,NOW) if r["source"].startswith("Terna ·")]
    assert all(r["attempt_basis"]=="terna_background" and r["attempt_reason_code"]=="timeout" for r in rows)


def test_agsi_mixed_grid_is_diagnostic_not_requalification():
    raw=json.dumps({"last_page":1,"data":[{"code":"IT","gasDayStart":str(DAY),
        "status":"C","withdrawal":"738.20","injection":"11.35","netWithdrawal":"726.90"}]})
    item=sources.parse_agsi(raw,NOW,scope="IT")
    result=audit_window(item,[DAY],NOW)
    assert result["counts"]=={"discrepancy":1}
    p=result["precision_profile"]
    assert p["fields"]["withdrawal_gwh_d"]["on_0_1_grid"]==1
    assert p["fields"]["injection_gwh_d"]["on_0_1_grid"]==0
    assert p["mixed_grid_hypothesis"]["compatible"]==1
    assert not p["provider_rounding_verified"] and not p["qualification_changed"]
    assert result["tolerance_gwh_d"]==.015
    assert item["frame"].flow_review.iloc[0]


def test_existing_alsi_timeout_uses_reduced_window_immediately():
    at=NOW-timedelta(minutes=16)
    saved={"connections":{"alsi":{"failed":True,"reason_code":"timeout"}},
           "attempts":{"alsi":{str(DAY-timedelta(days=i)):[at.isoformat(),False,False] for i in range(90)}}}
    work=ops.plan(None,saved,NOW,api_key="fixture",sources=("alsi",))
    assert 0<len(work)<=2 and all((b-a).days<7 for _,_,_,a,b,_ in work)


def test_terna_launch_records_actual_gate_at_snapshot_clock(monkeypatch):
    from types import SimpleNamespace
    state={}
    monkeypatch.setattr(page,"st",SimpleNamespace(session_state=state,secrets={}))
    monkeypatch.setattr(ops,"network_allowed",lambda:True)
    monkeypatch.setattr(page,"permitted",lambda:True)
    monkeypatch.setattr(page,"credentials",lambda *a:("",""))
    page.launch(current=False,now=NOW)
    assert state[tr.GATE]=={"state":"historical_selection","at":NOW.isoformat()}
    page.launch(current=True,now=NOW)
    assert state[tr.GATE]=={"state":"credentials_missing","at":NOW.isoformat()}
    assert tr.ATTEMPTS not in state


def test_terna_local_demo_requires_loopback(monkeypatch):
    from gasops_app import access
    monkeypatch.setattr(access,"private_access",lambda:False)
    monkeypatch.setenv("GASOPS_PROFILE","private_demo")
    monkeypatch.delenv("GASOPS_PRIVATE_NETWORK_CONFIRMED",raising=False)
    monkeypatch.setattr(page.st,"get_option",lambda key:"0.0.0.0")
    assert not page.permitted()
    monkeypatch.setattr(page.st,"get_option",lambda key:"127.0.0.1")
    assert page.permitted()
    monkeypatch.setenv("GASOPS_PROFILE","public_demo")
    assert not page.permitted()
