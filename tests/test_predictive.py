from datetime import datetime,timezone
import numpy as np
import pandas as pd
import pytest

from gasops_app.predictive import Covariate,evaluate,origin_frame,series_from_rows,HORIZONS
from gasops_app.data import jrc_archive
from gasops_app.quality import inspect


def fixture(n=200):
    idx=pd.date_range("2025-01-01",periods=n,freq="D")
    x=np.arange(n,dtype=float)
    industry=40+np.sin(x/5)
    power=70+np.cos(x/4)*10
    distribution=90+np.sin(x/16)*25
    return pd.DataFrame({"industry_gwh":industry,"power_gwh":power,"distribution_gwh":distribution,
                         "demand_gwh":industry+power+distribution},index=idx)


@pytest.mark.parametrize("h",HORIZONS)
def test_common_dates_and_no_future_labels(h):
    frame=fixture()
    c=Covariate("HDD",pd.Series(np.sin(np.arange(len(frame))/10),index=frame.index),"C","IT","fixture","test")
    r=evaluate(frame,[c],h)
    assert r["test_n"]==28
    assert r["forecast"] is not None
    assert all(pd.Timestamp(p["train_target_end"])<=pd.Timestamp(p["origin"])-pd.Timedelta(2, unit="D") for p in r["records"])
    assert all(p["train_n"]>=45 for p in r["records"])
    assert pd.Timestamp(r["forecast"]["target"])-pd.Timestamp(r["forecast"]["origin"])==pd.Timedelta(h, unit="D")
    assert all(np.isfinite(s["mae"]) for s in r["scores"].values())


def test_lag_features_and_calendar_gaps():
    f=fixture()
    s=pd.Series(np.arange(len(f)),index=f.index)
    c=Covariate("x",s,"TWh","IT","test","test")
    a,ar,multi,last,ref=origin_frame(f,[c],7)
    day=f.index[100]
    assert a.loc[day,"external_0"]==93
    assert a.loc[day,"lag2"]==f.iloc[98]["demand_gwh"]
    assert a.loc[day,"weekly"]==f.iloc[93]["demand_gwh"]
    changed=f.copy()
    changed.loc[day:,"demand_gwh"]*=999
    s2=s.copy();s2.loc[day:]*=999
    b,*_=origin_frame(changed,[Covariate("x",s2,"TWh","IT","test","test")],7)
    pd.testing.assert_series_equal(a.loc[day,multi],b.loc[day,multi])
    gap=f.drop(f.index[98])
    g,*_=origin_frame(gap,[c],7)
    assert pd.isna(g.loc[day,"lag2"])


def test_short_external_no_silent_fallback():
    f=fixture()
    c=Covariate("Terna",f.demand_gwh.tail(14),"GWh","IT","test","test")
    with pytest.raises(ValueError,match="date valutabili"):
        evaluate(f,[c],1)


def test_real_jrc_archive():
    b=jrc_archive()
    f=inspect(b,datetime(2026,11,18,tzinfo=timezone.utc)).usable.tail(730)
    r=evaluate(f,[],1)
    assert r["test_n"]>=14 and r["last_observed"].startswith("2021")


def test_duplicate_external_conflict():
    with pytest.raises(ValueError):
        series_from_rows([{"day":"2025-01-01","v":1},{"day":"2025-01-01","v":2}],"day","v")


def test_backtest_outcomes_available_at_reference():
    f=fixture()
    ref=f.index[-3]
    r=evaluate(f,[],7,ref)
    assert all(pd.Timestamp(p["target"])<=ref-pd.Timedelta(2, unit="D") for p in r["records"])


def test_predictive_page_real_archive_no_api():
    from streamlit.testing.v1 import AppTest
    app=AppTest.from_string("from gasops_app.predictive_page import panel\npanel()",default_timeout=30).run()
    assert not app.exception
    assert app.selectbox(key="predictive_target").value=="Archivio JRC 2015–2021"
    app.button(key="predictive_run").click().run()
    assert not app.exception
    assert not app.error
    assert app.session_state["predictive_study_v1"]["result"]["test_n"]>=14
    assert any("Backtest con dati storici rivisti" in w.value for w in app.warning)
    app.selectbox(key="predictive_horizon").set_value(7).run()
    assert not app.exception
    assert any("Parametri cambiati" in info.value for info in app.info)


