from datetime import datetime,timedelta,timezone
from decimal import Decimal
import pandas as pd

from gasops_app import monthly_recovery as r,live_sources as ls,operational_acquisition as ops
from gasops_app.data import frame_bundle,utc_starts
from gasops_app.models import Origin,Provider,Kind
from gasops_app.mensile import Prices,combine
from gasops_app.public_data import SourceUnavailable
from gasops_app.store import Store
from gasops_app.source_health import session_health
from gasops_app.quality import inspect
import pytest

NOW=datetime(2026,11,30,12,tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def existing_monthly_provider_scope(monkeypatch):
    # These pre-existing cases exercise Eurostat/ARERA in isolation. UNMIG has
    # independent integration/TTL/recovery cases in test_mase_native.py.
    monkeypatch.setattr(r, "TTL", {k:v for k,v in r.TTL.items() if k != "unmig"})

def balance():
    dates=pd.date_range("2026-05-01",periods=6,freq="MS")
    rows=pd.DataFrame({"period":dates.strftime("%Y-%m-%d"),
        "timestamp_utc":[x.isoformat() for x in utc_starts(dates,"monthly")],
        "energy_unit":"GWh","source_flag":"","demand_gwh":100.,"supply_gwh":100.})
    return frame_bundle(rows,Origin(name="Eurostat · Italia",kind=Kind.HISTORICAL,grain="monthly",
        fields=("demand_gwh","supply_gwh"),description="fixture",retrieved_at=NOW))

def prices(value="88.36"):
    return Prices({"2026-10-01":Decimal(value)},Provider(name="ARERA · CMEM,m",kind=Kind.HISTORICAL,
        fields=("price_eur_mwh",),description="fixture",retrieved_at=NOW,latest_period="2026-10-01"))

def test_independent_recovery_and_persistent_error(tmp_path,monkeypatch):
    store=Store(tmp_path/"db.sqlite3")
    calls=[]
    def euro(*a,**k):
        calls.append("eurostat")
        raise SourceUnavailable("private raw text",code="http_error",http_status=503)
    def arera(*a,**k):
        calls.append("arera");return prices()
    monkeypatch.setattr(r.eurostat,"load",euro)
    monkeypatch.setattr(r.mensile,"load_arera",arera)
    assert r.plan(store,NOW)==("eurostat","arera")
    r.recover(store,r.plan(store,NOW),clock=lambda:NOW)
    saved=r.journal(Store(store.path))
    assert calls==["eurostat","arera"]
    assert saved["eurostat"]["http_status"]==503 and saved["eurostat"]["outcome"]=="failed"
    assert saved["arera"]["outcome"]=="acquired"
    assert "private raw text" not in repr(saved)
    assert not r.plan(store,NOW+timedelta(minutes=30))
    assert r.plan(store,NOW+timedelta(hours=1))==("eurostat",)
    assert r.plan(store,NOW+timedelta(hours=12))==("eurostat","arera")
    rows=session_health({"monthly_recovery":saved},NOW)
    euro_row=next(x for x in rows if x["source"]=="Eurostat · consumo")
    assert euro_row["attempt_basis"]=="monthly_background"
    assert euro_row["attempt_http_status"]==503

def test_monthly_worker_runs_without_network_or_inventory_tasks(tmp_path,monkeypatch):
    store=Store(tmp_path/"db.sqlite3")
    monkeypatch.setattr(ops,"network_allowed",lambda:True)
    called=[]
    monkeypatch.setattr(r,"recover",lambda store,work,**kw:called.append(work))
    job=ops.schedule(store,None,NOW,sources=(),monthly=True)
    job.result(timeout=5)
    assert called==[("eurostat","arera")]

def test_rejoin_new_price_without_duplicate_fields_or_volume_loss(monkeypatch):
    original=combine(balance(),prices("80"))
    updated=prices("88.36")
    state={ls.BUNDLES:{"monthly":original}}
    monkeypatch.setattr(ls,"load_components",lambda *a,**k:{"eurostat":(None,ValueError("fixture")),"arera":(updated,None)})
    assert ls.refresh(state,None,NOW,["monthly"],clock=lambda:NOW)
    b=state[ls.BUNDLES]["monthly"]
    assert b.origin.fields.count("price_eur_mwh")==1
    assert Decimal(b.rows.iloc[-1].price_eur_mwh)==Decimal('88.36')
    assert inspect(b,NOW).usable.loc[pd.Timestamp('2026-10-01'),'price_eur_mwh']==88.36
    assert b.rows.demand_gwh.tolist()==original.rows.demand_gwh.tolist()
    assert b.origin.retrieved_at==original.origin.retrieved_at
    assert b.origin.companions==(updated.source,)
    assert state[ls.STATUS]["sources"]["eurostat"]["outcome"]=="failed"

def test_monthly_success_does_not_repeat_within_interval(tmp_path,monkeypatch):
    store=Store(tmp_path/"db.sqlite3")
    monkeypatch.setattr(r.eurostat,"load",lambda *a,**k:balance())
    monkeypatch.setattr(r.mensile,"load_arera",lambda *a,**k:prices())
    saved=r.recover(store,("eurostat","arera"),clock=lambda:NOW)
    assert all(v["outcome"]=="acquired" for v in saved.values())
    assert not r.plan(store,NOW+timedelta(minutes=30))
    assert r.plan(store,NOW+timedelta(hours=8))==("eurostat",)
    assert r.plan(store,NOW+timedelta(minutes=2),force=True)==("eurostat","arera")


def test_cache_hit_does_not_restart_monthly_freshness_clock(tmp_path):
    import json
    store=Store(tmp_path/"db.sqlite3")
    saved={"eurostat":{"at":NOW.isoformat(),"outcome":"cached",
                       "acquired":(NOW-timedelta(hours=7)).isoformat()},
           "arera":{"at":NOW.isoformat(),"outcome":"acquired"}}
    store.cache(r.JOURNAL,NOW.isoformat(),json.dumps(saved))
    assert not r.plan(store,NOW+timedelta(minutes=30))
    assert r.plan(store,NOW+timedelta(hours=1))==("eurostat",)
    saved["eurostat"]["acquired"]=(NOW-timedelta(hours=9)).isoformat()
    store.cache(r.JOURNAL,NOW.isoformat(),json.dumps(saved))
    assert not r.plan(store,NOW)
    assert not r.plan(store,NOW+timedelta(minutes=1))
    assert r.plan(store,NOW+timedelta(hours=1))==("eurostat",)


def test_monthly_cache_policy_changes_at_month_boundary(tmp_path):
    import json
    store=Store(tmp_path/"db.sqlite3")
    at=datetime(2026,12,1,3,50,tzinfo=timezone.utc)
    acquired=datetime(2026,11,30,19,31,tzinfo=timezone.utc)
    saved={"eurostat":{"at":at.isoformat(),"acquired":acquired.isoformat(),"outcome":"cached","latest":"2026-10-01"},
           "arera":{"at":at.isoformat(),"outcome":"acquired","latest":"2026-11-01"}}
    store.cache(r.JOURNAL,at.isoformat(),json.dumps(saved))
    assert not r.plan(store,datetime(2026,12,1,8,27,tzinfo=timezone.utc))
    assert r.plan(store,acquired+timedelta(hours=24))==("eurostat",)
    assert r.plan(store,at+timedelta(hours=24))==("eurostat","arera")


def test_monthly_rate_limits_and_server_retry_after_survive_restart(tmp_path):
    import json
    store=Store(tmp_path/"db.sqlite3")
    saved={name:{"at":NOW.isoformat(),"outcome":"failed","http_status":429,"retry_after_seconds":43200}
           for name in ("eurostat","arera")}
    store.cache(r.JOURNAL,NOW.isoformat(),json.dumps(saved))
    restored=Store(store.path)
    assert not r.plan(restored,NOW+timedelta(hours=7),force=True)
    assert r.plan(restored,NOW+timedelta(hours=12),force=True)==("eurostat","arera")
    for row in saved.values():row.pop("retry_after_seconds")
    store.cache(r.JOURNAL,NOW.isoformat(),json.dumps(saved))
    assert not r.plan(restored,NOW+timedelta(hours=1))
    assert r.plan(restored,NOW+timedelta(hours=6))==("eurostat","arera")
