from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timezone
import sqlite3

import pytest
from streamlit.testing.v1 import AppTest

from gasops_app.store import Store,LLM_RESET_ID


def test_initialized_store_reopens_during_reserved_writer_lock(tmp_path,monkeypatch):
    path=tmp_path/"state.sqlite3"
    store=Store(path)
    store.cache("public","2026-11-29T12:00:00+00:00","existing")
    # Fail immediately if startup tries to obtain a competing writer lock.
    connect=Store._connect
    def immediate(self):
        db=connect(self)
        db.execute("PRAGMA busy_timeout=0")
        return db
    monkeypatch.setattr(Store,"_connect",immediate)
    with closing(sqlite3.connect(path)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("UPDATE source_cache SET payload='pending' WHERE name='public'")
        other=Store(path)
        assert other.cached("public")[1]=="existing"
        writer.rollback()
    assert Store(path).cached("public")[1]=="existing"


def test_initialized_store_no_ddl_or_budget_write(tmp_path,monkeypatch):
    path=tmp_path/"state.sqlite3"
    db=Store(path)
    now=datetime(2026,11,29,12,tzinfo=timezone.utc)
    assert db.reserve_llm(now=now)
    connect=Store._connect
    def readonly(self):
        c=connect(self)
        c.execute("PRAGMA query_only=ON")
        return c
    monkeypatch.setattr(Store,"_connect",readonly)
    assert Store(path).llm_usage(now=now)==1


def test_concurrent_initialization_migration_runs_once(tmp_path):
    path=tmp_path/"state.sqlite3"
    with closing(sqlite3.connect(path)) as db,db:
        db.execute("CREATE TABLE llm_requests (id INTEGER PRIMARY KEY, attempted_at TEXT NOT NULL)")
        db.execute("INSERT INTO llm_requests(attempted_at) VALUES ('2026-11-29T12:00:00+00:00')")
    with ThreadPoolExecutor(max_workers=8) as pool:
        stores=list(pool.map(lambda _:Store(path),range(12)))
    assert len(stores)==12
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT COUNT(*) FROM llm_budget_resets WHERE reset_id=?",(LLM_RESET_ID,)).fetchone()[0]==1
        assert db.execute("SELECT daily_counted FROM llm_requests").fetchone()[0]==0


def test_failed_initialization_rolls_back_without_resetting_existing_file(tmp_path,monkeypatch):
    path=tmp_path/"state.sqlite3"
    with closing(sqlite3.connect(path)) as db,db:
        db.execute("CREATE TABLE llm_requests (id INTEGER PRIMARY KEY, attempted_at TEXT NOT NULL)")
        db.execute("INSERT INTO llm_requests(attempted_at) VALUES ('2026-11-29T12:00:00+00:00')")
    original=Store._apply_budget_reset
    def fail(db):
        original(db)
        raise sqlite3.OperationalError("fixture failure")
    monkeypatch.setattr(Store,"_apply_budget_reset",staticmethod(fail))
    with pytest.raises(sqlite3.OperationalError):Store(path)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT COUNT(*) FROM llm_requests").fetchone()[0]==1
        assert "daily_counted" not in {r[1] for r in db.execute("PRAGMA table_info(llm_requests)")}
        assert db.execute("SELECT name FROM sqlite_master WHERE name='llm_budget_resets'").fetchone() is None
    monkeypatch.setattr(Store,"_apply_budget_reset",staticmethod(original))
    assert Store(path).path==path


def test_app_handles_database_error_without_traceback(monkeypatch):
    from pathlib import Path
    from gasops_app import demo_application
    monkeypatch.setenv("GASOPS_APP_MODE","demo")
    def fail(*args,**kwargs):
        error=sqlite3.OperationalError("private path must not appear")
        error.sqlite_errorcode=sqlite3.SQLITE_BUSY
        error.sqlite_errorname="SQLITE_BUSY"
        raise error
    monkeypatch.setattr(demo_application,"prepare",fail)
    app=AppTest.from_file(Path(__file__).resolve().parents[1]/"app.py",default_timeout=30).run()
    assert not app.exception
    assert any("Database temporaneamente occupato" in w.value for w in app.warning)
    assert app.button(key="sqlite_retry").label=="Riprova"
