from datetime import datetime,timezone,timedelta
from pathlib import Path
import json
import os
import sqlite3
from contextlib import closing
import pytest

from gasops_app.store import Store
from gasops_app.state_backup import copy_state,digest
from gasops_app import public_data
from gasops_app.operational_sources_page import _restore_iip
from gasops_app.operational_acquisition import JOURNAL

NOW=datetime(2026,11,29,12,tzinfo=timezone.utc)


def test_online_backup_and_restore_preserve_cache_and_quota(tmp_path):
    store=Store(tmp_path/"state.sqlite3")
    with closing(sqlite3.connect(store.path)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        store.cache("public-fixture",NOW.isoformat(),"fixture payload")
        assert store.reserve_llm(now=NOW,daily=1)
        backup=tmp_path/"backup.sqlite3"
        report=copy_state(store.path,backup,confirm_private=True)
        assert report["integrity"]=="ok" and report["sha256"]==digest(backup)
        if os.name=="posix":assert backup.stat().st_mode&0o077==0
        restored=tmp_path/"restored.sqlite3"
        copy_state(backup,restored,expected_sha=report["sha256"],confirm_private=True)
        other=Store(restored)
        assert other.cached("public-fixture")==store.cached("public-fixture")
        assert not other.reserve_llm(now=NOW,daily=1)
        assert not list(tmp_path.glob(".gasops-backup-*"))


def test_backup_refuses_overwrite_without_mutation(tmp_path):
    store=Store(tmp_path/"state.sqlite3")
    target=tmp_path/"backup.sqlite3"
    target.write_bytes(b"existing")
    with pytest.raises(FileExistsError):copy_state(store.path,target,confirm_private=True)
    assert target.read_bytes()==b"existing"
    with pytest.raises(FileExistsError):copy_state(store.path,store.path,confirm_private=True)


@pytest.mark.parametrize("defect",["wrong_hash","wrong_schema","missing","no_consent","sidecar"])
def test_failed_copy_never_publishes_target(tmp_path,defect):
    source=tmp_path/"state.sqlite3"
    target=tmp_path/"backup.sqlite3"
    if defect=="wrong_schema":
        with closing(sqlite3.connect(source)) as db:db.execute("CREATE TABLE unrelated (id INTEGER)")
    elif defect!="missing":Store(source)
    if defect=="sidecar":Path(str(target)+"-wal").touch()
    with pytest.raises((ValueError,OSError,sqlite3.Error)):
        copy_state(source,target,expected_sha="0"*64 if defect=="wrong_hash" else None,
                   confirm_private=defect!="no_consent")
    assert not target.exists()
    assert not list(tmp_path.glob(".gasops-backup-*"))


def test_iip_restores_original_timestamp_and_failure_from_shared_cache(tmp_path,monkeypatch):
    store=Store(tmp_path/"state.sqlite3")
    monkeypatch.setattr(public_data,"utc_now",lambda:NOW)
    monkeypatch.setattr(public_data.requests,"get",lambda *a,**k:pytest.fail("Unexpected network"))
    at=NOW-timedelta(minutes=20)
    today=NOW.date().isoformat()
    store.cache("iip-active-v2-"+today,at.isoformat(),json.dumps({
        "data":[],"meta":{"last_page":1,"current_page":1,"per_page":20,"total":0}}))
    failure=NOW-timedelta(minutes=5)
    store.cache(JOURNAL,failure.isoformat(),json.dumps({"event_attempts":{"iip":{
        "period":today,"at":failure.isoformat(),"outcome":"failed","reason_code":"timeout"}}}))
    state={}
    _restore_iip(state,Store(store.path),NOW)
    assert state["gie_iip"]["result"]["cached"]
    assert state["gie_iip"]["result"]["acquired"]==at
    assert state["gie_iip"]["attempted"]==failure
    assert state["gie_iip"]["error"]
    existing=state["gie_iip"]
    _restore_iip(state,store,NOW)
    assert state["gie_iip"] is existing
