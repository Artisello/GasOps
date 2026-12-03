"""Synthetic native CSV transport; never query UNMIG in regression tests."""
import csv
from datetime import datetime, timedelta, timezone
from io import StringIO

import pytest

from gasops_app import mase_archive as m, monthly_recovery as recovery, public_data
from gasops_app.assistant_lookup import mase_context
from gasops_app.store import Store

NOW = datetime(2026, 12, 3, 12, tzinfo=timezone.utc)
INDEX = '''Produzione nazionale di gas naturale (Sm³)
Dati al 31 agosto 2026 – aggiornamento del 27 ottobre 2026
<a href="/wp-content/uploads/dati/produzione/produzione-2026.csv">CSV</a>
<a href="https://creativecommons.org/licenses/by/4.0/">CC BY 4.0</a>'''
KEY = m.NATIVE_PREFIX + "2026-10-27:2026-08-31"


def native(*, value=10):
    out = StringIO()
    writer = csv.writer(out, delimiter=";")
    writer.writerow(m.NATIVE_FIELDS)
    for year in range(2004, 2027):
        for area in ("Terra", "Mare"):
            amounts = [value if year < 2026 or month <= 8 else 0 for month in range(1, 13)]
            writer.writerow(["Gas",year,area,"synthetic", "Test", "Test",*amounts,sum(amounts)])
    return out.getvalue()


def parse(text, **kw):
    return m.parse_native(text,NOW,coverage_to="2026-08-31",publication_date="2026-10-27",**kw)


def test_native_units_cutoff_totals_and_civil_months():
    result = parse(native())
    assert len(result["rows"]) == 816
    assert result["latest"] == "2026-08"
    for period in ("2026-03", "2026-08"):
        rows = [r for r in result["rows"] if r["period"] == period]
        assert {r["geography"]:r["value"] for r in rows} == {"IT":"20", "IT:onshore":"10", "IT:offshore":"10"}
        assert all(r["unit"]=="Sm3" and r["grain"]=="month" and r["gas_day"] is None for r in rows)
    march = next(r for r in result["rows"] if r["period"] == "2026-03")
    assert (march["period_from"],march["period_to"]) == ("2026-03-01","2026-04-01")
    assert not any(r["period"]>"2026-08" for r in result["rows"])
    assert all(r["publication_date"]=="2026-10-27" and r["retrieved_at"]==NOW.isoformat() for r in result["rows"])
    assert parse(native(value=0))["rows"][0]["value"] == "0"  # genuine published zero


@pytest.mark.parametrize("change", [
    lambda text:text.replace("Minerale;Anno", "Fuel;Anno"),
    lambda text:text + text.splitlines()[1] + "\n",
    lambda text:text.replace(";Terra;", ";Land;", 1),
    lambda text:text.replace(";10;", ";;", 1),
    lambda text:text.replace(";10;", ";-1;", 1),
    lambda text:text.replace(";10;", ";1.0;", 1),
    lambda text:text.replace(";120\r", ";121\r", 1),
    lambda text:text.replace("Gas;2004;Terra;synthetic;Test;Test;", "Gas;2027;Terra;synthetic;Test;Test;", 1),
    lambda text:"\n".join(text.splitlines()[:-1]),
    lambda text:text.replace(";0;0;0;0;80", ";1;0;0;0;81"),
])
def test_rejects_bad_schema_duplicates_missing_conflicts_and_unpublished_values(change):
    with pytest.raises(ValueError):
        parse(change(native()))


@pytest.mark.parametrize("text", [INDEX.replace("31 agosto", "30 agosto"),
    INDEX.replace("27 ottobre 2026", "27 ottobre 2027"),
    INDEX.replace("produzione-2026", "produzione-2025"),
    INDEX.replace("/wp-content/", "https://untrusted.example/wp-content/"),
    INDEX.replace("creativecommons.org", "other.example")])
def test_index_requires_verified_dates_official_csv_and_licence(text):
    with pytest.raises(ValueError):
        m.parse_index(text,NOW)


class Response:
    def __init__(self,text,status=200):
        self.content=text.encode("utf-8");self.status_code=status;self.headers={}
    def __enter__(self):return self
    def __exit__(self,*args):pass
    def raise_for_status(self):
        if self.status_code != 200:
            import requests
            raise requests.HTTPError(response=self)
    def iter_content(self,*args,**kw):yield self.content


