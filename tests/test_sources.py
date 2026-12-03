from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import math

import pandas as pd
import pymupdf
import pytest
import requests

from gasops_app import eurostat
from gasops_app.agents import Assumptions, MarketContext, RegulationArguments, regulation_result
from gasops_app.data import jrc_archive
from gasops_app.mensile import combine, load_monthly, parse_arera
from gasops_app.models import Kind, utc_now
from gasops_app.public_data import SourceUnavailable
from gasops_app.quality import inspect
from gasops_app.regulatory import Library, NETWORK, PIOMBINO
from gasops_app.store import Store
from gasops_app.workflow import run_workflow
from gasops_app.models import Agent


def test_pdf_retrieval_preserves_original_page():
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((50, 80), "Infrastructure index")
        pdf.new_page().insert_text((50, 80), "Calibration tolerance for metering equipment is audited annually.")
        content = pdf.tobytes()
    library = Library((("Technical annex.pdf", content), ("Broken.pdf", b"junk")))
    matches = library.search("calibration tolerance metering")
    assert matches[0].is_pdf
    assert matches[0].citation.page == 2
    assert "audited annually" in matches[0].citation.evidence
    assert library.documents[matches[0].citation.document].render(2).startswith(b"\x89PNG")
    assert library.errors
    assert not library.search("xyzzzunrelatedtoken")


def test_reviewed_edition_evidence_for_definition_and_exactly_seven_days():
    library = Library()
    definition = regulation_result(library, RegulationArguments(query="Come è definito il bilanciamento commerciale?"))
    assert definition.evidence[0].document == NETWORK and definition.evidence[0].page == 358
    notice = regulation_result(library, RegulationArguments(query="Cosa accade con un preavviso di sette giorni?"))
    assert notice.status == "review"
    gap = next(item for item in notice.findings if item.id == "notice-7")
    assert {(cite.document, cite.page) for cite in gap.citations} == {(PIOMBINO, 103), (PIOMBINO, 104)}
    assert "coefficient" not in notice.values


def _payload() -> dict:
    # A time-first layout exercises JSON-stat strides rather than relying on publisher axis order.
    balance_codes = tuple(reversed(eurostat.SERIES))
    months = (
        {"IC_OBS": 3600, "IC_CAL_MG": 3600, "IMP": 3780, "EXP": 180, "IPRD": 180, "STK_CHG_MG": 180},
        {"IMP": 1800, "EXP": 180, "IPRD": 360, "STK_CHG_MG": -360},
        {"IC_OBS": 7200, "IC_CAL_MG": 7200, "IMP": 7380, "EXP": 180, "IPRD": 720, "STK_CHG_MG": 720},
    )
    return {
        "source": "ESTAT", "class": "dataset", "updated": "2026-11-12T23:00:00+0100",
        "id": ["time", *eurostat.PARAMETERS, "nrg_bal"], "size": [3, 1, 1, 1, 1, len(balance_codes)],
        "dimension": {
            **{name: {"category": {"index": {code: 0}}} for name, code in eurostat.PARAMETERS.items()},
            "time": {"category": {"index": {"2026-08": 0, "2026-09": 1, "2026-10": 2}}},
            "nrg_bal": {"category": {"index": {code: i for i, code in enumerate(balance_codes)}}},
        },
        "value": {str(i * len(balance_codes) + j): month[code]
                  for i, month in enumerate(months) for j, code in enumerate(balance_codes) if code in month},
        "status": {str(2 * len(balance_codes) + balance_codes.index("IC_OBS")): "p"},
    }


def test_eurostat_sparse_periods_units_and_provisional_status():
    publication = datetime(2026, 11, 17, tzinfo=timezone.utc)
    result = eurostat.parse(_payload(), publication)
    assert result.origin.kind == Kind.HISTORICAL
    assert result.origin.grain == "monthly"
    assert result.rows["demand_gwh"].tolist() == ["1000.0", "", "2000.0"]
    assert result.rows["net_imports_gwh"].tolist() == [1000.0, 450.0, 2000.0]
    assert result.rows["stock_change_gwh"].tolist() == [50.0, -100.0, 200.0]
    assert result.rows["storage_gwh"].tolist() == [0.0, 100.0, 0.0]
    assert result.rows["source_flag"].tolist() == ["", "", "p"]
    assert result.rows["timestamp_utc"].str.endswith("+00:00").all()
    invalid = _payload()
    invalid["dimension"]["unit"] = {"category": {"index": {"MIO_M3": 0}}}
    with pytest.raises(ValueError, match="unit"):
        eurostat.parse(invalid, publication)


