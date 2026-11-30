from dataclasses import replace
from datetime import datetime,timedelta,timezone
import json
from decimal import Decimal
from types import SimpleNamespace

import pytest

from gasops_app.store import Store
from gasops_app.italian_network import load_network_assets
from gasops_app.system_status import build_status,StatusPolicy
from gasops_app.gas_calendar import closed_gas_day
from gasops_app.operational_snapshot import freeze,state_export,quality_export,remember,reusable,KEY
from gasops_app.operational_reporting import project,capture
from gasops_app.models import Kind

NOW=datetime(2026,11,29,12,tzinfo=timezone.utc)
DAY=closed_gas_day(NOW)


def test_same_snapshot_exports_and_report_share_counts_and_identity():
    network=load_network_assets()
    policy=StatusPolicy()
    status=freeze(build_status(network,(),{},NOW,gas_day=DAY),NOW,"live_cache",policy)
    previous=freeze(build_status(network,(),{},NOW,gas_day=DAY-timedelta(days=1)),NOW,"live_cache",StatusPolicy())
    a=json.loads(state_export(status))
    b=json.loads(quality_export(status))
    c=project(status,previous,NOW)
    assert a["snapshot_id"]==b["snapshot_id"]==c["snapshot_id"]
    assert a["qualification_schema"]==b["qualification_schema"]==c["qualification_schema"]==1
    assert a["captured_at"]==b["captured_at"]==c["captured_at"]
    assert a["gas_day"]==b["gas_day"]==c["gas_day"]
    assert a["source_coverage"]==b["source_coverage"]=={"valid":c["balance"]["valid"],"expected":c["balance"]["expected"]}
    assert b["evidence"]==[x for x in a["attention"] if x["category"]=="quality"]
    assert freeze(replace(status,source_status="partial"),NOW,"live_cache",policy).snapshot_id!=status.snapshot_id
    assert freeze(status,NOW+timedelta(seconds=1),"live_cache",policy).snapshot_id!=status.snapshot_id


def test_reuses_only_recent_same_day_live_projection_without_cache_read():
    network=load_network_assets()
    status=freeze(build_status(network,(),{},NOW,gas_day=DAY),NOW,"live_cache",StatusPolicy())
    previous=freeze(build_status(network,(),{},NOW,gas_day=DAY-timedelta(days=1)),NOW,"live_cache",StatusPolicy())
    projection=project(status,previous,NOW)
    state={}
    remember(state,status,projection)
    assert KEY in state
    run=SimpleNamespace(source=SimpleNamespace(kind=Kind.LIVE,archive=False))
    result=capture(run,None,state,NOW+timedelta(minutes=1))
    assert result==projection
    result["balance"]["valid"]=9
    assert reusable(state,DAY,NOW)["balance"]["valid"]==0
    assert reusable(state,DAY-timedelta(days=1),NOW) is None
    assert reusable(state,DAY,NOW+timedelta(minutes=6)) is None
    assert reusable(state,DAY,NOW-timedelta(seconds=1)) is None
    remember(state,replace(status,snapshot_scope="bundled_archive"),projection)
    assert KEY not in state


def test_cache_read_view_is_one_database_revision(tmp_path):
    store=Store(tmp_path/"snapshot.db")
    # WAL allows a second writer to commit while the reader remains pinned.
    from contextlib import closing
    with closing(store._connect()) as db:
        db.execute("PRAGMA journal_mode=WAL")
    store.cache("window:a",NOW.isoformat(),"old")
    with store.read_snapshot() as view:
        assert view.cached_entries("window:")[0][2]==3
        store.cache("window:a",(NOW+timedelta(seconds=1)).isoformat(),"new edition")
        assert view.cached("window:a")[1]=="old"
        assert view.cached_bounded("window:a",max_bytes=3)[1]=="old"
        assert view.cached_exact_batch(["window:a"])["window:a"][1]=="old"
        assert not hasattr(view,"cache")
    assert store.cached("window:a")[1]=="new edition"


def test_d2_overview_reused_by_ai_and_morning_report():
    from gasops_app.gas_calendar import briefing_gas_day
    from gasops_app.morning_briefing import build
    day=briefing_gas_day(NOW)
    network=load_network_assets()
    policy=StatusPolicy()
    current=freeze(build_status(network,(),{},NOW,gas_day=day),NOW,"live_cache",policy)
    previous=freeze(build_status(network,(),{},NOW,gas_day=day-timedelta(days=1)),NOW,"live_cache",policy)
    projection=project(current,previous,NOW,target_day=day)
    state={}
    remember(state,current,projection)
    run=SimpleNamespace(source=SimpleNamespace(kind=Kind.LIVE,archive=False))
    assert capture(run,None,state,NOW+timedelta(minutes=1),target_day=day)==projection
    local=build(projection,NOW+timedelta(minutes=1),target_day=day)
    assert local["snapshot_id"]==projection["snapshot_id"] and local["gas_day"]==day.isoformat()
    assert reusable(state,DAY,NOW) is None
