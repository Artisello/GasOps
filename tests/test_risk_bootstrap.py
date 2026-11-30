from datetime import datetime,timezone
import json
import numpy as np
import pandas as pd
import pytest

from gasops_app.data import frame_bundle,utc_starts
from gasops_app.models import Origin,Provider,Kind
from gasops_app.quality import inspect
from gasops_app.risk_bootstrap import build,FIELDS
from gasops_app.risk import simulate,RiskSettings,tail_metrics,ForecastErrorPosterior
from gasops_app.risk_view import compare_stress,Stress

NOW=datetime(2026,11,29,12,tzinfo=timezone.utc)
END="2026-10-01"


def fixture(n=72,missing=(),name="Eurostat · Italia",price_name="ARERA · CMEM,m",
            failed=False,price_at=NOW):
    dates=pd.date_range(end=END,periods=n,freq="MS")
    t=np.arange(n,dtype=float)
    rows=pd.DataFrame({"period":dates.strftime("%Y-%m-%d"),
        "timestamp_utc":[x.isoformat() for x in utc_starts(dates,"monthly")],
        "energy_unit":"GWh","price_unit":"EUR/MWh","source_flag":"",
        "demand_gwh":1000+100*np.sin(t/4)+3*t,
        "supply_gwh":1050+120*np.cos(t/5)+2*t,
        "price_eur_mwh":40+10*np.sin(t/3)+t/4})
    for day in missing:rows.loc[rows.period==day,list(FIELDS)]=np.nan
    price=Provider(name=price_name,kind=Kind.HISTORICAL,fields=("price_eur_mwh",),
                   retrieved_at=price_at,description="synthetic test fixture",refresh_failed=failed)
    origin=Origin(name=name,kind=Kind.HISTORICAL,grain="monthly",fields=FIELDS,
                  retrieved_at=NOW,description="synthetic test fixture",companions=(price,))
    b=frame_bundle(rows,origin)
    return b,inspect(b,NOW).usable


def test_exact_calendar_and_preserved_joint_triples():
    b,f=fixture()
    h=build(b,f,NOW,END)
    assert len(h.dates)==h.expected==60
    m=pd.Timestamp(h.dates[0]);y=m-pd.DateOffset(months=12);p=m-pd.DateOffset(months=1)
    assert h.shocks[0]==pytest.approx((f.at[m,FIELDS[0]]/f.at[y,FIELDS[0]]-1,
                                       f.at[m,FIELDS[1]]/f.at[y,FIELDS[1]]-1,
                                       f.at[m,FIELDS[2]]-f.at[p,FIELDS[2]]))
    assert h.metadata()["source_sha256"]==b.fingerprint
    assert len(h.metadata()["shock_sha256"])==64
    json.dumps(h.metadata(),allow_nan=False)


def test_missing_month_not_bridged_or_zero_filled():
    b,f=fixture(missing=("2024-02-01",))
    h=build(b,f,NOW,END)
    assert h.expected==60 and len(h.dates)==57
    assert not {"2024-02-01","2024-03-01","2025-02-01"}.intersection(h.dates)


def test_later_values_cannot_change_earlier_shocks():
    b,f=fixture()
    end="2026-06-01"
    first=build(b,f,NOW,end)
    altered=f.copy()
    altered.loc["2026-07-01":,list(FIELDS)]=1e6
    second=build(b,altered,NOW,end)
    assert first.shocks==second.shocks
    assert first.metadata()["shock_sha256"]==second.metadata()["shock_sha256"]


@pytest.mark.parametrize("kwargs",[{"n":30},{"name":"Eurostat · Germania"},
    {"price_name":"Other price"},{"failed":True},
    {"price_at":datetime(2026,12,1,tzinfo=timezone.utc)}])
def test_unqualified_history_abstains(kwargs):
    b,f=fixture(**kwargs)
    with pytest.raises(ValueError):build(b,f,NOW,END)


def test_bootstrap_exact_support_and_seeded_row_pairing():
    b,f=fixture()
    h=build(b,f,NOW,END)
    s=RiskSettings(simulations=10000,seed=12)
    r=simulate(1000,1000,40,s,joint_history=h)
    v=h.values()
    idx=np.random.default_rng(s.seed).integers(0,len(v),size=s.simulations)
    expected=1000*(1+v[idx,1])-1000*(1+v[idx,0])
    np.testing.assert_array_equal(r.gap,expected)
    loss=np.maximum(-expected,0)*1000*np.maximum(40+v[idx,2],0)
    np.testing.assert_array_equal(r.loss,loss)
    original=np.maximum(1000*(1+v[:,0])-1000*(1+v[:,1]),0)
    e=r.summary["historical_bootstrap"]
    assert e["n"]==60 and e["distinct_history_rows_drawn"]<=60
    assert e["evt_deficit"]["n"]==e["evt_gross_cost"]["n"]==60
    assert e["evt_deficit"]["status"]=="insufficient_history"
    assert e["evt_gross_cost"]["estimates"] is None
    assert e["exact_empirical_deficit"]["99"]["historical_tail_support"]=="insufficient"
    assert e["exact_empirical_deficit"]["99"]["tail_sample_mass"]==pytest.approx(.6)
    assert e["exact_empirical_deficit"]["99"]["cvar"]==tail_metrics(original,.99)["cvar"]
    assert r.summary==simulate(1000,1000,40,s,joint_history=h).summary
    json.dumps(r.summary,allow_nan=False)


def test_paired_stress_and_no_double_uncertainty():
    b,f=fixture();h=build(b,f,NOW,END)
    s=RiskSettings()
    r,base=compare_stress(1000,1000,None,s,Stress(demand_pct=10,supply_pct=-10),joint_history=h)
    assert r.loss is None and r.summary["historical_bootstrap"]["exact_empirical_gross_cost"] is None
    assert r.summary["probability_deficit"]>=base["probability_deficit"]
    assert r.summary["historical_bootstrap"]["shock_sha256"]==base["historical_bootstrap"]["shock_sha256"]
    with pytest.raises(ValueError):simulate(1000,1000,40,s,joint_history=h,demand_sd=5)
    with pytest.raises(ValueError):simulate(1000,1000,40,s,joint_history=h,demand_posterior=ForecastErrorPosterior(25,1,2))


def test_bootstrap_ui_uses_existing_workspace_and_preserves_no_recompute(monkeypatch,tmp_path):
    from streamlit.testing.v1 import AppTest
    from gasops_app import risk_page
    b,_=fixture()
    monkeypatch.setenv("GASOPS_STATE_DIR",str(tmp_path))
    monkeypatch.setattr(risk_page,"utc_now",lambda:NOW)
    monkeypatch.setattr("gasops_app.gme_market.api_configured",lambda:False)
    app=AppTest.from_string("from gasops_app.risk_page import risk_page\nrisk_page()",default_timeout=30)
    app.session_state["active_bundle"]=b
    app.run()
    assert not app.exception
    app.radio(key="risk_joint_method").set_value("Bootstrap storico congiunto").run()
    assert not app.exception
    next(x for x in app.button if x.label=="Esegui simulazione").click().run()
    assert not app.exception
    r=app.session_state[risk_page.RISK_WORKSPACE_KEY]["result"].summary
    assert r["historical_bootstrap"]["n"]==60
    assert r["inputs"]["shock_family"]=="historical_bootstrap"
    assert r["gross_cost_tail_eur"] is not None
    app.radio(key="risk_confidence").set_value("99").run()
    assert not app.exception
    assert app.session_state[risk_page.RISK_WORKSPACE_KEY]["result"].summary==r
    assert any("Coda storica insufficiente" in w.value for w in app.warning)
