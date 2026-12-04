"""Market calculation: causal direct paths, exposure and derived-cache identity."""
from datetime import datetime,timezone
from pathlib import Path
import json
import numpy as np
import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest
from gasops_app import agents,forecast as f,session,dashboard
from gasops_app.data import synthetic


@pytest.mark.parametrize("grain,n,horizon",[("daily",400,14),("monthly",100,6)])
def test_direct_market_path_tracks_drift_and_preserves_partial_prefix(grain,n,horizon):
    daily=grain=="daily"
    dates=pd.date_range("2018-01-01",periods=n+horizon,freq="D" if daily else "MS")
    t=np.arange(len(dates))
    rate=300+.4*t+20*np.sin(2*np.pi*t/(7 if daily else 12))
    totals=rate*f.exposure(dates,daily)
    train=pd.Series(totals[:n],index=dates[:n]);future=dates[n:]
    path=f._predict(train,future,daily,f.AUTOREGRESSIVE)[0]
    reference=f._baseline(train,future,daily,"Seasonal naive")
    assert np.isfinite(path).all() and (path>=0).all()
    assert not np.allclose(path,reference)
    assert np.mean(abs(path-totals[n:]))<np.mean(abs(reference-totals[n:]))
    np.testing.assert_array_equal(f._predict(train,future[:1],daily,f.AUTOREGRESSIVE)[0],path[:1])
    fit=f.forecast(train,grain,f.AUTOREGRESSIVE,include_horizons=True)
    assert len(fit.points)==horizon and fit.mae is not None
    assert all(p.train_end<p.period for p in fit.backtest)
    assert all(p.lower_80 is None or 0<=p.lower_80<=p.estimate<=p.upper_80 for p in fit.points)


def test_monthly_ridge_uses_daily_rates_across_leap_february():
    dates=pd.date_range("2015-01-01","2024-01-01",freq="MS")
    train=pd.Series(100.*dates.days_in_month,index=dates)
    future=pd.date_range("2024-02-01",periods=6,freq="MS")
    np.testing.assert_allclose(f._predict(train,future,False,f.AUTOREGRESSIVE)[0],100.*future.days_in_month)


@pytest.mark.parametrize("grain,n",[("daily",139),("monthly",40)])
def test_direct_model_withholds_insufficient_pairs_and_missing_recent_inputs(grain,n):
    dates=pd.date_range("2020-01-01",periods=n,freq="D" if grain=="daily" else "MS")
    s=pd.Series(100.,index=dates)
    assert not f.forecast(s,grain,f.AUTOREGRESSIVE).points
    longer=pd.Series(100.,index=pd.date_range(dates[0],periods=400 if grain=="daily" else 100,
                                            freq="D" if grain=="daily" else "MS"))
    longer.iloc[-1]=np.nan
    assert not f.forecast(longer,grain,f.AUTOREGRESSIVE).points


@pytest.mark.parametrize("private",[False,True])
def test_preview_reuses_fit_and_invalidates_only_after_engine_change(monkeypatch,private):
    monkeypatch.setattr(session,"private_access",lambda:private)
    monkeypatch.setattr(session.st,"session_state",{})
    monkeypatch.setattr(session,"utc_now",lambda:datetime(2026,12,4,12,tzinfo=timezone.utc))
    revision=["first"];calls=[]
    monkeypatch.setattr(session,"engine_revision",lambda:revision[0])
    def fit(series,grain,model):
        calls.append(model)
        return f.Forecast(model=model,points=[f.ForecastPoint(period="2026-12-05",estimate=100.)])
    monkeypatch.setattr(agents,"forecast",fit)
    session.preview.clear()
    selection=session.Selection(session.DEMO,f.AUTOREGRESSIVE,90,synthetic())
    first=session.preview_market(selection)
    assert first.projection.points and session.preview_market(selection) is first
    assert len(calls)==1
    revision[0]="second"
    second=session.preview_market(selection)
    assert second is not first and second.projection.points and len(calls)==2
    session.preview.clear()