def test_eurostat_dense_cells_array_categories_and_global_status():
    raw=_payload()
    expected=eurostat.parse(raw,utc_now())
    size=math.prod(raw["size"])
    raw["value"]=[raw["value"].get(str(i)) for i in range(size)]
    raw["status"]="p"
    for dim in raw["dimension"].values():
        dim["category"]["index"]=[k for k,v in sorted(dim["category"]["index"].items(),key=lambda x:x[1])]
    result=eurostat.parse(raw,utc_now())
    assert result.rows.demand_gwh.tolist()==expected.rows.demand_gwh.tolist()
    assert result.rows.source_flag.eq("p").all()
    assert result.origin.latest_period=="2026-10-01"
    assert result.origin.published_at==expected.origin.published_at


@pytest.mark.parametrize("defect",["bool_size","duplicate_index","outside_cell","short_values","bad_status","wrong_root"])
def test_eurostat_rejects_malformed_cube_before_caching(defect):
    raw=_payload()
    if defect=="bool_size":raw["size"][1]=True
    elif defect=="duplicate_index":raw["dimension"]["time"]["category"]["index"]=["2026-08"]*3
    elif defect=="outside_cell":raw["value"]["9999"]=1
    elif defect=="short_values":raw["value"]=[1]
    elif defect=="bad_status":raw["status"]={"0":123}
    else:raw=[]
    with pytest.raises(ValueError):eurostat.parse(raw,utc_now())


def test_eurostat_latest_period_ignores_trailing_missing_demand():
    raw=_payload()
    index=raw["dimension"]["nrg_bal"]["category"]["index"]["IC_OBS"]
    raw["value"].pop(str(2*len(eurostat.SERIES)+index))
    assert eurostat.parse(raw,utc_now()).origin.latest_period=="2026-08-01"


def test_eurostat_async_response_is_deferred_and_fractional_timestamp_preserved():
    with pytest.raises(ValueError) as error:
        eurostat.parse({"warning":{"status":413,"label":"ASYNCHRONOUS_RESPONSE. Try later."}},utc_now())
    assert error.value.diagnostic_code=="deferred"
    raw=_payload();raw["updated"]="2026-11-12T22:00:00.123Z"
    assert eurostat.parse(raw,utc_now()).origin.published_at.microsecond==123000
    raw["updated"]="2026-11-12T22:00:00"
    with pytest.raises(ValueError):eurostat.parse(raw,utc_now())


def test_eurostat_unavailable_keeps_verified_cache_and_never_substitutes(monkeypatch, tmp_path):
    def fail(*args, **kwargs):
        raise requests.Timeout()

    monkeypatch.setattr(requests, "get", fail)
    store = Store(tmp_path / "test.sqlite3")
    with pytest.raises(SourceUnavailable):
        eurostat.load(store)

    fetched = utc_now() - timedelta(days=2)
    store.cache(eurostat.CACHE_KEY, fetched.isoformat(), json.dumps(_payload()))
    result = eurostat.load(store, refresh=True)
    assert result.origin.cached and result.origin.refresh_failed
    assert result.origin.retrieved_at == fetched
    assert result.origin.kind == Kind.HISTORICAL


def _arera_html() -> str:
    return """<table><tr><td>2026</td><td>Euro/MWh</td><td>Euro/GJ</td><td>Euro/Smc*</td></tr>
      <tr><td>novembre</td><td>91,25</td><td></td><td></td></tr>
      <tr><td>ottobre</td><td><span>88,3585</span></td><td></td><td></td></tr>
      <tr><td>settembre</td><td>—</td><td></td><td></td></tr>
      <tr><td>2025</td><td></td><td></td><td></td></tr>
      <tr><td>dicembre</td><td>31,10</td><td></td><td></td></tr></table>"""


def test_arera_reads_the_published_unit_and_joins_exact_months():
    fetched = utc_now()
    prices = parse_arera(_arera_html(), fetched)
    assert prices.rows["2026-10-01"] == Decimal("88.3585")
    assert prices.rows["2025-12-01"] == Decimal("31.10")
    assert "2026-09-01" not in prices.rows
    assert prices.source.latest_period == "2026-11-01"
    joined = combine(eurostat.parse(_payload(), fetched), prices)
    usable = inspect(joined, fetched).usable
    assert joined.origin.companions == (prices.source,)
    assert usable.at[pd.Timestamp("2026-10-01"), "price_eur_mwh"] == 88.3585
    assert pd.isna(usable.at[pd.Timestamp("2026-09-01"), "price_eur_mwh"])
    assert usable.at[pd.Timestamp("2026-08-01"), "demand_gwh"] == 1000.0
    assert len(joined.rows) == 3
    with pytest.raises(ValueError, match="EUR/MWh"):
        parse_arera(_arera_html().replace("Euro/MWh", "Euro/Smc"), fetched)


