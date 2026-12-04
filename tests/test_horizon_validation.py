from dataclasses import dataclass
import numpy as np
import pandas as pd
import pytest

from gasops_app.forecast import forecast, Forecast, HorizonBacktestPoint, MODELS
from gasops_app.horizon_validation import audit, HORIZONS, HOLDOUT
from gasops_app import econometrics


def series(grain):
    return pd.Series(100.,index=pd.date_range("2020-01-01",periods=200 if grain=="daily" else 80,
                                            freq="D" if grain=="daily" else "MS"))


@pytest.mark.parametrize("grain",["daily","monthly"])
def test_baseline_fixed_calendar_and_no_extra_runtime_trace(grain):
    s=series(grain)
    # A perfect seasonal reference has a constant daily rate, not a
    # constant monthly volume irrespective of the number of days.
    if grain=="monthly":s=s*s.index.days_in_month
    ordinary=forecast(s,grain,"Seasonal naive")
    fit=forecast(s,grain,"Seasonal naive",include_horizons=True)
    assert not ordinary.horizon_backtest
    assert ordinary.backtest==fit.backtest and ordinary.points==fit.points
    trace=[p for p in fit.horizon_backtest if p.horizon==1]
    assert [(p.period,p.train_end,p.actual,p.estimate) for p in trace]==[
        (p.period,p.train_end,p.actual,p.estimate) for p in fit.backtest]
    result=audit(s,grain,{fit.model:fit})
    assert len(result["rows"])==len(MODELS)*len(HORIZONS[grain]) and not result["prospective_verified"] and not result["model_promotion"]
    for row in result["rows"]:
        assert row["expected"]==HOLDOUT[grain]-row["horizon"]+1
        assert row["actual_available"]==row["expected"]
        if row["model"]=="Seasonal naive":
            assert row["paired_n"]==row["expected"] and row["candidate_score"]["mae"]==0
        else:
            assert row["paired_n"]==0 and row["candidate_score"] is None


def test_missing_actual_preserves_denominator_and_common_pairs():
    s=series("daily");s.iloc[-1]=np.nan
    base=forecast(s,"daily","Seasonal naive",include_horizons=True)
    # A challenger with one fewer prediction, distinct errors; no refit here.
    rows=[p.model_copy(update={"estimate":110.}) for p in base.horizon_backtest if p.horizon==7][1:]
    challenger=Forecast(model="Seasonal regression",horizon_backtest=rows)
    data=audit(s,"daily",{base.model:base,challenger.model:challenger})
    row=next(r for r in data["rows"] if r["model"]==challenger.model and r["horizon"]==7)
    assert row["expected"]==50 and row["actual_missing"]==1
    assert row["baseline_available"]==49 and row["candidate_available"]==row["paired_n"]==48
    assert row["unpaired"]==2
    assert row["candidate_score"]=={"mae":10.,"rmse":10.,"bias":10.,"wape_pct":10.}
    assert row["baseline_score"]["mae"]==0


@pytest.mark.parametrize("defect",["wrong_origin","wrong_actual","duplicate","unknown_horizon","one_bound","reversed_band","wrong_model"])
def test_malformed_trace_rejected(defect):
    s=series("daily")
    f=forecast(s,"daily","Seasonal naive",include_horizons=True)
    p=f.horizon_backtest[0]
    if defect=="wrong_origin":p.train_end=p.period
    elif defect=="wrong_actual":p.actual+=1
    elif defect=="duplicate":f.horizon_backtest.append(p.model_copy())
    elif defect=="unknown_horizon":p.horizon=2
    elif defect=="one_bound":p.lower_80=90.
    elif defect=="reversed_band":p.lower_80=110.;p.upper_80=120.
    elif defect=="wrong_model":f.model="ARIMA"
    with pytest.raises(ValueError):audit(s,"daily",{"Seasonal naive":f})


@pytest.mark.parametrize("grain",["daily","monthly"])
def test_state_space_predicts_full_horizon_before_advancing_one_observation(monkeypatch,grain):
    s=series(grain)
    fits=[]
    freq="D" if grain=="daily" else "MS"
    offset=pd.tseries.frequencies.to_offset(freq)
    class State:
        order=(1,0,0)
        seasonal=(0,0,0,0)
        def __init__(self,history):self.last=history.index[-1];self.advances=0
        def predict(self,dates):
            assert dates[0]==self.last+offset
            return np.full(len(dates),100.),np.full(len(dates),90.),np.full(len(dates),110.)
        def advance(self,obs):
            assert len(obs)==1 and obs.index[0]==self.last+offset
            self.last=obs.index[0];self.advances+=1
    def fit_state(history,daily,model):
        assert daily==(grain=="daily")
        state=State(history);fits.append(state);return state
    monkeypatch.setattr(econometrics,"fit_state",fit_state)
    fit=forecast(s,grain,"SARIMAX",include_horizons=True)
    base=forecast(s,grain,"Seasonal naive",include_horizons=True)
    assert len(fits)==2 and fits[0].advances==0 and fits[1].advances==HOLDOUT[grain]
    data=audit(s,grain,{fit.model:fit,base.model:base})
    for r in data["rows"]:
        if r["model"]==fit.model:
            assert r["paired_n"]==r["expected"]==r["interval_n"]
            assert r["interval_coverage_80_pct"]==100
            assert r["candidate_score"]["mae"]==0


def test_no_baseline_never_reports_unpaired_challenger_as_comparable():
    s=series("daily")
    f=Forecast(model="ARIMA",horizon_backtest=[HorizonBacktestPoint(
        period=s.index[-1].date().isoformat(),train_end=s.index[-2].date().isoformat(),
        horizon=1,actual=100.,estimate=90.)])
    r=next(r for r in audit(s,"daily",{f.model:f})["rows"] if r["model"]=="ARIMA" and r["horizon"]==1)
    assert r["candidate_available"]==1 and r["baseline_available"]==r["paired_n"]==0
    assert r["candidate_score"] is None and not r["diagnostic_minimum_met"]