def test_loader_ttl_persistence_revisions_recovery_and_ai(tmp_path,monkeypatch):
    store=Store(tmp_path/"state.sqlite3")
    clock=[NOW]
    monkeypatch.setattr(public_data,"utc_now",lambda:clock[0])
    monkeypatch.setattr(m,"utc_now",lambda:clock[0])
    calls=[]
    raw=[native()]
    def get(url,**kw):
        calls.append(url)
        return Response(INDEX if url==m.MASE_SOURCE else raw[0])
    monkeypatch.setattr(public_data.requests,"get",get)
    first=m.load_native(store)
    assert not first["cached"] and len(calls)==2
    assert m.load_native(Store(store.path))["cached"] and len(calls)==2
    clock[0]+=timedelta(days=1)
    raw[0]=native(value=11)
    revised=m.load_native(store)
    assert revised["digest"] != first["digest"] and len(calls)==4
    active=m.observations(store)
    rows=[r for r in active if r["period"]=="2026-08"]
    assert len(rows)==3 and len({(r["period"],r["geography"]) for r in active if r["grain"]=="month"})==816
    total=next(r for r in rows if r["geography"]=="IT")
    assert total["value"]=="22" and total["revisions"][0]["old_value"]=="20"
    answer=mase_context("MASE agosto 2026",store=Store(store.path))
    assert answer["values"]["Produzione nazionale"]["value"]==22
    assert answer["grain"]=="mese" and answer["publication_date"]=="2026-10-27"
    assert answer["acquired"]==clock[0].isoformat() and answer["revisions"]["IT"]
    assert mase_context("MASE settembre 2026",store=store)["status"]=="unavailable"
    calls.clear()
    def broken(*a,**kw):
        import requests
        calls.append("failure")
        raise requests.Timeout()
    monkeypatch.setattr(public_data.requests,"get",broken)
    clock[0]+=timedelta(days=1)
    saved=recovery.recover(store,("unmig",),clock=lambda:clock[0])
    assert saved["unmig"]["outcome"]=="failed" and saved["unmig"]["reason_code"]=="timeout"
    assert mase_context("MASE agosto 2026",store=store)["refresh_failed"]
    assert "unmig" not in recovery.plan(store,clock[0]+timedelta(minutes=30))
    assert "unmig" in recovery.plan(store,clock[0]+timedelta(hours=1))
    with public_data.cached_only():
        fallback=m.load_native(Store(store.path))
    assert fallback["cached"] and fallback["acquired"]==revised["acquired"]
    assert len(m.native_snapshots(store))==2 and len(calls)==1


def test_bad_publication_never_overwrites_good_cache(tmp_path,monkeypatch):
    store=Store(tmp_path/"state.sqlite3")
    store.cache(KEY,NOW.isoformat(),native())
    monkeypatch.setattr(public_data,"utc_now",lambda:NOW+timedelta(days=1))
    monkeypatch.setattr(m,"utc_now",lambda:NOW+timedelta(days=1))
    monkeypatch.setattr(public_data.requests,"get",lambda url,**kw:Response(INDEX if url==m.MASE_SOURCE else "changed;schema\nx;y"))
    result=m.load_native(store)
    assert result["failed"] and store.cached(KEY)[1]==native()


def test_scheduler_accounts_unmig_success_without_repeating(tmp_path,monkeypatch):
    store=Store(tmp_path/"state.sqlite3")
    monkeypatch.setattr(m,"load_native",lambda *a,**kw:parse(native()))
    saved=recovery.recover(store,("unmig",),clock=lambda:NOW)
    assert saved["unmig"]["outcome"]=="acquired" and saved["unmig"]["records"]==816
    assert "unmig" not in recovery.plan(Store(store.path),NOW+timedelta(hours=23))
    assert "unmig" in recovery.plan(Store(store.path),NOW+timedelta(hours=24))


def test_repeated_values_do_not_create_editions_and_retention_is_bounded(tmp_path,monkeypatch):
    store=Store(tmp_path/"state.sqlite3")
    clock=[NOW]
    monkeypatch.setattr(public_data,"utc_now",lambda:clock[0])
    monkeypatch.setattr(m,"utc_now",lambda:clock[0])
    value=[10]
    monkeypatch.setattr(public_data.requests,"get",lambda url,**kw:Response(INDEX if url==m.MASE_SOURCE else native(value=value[0])))
    m.load_native(store)
    clock[0]+=timedelta(days=1)
    m.load_native(store)
    assert len(m.native_snapshots(store))==1
    for amount in range(11,21):
        value[0]=amount
        clock[0]+=timedelta(days=1)
        m.load_native(store)
    assert 1<len(m.native_snapshots(store))<=7
    rows=[r for r in m.observations(store) if r["period"]=="2026-08" and r["geography"]=="IT"]
    assert len(rows)==1 and rows[0]["value"]=="40"


def test_older_index_cannot_roll_back_a_valid_newer_edition(tmp_path,monkeypatch):
    store=Store(tmp_path/"state.sqlite3")
    store.cache(KEY,NOW.isoformat(),native())
    old=INDEX.replace("27 ottobre", "26 ottobre")
    calls=[]
    monkeypatch.setattr(public_data.requests,"get",lambda url,**kw:(calls.append(url) or Response(old)))
    result=m.load_native(store,refresh=True)
    assert result["failed"] and result["publication_date"]=="2026-10-27"
    assert calls==[m.MASE_SOURCE]