def test_arera_repeated_tables_are_idempotent_but_conflicts_rejected():
    html=_arera_html()
    assert parse_arera(html+html,utc_now()).rows==parse_arera(html,utc_now()).rows
    with pytest.raises(ValueError,match="duplicato"):
        parse_arera(html+html.replace("88,3585","88,3586"),utc_now())


def test_arera_unit_column_order_and_separate_year_header():
    html='''<table><tr><th>Anno</th><th>Euro/GJ</th><th>Euro/Smc*</th><th>EUR / MWh</th></tr>
    <tr><td>2026</td><td></td><td></td><td></td></tr>
    <tr><td>novembre</td><td>25,0342</td><td>0,9643</td><td>90,1233</td></tr></table>'''
    result=parse_arera(html,utc_now())
    assert result.rows=={"2026-11-01":Decimal("90.1233")}
    assert result.source.published_at is None


def test_price_failure_preserves_actual_eurostat_without_filling(monkeypatch, tmp_path):
    source = eurostat.parse(_payload(), utc_now())

    def unavailable(*args, **kwargs):
        raise SourceUnavailable()

    monkeypatch.setattr("gasops_app.mensile.load_arera", unavailable)
    monkeypatch.setattr(eurostat, "load", lambda *_args, **_kwargs: source)
    bundle, warning = load_monthly(Store(tmp_path / "feeds.sqlite3"))
    assert bundle is source and warning.startswith("Prezzo ARERA")
    assert not bundle.origin.companions
    assert bundle.rows["price_eur_mwh"].eq("").all()


def test_offline_jrc_series_and_explicit_simulated_scenario():
    bundle = jrc_archive()
    assert bundle.origin.archive and bundle.origin.kind == Kind.HISTORICAL
    assert len(bundle.rows) == 2557
    assert bundle.rows["period"].iloc[0] == "2015-01-01"
    assert bundle.rows["period"].iloc[-1] == "2021-12-31"
    assert bundle.rows["demand_gwh"].iloc[-1] == 2227.698
    context = MarketContext(bundle, "Seasonal regression", utc_now())
    result = run_workflow(context, Library(), Assumptions(), "Cosa succede se la domanda aumenta del 10%?")
    assert not any(item.id == "stale" for item in result.findings)
    stress = result.results[Agent.SCENARIO]
    assert stress.values["baseline_kind"] == Kind.SYNTHETIC.value
    assert stress.evidence[0].document == "Italia · Dati di esempio"
    assert stress.values["kind"] == Kind.SIMULATION.value
    assert "non dati osservati" in stress.summary


def test_eurostat_germany_validates_geo_and_uses_separate_cache(monkeypatch):
    from datetime import timezone
    payload=_payload()
    payload["dimension"]["geo"]["category"]["index"]={"DE":0}
    now=datetime(2026,11,17,tzinfo=timezone.utc)
    result=eurostat.parse(payload,now,geo="DE")
    assert result.origin.name=="Eurostat · Germania"
    assert not result.origin.companions and "price_eur_mwh" not in result.origin.fields
    with pytest.raises(ValueError,match="geo"):
        eurostat.parse(payload,now)
    calls=[]
    def retrieve(store,**kwargs):
        calls.append(kwargs)
        return kwargs["parse"](json.dumps(payload),now)
    monkeypatch.setattr(eurostat,"retrieve",retrieve)
    assert eurostat.load(None,geo="DE").origin.name=="Eurostat · Germania"
    assert calls[0]["params"]["geo"]=="DE" and calls[0]["key"]!=eurostat.CACHE_KEY


