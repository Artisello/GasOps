"""Cache performance contracts: identical data, bounded memory and connections."""
from contextlib import closing
from datetime import date
import pytest
from gasops_app.store import Store

AT="2026-11-28T12:00:00+00:00"
LATER="2026-11-28T13:00:00+00:00"


@pytest.mark.parametrize("prefix",["gas_","gas%","é","\U0010ffff","x\U0010ffff"])
def test_indexed_prefix_matches_original_literal_lookup(tmp_path,prefix):
    store=Store(tmp_path/"cache.sqlite3")
    for key in ("gas_","gas_2","gas%1","gasX","GAS_1","é","é2","ê",
                "\U0010ffff","\U0010ffffa","x\U0010ffff","x\U0010ffffa","y"):
        store.cache(key,AT,"è")
    with closing(store._connect()) as db:
        expected=db.execute("SELECT name,fetched_at,length(CAST(payload AS BLOB)) FROM source_cache "
                            "WHERE substr(name,1,?)=? ORDER BY fetched_at DESC,name LIMIT ?",
                            (len(prefix),prefix,24)).fetchall()
    assert store.cached_entries(prefix)==expected


def test_window_order_and_limit_unchanged(tmp_path):
    store=Store(tmp_path/"cache.sqlite3")
    prefix="point:IT:"
    for first,last,at in [("2026-11-01","2026-11-03",LATER),
                          ("2026-11-03","2026-11-06",AT),
                          ("2026-11-05","2026-11-07",LATER),
                          ("2026-11-08","2026-11-10",LATER)]:
        store.cache(prefix+first+":"+last+":0",at,"payload")
    window=(date(2026,11,4),date(2026,11,7))
    with closing(store._connect()) as db:
        expected=db.execute("SELECT name,fetched_at,length(CAST(payload AS BLOB)) FROM source_cache "
                            "WHERE substr(name,1,?)=? AND substr(name,?,10)<=? AND substr(name,?,10)>=? "
                            "ORDER BY fetched_at DESC,name LIMIT ?",
                            (len(prefix),prefix,len(prefix)+1,window[1].isoformat(),
                             len(prefix)+12,window[0].isoformat(),1)).fetchall()
    assert store.cached_entries(prefix,window=window,limit=1)==expected
    assert len(expected)==1 and "2026-11-05" in expected[0][0]


def test_bounded_reads_do_not_use_old_timestamp_or_oversized_body(tmp_path):
    store=Store(tmp_path/"cache.sqlite3")
    store.cache("public",AT,"èè")
    assert store.cached_bounded("public",max_bytes=3) is None
    assert store.cached_bounded("public",max_bytes=4,fetched_at=AT)==(AT,"èè")
    store.cache("public",LATER,"new")
    assert store.cached_bounded("public",max_bytes=100,fetched_at=AT) is None
    assert store.cached_bounded("public",max_bytes=3)==(LATER,"new")


def test_exact_batch_uses_one_connection_and_preserves_order_budget(tmp_path,monkeypatch):
    store=Store(tmp_path/"cache.sqlite3")
    for key,payload in [("one","123"),("two","123456"),("three","è"),("four","x"),("one_extra","x")]:
        store.cache(key,AT,payload)
    original=store._connect
    calls=[]
    def connect():
        calls.append(True)
        return original()
    monkeypatch.setattr(store,"_connect",connect)
    actual=store.cached_exact_batch(["one","two","one","missing","three","four"],max_bytes=5,per_entry=4)
    assert list(actual)==["one","three"]
    assert actual=={"one":(AT,"123"),"three":(AT,"è")}
    assert len(calls)==1
    assert store.cached_exact_batch([])=={} and len(calls)==1
    with pytest.raises(ValueError):store.cached_exact_batch([str(i) for i in range(101)])