def test_srg_diagnostics_in_lab_only_on_request(monkeypatch):
    from streamlit.testing.v1 import AppTest
    from gasops_app import operational_demand_forecast_page as forecast_page
    calls=[]
    monkeypatch.setattr(forecast_page,"panel",lambda store,now:calls.append(True))
    app=AppTest.from_string("from gasops_app.predictive_page import panel\npanel()",default_timeout=30).run()
    assert not app.exception and not calls
    app.checkbox(key="predictive_srg_readout").check().run()
    assert not app.exception and calls==[True]


def test_forecast_reports_actual_training_sample_with_short_covariate():
    frame=fixture(900)
    full=evaluate(frame,[],1)["forecast"]
    cov=Covariate("HDD",frame.demand_gwh.tail(150),"C","IT","fixture","test")
    short=evaluate(frame,[cov],1)["forecast"]
    assert full and short
    assert full["train_n"]>730
    assert 45<=short["train_n"]<=150
    assert short["train_target_first"]>full["train_target_first"]
    assert short["train_target_end"]==full["train_target_end"]


def test_weather_history_uses_actual_demand_span_and_annual_windows(monkeypatch):
    from gasops_app import predictive_sources as sources
    from datetime import date
    now=datetime(2026,12,1,18,tzinfo=timezone.utc)
    idx=pd.date_range("2023-12-01","2026-11-30")
    frame=pd.DataFrame({"demand_gwh":100.},index=idx)
    frame.loc[:"2023-12-31","demand_gwh"]=np.nan
    frame.loc["2026-11-28":,"demand_gwh"]=np.nan
    calls=[]
    def fetch(store,a,b,kind):
        calls.append((a,b,kind))
        return pd.DataFrame({"hdd":8.},index=pd.date_range(a,b)),now,True,False
    monkeypatch.setattr(sources,"fetch",fetch)
    c=sources.historical_weather(None,frame,now)
    assert calls==[(date(2024,1,1),date(2024,12,31),"era5"),
        (date(2025,1,1),date(2025,12,31),"era5"),
        (date(2026,1,1),date(2026,11,24),"era5")]
    assert len(c.values)==1059 and c.values.index.is_unique
    assert "1059/1059" in c.provenance and "06–06" in c.provenance


def test_weather_snapshot_reused_only_when_complete_and_not_future(monkeypatch):
    from gasops_app import predictive_sources as sources
    from datetime import timedelta
    now=datetime(2026,12,1,18,tzinfo=timezone.utc)
    idx=pd.date_range("2026-01-01","2026-11-24")
    frame=pd.DataFrame({"demand_gwh":100.},index=idx)
    snapshot={"frame":pd.DataFrame({"hdd":8.},index=idx),"acquired":now,
              "cached":True,"failed":False}
    calls=[]
    def fetch(store,a,b,kind):
        calls.append(kind)
        return snapshot["frame"],now,False,False
    monkeypatch.setattr(sources,"fetch",fetch)
    assert sources.historical_weather(None,frame,now,snapshot=snapshot).values.eq(8).all()
    assert not calls
    sources.historical_weather(None,frame,now,snapshot={**snapshot,"acquired":now+timedelta(days=1)})
    assert calls==["era5"]


def test_weather_missing_days_are_not_imputed(monkeypatch):
    from gasops_app import predictive_sources as sources
    now=datetime(2026,12,1,18,tzinfo=timezone.utc)
    idx=pd.date_range("2026-01-01","2026-04-30")
    frame=pd.DataFrame({"demand_gwh":100.},index=idx)
    weather=pd.DataFrame({"hdd":8.},index=idx)
    weather.iloc[20,0]=np.nan
    monkeypatch.setattr(sources,"fetch",lambda *a:(weather,now,True,False))
    c=sources.historical_weather(None,frame,now)
    assert c.values.isna().sum()==1 and "119/120" in c.provenance
    monkeypatch.setattr(sources,"fetch",lambda *a:(weather.iloc[1:],now,True,False))
    with pytest.raises(ValueError,match="Copertura"):
        sources.historical_weather(None,frame,now)