def test_foreign_market_question_never_runs_italian_tools(monkeypatch):
    from gasops_app import country_analysis as country
    payload=_payload()
    payload["dimension"]["geo"]["category"]["index"]={"DE":0}
    now=datetime(2026,11,17,tzinfo=timezone.utc)
    bundle=eurostat.parse(payload,now,geo="DE")
    assert country.requested_country("Il mercato del gas tedesco in che situazione è?")=="DE"
    assert country.requested_country("Come vanno gli stoccaggi tedeschi?")=="DE"
    assert country.requested_country("Mercato del gas in Italia e Germania")=="unsupported"
    monkeypatch.setattr(country.eurostat,"load",lambda store,*,geo:bundle if geo=="DE" else pytest.fail("wrong country"))
    report=country.country_report(None,"Il mercato del gas tedesco in che situazione è?","DE",
                                  "Seasonal regression",None,include_gie=False,clock=lambda:now)
    assert report.source.name=="Eurostat · Germania"
    assert set(report.results)=={Agent.QUALITY,Agent.MARKET}
    assert report.results[Agent.MARKET].values["price_eur_mwh"] is None
    assert "PSV medio" not in report.results[Agent.MARKET].summary
    def fail(*a,**k):raise SourceUnavailable("Unavailable")
    monkeypatch.setattr(country.eurostat,"load",fail)
    missing=country.country_report(None,"Mercato tedesco","DE","Seasonal regression",None,clock=lambda:now)
    assert missing.assumptions["scope_unavailable"] and not missing.results


def test_health_hydrates_independent_monthly_sources_without_network(tmp_path,monkeypatch):
    from gasops_app.source_health import session_health
    from gasops_app.mensile import ARERA_CACHE
    from gasops_app.public_data import network_allowed
    now=datetime(2026,11,18,12,tzinfo=timezone.utc)
    at=now-timedelta(hours=2)
    store=Store(tmp_path/"sources.sqlite3")
    monkeypatch.setattr(requests,"get",lambda *a,**k:pytest.fail("Unexpected network request"))
    store.cache(ARERA_CACHE,at.isoformat(),_arera_html())
    state={}
    rows=session_health(state,now,store=store)
    assert rows[0]["valid"]==0 and rows[1]["valid"]==1
    assert rows[1]["latest"]=="2026-10-01"
    assert rows[1]["cached"] and rows[1]["restored_from_cache"]
    assert rows[1]["acquired"]==at.isoformat()
    assert rows[1]["attempt_outcome"]=="not_recorded"
    assert state=={} and network_allowed()
    store.cache(eurostat.CACHE_KEY,at.isoformat(),json.dumps(_payload()))
    rows=session_health(state,now,store=store)
    assert rows[0]["valid"]==2 and rows[0]["restored_from_cache"]
    assert rows[0]["acquired"]==at.isoformat() and rows[1]["valid"]==1
    assert state=={}


def test_health_keeps_session_price_if_persistent_arera_invalid(tmp_path,monkeypatch):
    from gasops_app.source_health import session_health
    from gasops_app.live_sources import BUNDLES
    from gasops_app.mensile import ARERA_CACHE
    now=datetime(2026,11,18,12,tzinfo=timezone.utc)
    previous=now-timedelta(hours=3)
    bundle=combine(eurostat.parse(_payload(),previous),parse_arera(_arera_html(),previous))
    state={BUNDLES:{"monthly":bundle}}
    store=Store(tmp_path/"sources.sqlite3")
    store.cache(eurostat.CACHE_KEY,now.isoformat(),json.dumps(_payload()))
    store.cache(ARERA_CACHE,now.isoformat(),"<html>not a table</html>")
    monkeypatch.setattr(requests,"get",lambda *a,**k:pytest.fail("Unexpected network request"))
    rows=session_health(state,now,store=store)
    assert rows[0]["acquired"]==now.isoformat()
    assert rows[1]["valid"]==1 and rows[1]["acquired"]==previous.isoformat()
    assert state[BUNDLES]["monthly"] is bundle


def test_health_hydration_reuses_monthly_inspection_within_one_render(tmp_path,monkeypatch):
    from gasops_app import live_sources
    from gasops_app.source_health import session_health
    now=datetime(2026,11,18,12,tzinfo=timezone.utc)
    store=Store(tmp_path/"sources.sqlite3")
    store.cache(eurostat.CACHE_KEY,now.isoformat(),json.dumps(_payload()))
    calls=[]
    original=live_sources.inspect
    def counted(bundle,clock):
        if bundle.origin.grain=="monthly":calls.append(bundle)
        return original(bundle,clock)
    monkeypatch.setattr(live_sources,"inspect",counted)
    monkeypatch.setattr(requests,"get",lambda *a,**k:pytest.fail("Unexpected network request"))
    rows=session_health({},now,store=store)
    assert rows[0]["valid"]==2
    assert len(calls)==1
    # Freshness and validation are recomputed in the next render.
    session_health({},now+timedelta(minutes=1),store=store)
    assert len(calls)==2