def test_revision_covers_model_and_validation_sources(tmp_path):
    root=Path(f.__file__).parent
    for name in f._ENGINE_FILES:(tmp_path/name).write_bytes((root/name).read_bytes())
    before=f.engine_revision(root=tmp_path)
    assert before==f.engine_revision(root=tmp_path) and len(before)==64
    for name in ("predictive_validation.py","predictive.py","bayesian.py"):
        (tmp_path/name).write_bytes((tmp_path/name).read_bytes()+b"\n# test revision\n")
        changed=f.engine_revision(root=tmp_path)
        assert changed!=before
        before=changed


def test_calculate_action_is_invalidated_by_engine_change_and_reference_is_explicit(monkeypatch,tmp_path):
    monkeypatch.setenv("GASOPS_STATE_DIR",str(tmp_path))
    monkeypatch.setattr(session,"_configuration",lambda:None)
    revision=["first"];calls=[]
    monkeypatch.setattr(session,"engine_revision",lambda:revision[0])
    monkeypatch.setattr(dashboard,"engine_revision",lambda:revision[0])
    def fit(series,grain,model):
        calls.append(model)
        return f.Forecast(model=model,points=[f.ForecastPoint(period="2026-12-05",estimate=100.)])
    monkeypatch.setattr(agents,"forecast",fit)
    session.preview.clear()
    app=AppTest.from_string("from gasops_app.dashboard import market\nmarket()",default_timeout=20)
    app.session_state["selected_source"]=session.DEMO
    app.session_state["assumptions"]={"model":"Seasonal naive"}
    app.run()
    app.button(key="market_forecast_calculate").click().run()
    assert not app.exception and calls==["Seasonal naive"]
    assert "Riferimento stagionale" in app.get("plotly_chart")[0].proto.spec
    revision[0]="second"
    app.run()
    assert not app.exception and calls==["Seasonal naive"]
    app.button(key="market_forecast_calculate").click().run()
    assert not app.exception and calls==["Seasonal naive"]*2
    session.preview.clear()


def test_empty_calculation_stays_unavailable_instead_of_marking_ready(monkeypatch,tmp_path):
    monkeypatch.setenv("GASOPS_STATE_DIR",str(tmp_path))
    monkeypatch.setattr(session,"_configuration",lambda:None)
    monkeypatch.setattr(agents,"forecast",lambda series,grain,model:f.Forecast(model=model))
    session.preview.clear()
    app=AppTest.from_string("from gasops_app.dashboard import market\nmarket()",default_timeout=20)
    app.session_state["selected_source"]=session.DEMO
    app.run()
    app.button(key="market_forecast_calculate").click().run()
    assert not app.exception
    assert any("Previsione non calcolabile" in w.value for w in app.warning)
    assert app.button(key="market_forecast_calculate")
    assert "market_forecast_ready_v1" not in app.session_state
    session.preview.clear()


def test_calculate_button_renders_real_ridge_path_and_reuses_it(monkeypatch,tmp_path):
    monkeypatch.setenv("GASOPS_STATE_DIR",str(tmp_path))
    monkeypatch.setattr(session,"_configuration",lambda:None)
    calls=[]
    def fit(series,grain,model):
        calls.append(model)
        return f.forecast(series,grain,model)
    monkeypatch.setattr(agents,"forecast",fit)
    session.preview.clear()
    app=AppTest.from_string("from gasops_app.dashboard import market\nmarket()",default_timeout=20)
    app.session_state["selected_source"]=session.DEMO
    app.run()
    app.selectbox(key="market_model").set_value(f.AUTOREGRESSIVE).run()
    assert not app.exception and not calls
    app.button(key="market_forecast_calculate").click().run()
    assert not app.exception and calls==[f.AUTOREGRESSIVE]
    figure=json.loads(app.get("plotly_chart")[0].proto.spec)
    projected=next(trace for trace in figure["data"] if trace.get("name")=="Consumi previsti")
    assert len(projected["x"])==14
    app.run()
    assert not app.exception and calls==[f.AUTOREGRESSIVE]
    session.preview.clear()