@pytest.mark.parametrize("horizon",[1,7])
def test_hdd_ablation_uses_identical_training_and_other_features(horizon):
    from gasops_app import predictive as p
    frame=fixture(250)
    idx=frame.index
    hdd=pd.Series(np.sin(np.arange(len(idx))/9)+8,index=idx)
    hdd.iloc[180]=np.nan
    cov=[Covariate("Other",frame.power_gwh,"GWh","IT","fixture","test"),
         Covariate("HDD",hdd,"C","IT","fixture","test")]
    result=p.evaluate(frame,cov,horizon,hdd_index=1)
    comparison=result["hdd_comparison"]
    features,ar,multi,last,ref=p.origin_frame(frame,cov,horizon)
    eligible=features.dropna(subset=["actual","weekly",*multi])
    without=[k for k in multi if k!="external_1"]
    assert "external_0" in without
    assert comparison["n"]==result["test_n"]
    assert not comparison["operational_skill_verified"]
    for row in result["records"]:
        origin=pd.Timestamp(row["origin"])
        train=eligible.loc[eligible.index<=origin-pd.Timedelta(horizon+p.GAS_LAG,unit="D")]
        point=eligible.loc[[origin]]
        assert row["train_n"]==len(train)
        assert row["ridge_without_hdd"]==pytest.approx(p._fit(train,point,without))
        assert row["bayes_without_hdd"]==pytest.approx(p.posterior_regression(train,point,without)["estimate"])
    for model,with_key,without_key in (("ridge","multivariate","ridge_without_hdd"),
                                        ("bayes","bayesian_multi","bayes_without_hdd")):
        actual=np.array([r["actual"] for r in result["records"]])
        for scenario,key in (("with_hdd",with_key),("without_hdd",without_key)):
            error=np.array([r[key] for r in result["records"]])-actual
            scores=comparison["models"][model][scenario]
            assert scores["mae"]==pytest.approx(np.abs(error).mean())
            assert scores["rmse"]==pytest.approx(np.sqrt(np.mean(error**2)))
            assert scores["wape"]==pytest.approx(100*np.abs(error).sum()/actual.sum())


def test_hdd_ablation_future_weather_cannot_change_earlier_predictions():
    from gasops_app import predictive as p
    frame=fixture(250)
    hdd=pd.Series(np.sin(np.arange(len(frame))/9)+8,index=frame.index)
    make=lambda values:Covariate("HDD",values,"C","IT","fixture","test")
    before=p.evaluate(frame,[make(hdd)],1,hdd_index=0)
    changed=hdd.copy()
    cut=frame.index[-15]
    changed.loc[cut:]+=1000
    after=p.evaluate(frame,[make(changed)],1,hdd_index=0)
    earlier=lambda r:[x for x in r["records"] if pd.Timestamp(x["origin"])<=cut]
    assert earlier(before) and earlier(before)==earlier(after)


def test_hdd_ablation_is_opt_in_and_zero_denominators_are_unavailable():
    from gasops_app import predictive as p
    assert p.evaluate(fixture())["hdd_comparison"] is None
    with pytest.raises(ValueError,match="Indice covariata HDD"):
        p.evaluate(fixture(),hdd_index=0)
    rows=[{"actual":0.,"target":"2026-01-01","train_n":45,
           "multivariate":1.,"ridge_without_hdd":0.,"bayesian_multi":1.,"bayes_without_hdd":0.}]
    result=p._hdd_comparison(rows)
    for scores in result["models"].values():
        assert scores["with_hdd"]["wape"] is None
        assert scores["relative_change_pct"]=={"mae":None,"rmse":None,"wape":None}
