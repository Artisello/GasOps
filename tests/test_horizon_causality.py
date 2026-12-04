import numpy as np
import pandas as pd
import pytest

from gasops_app import econometrics
from gasops_app.forecast import forecast
from gasops_app.horizon_validation import audit


def series(grain="daily"):
    n=200 if grain=="daily" else 80
    t=np.arange(n)
    return pd.Series(100+0.2*t+10*np.sin(2*np.pi*t/7),
                     index=pd.date_range("2020-01-01",periods=n,freq="D" if grain=="daily" else "MS"))


def trace(fit,cutoff):
    return [(p.train_end,p.period,p.horizon,p.estimate,p.lower_80,p.upper_80)
            for p in fit.horizon_backtest if p.train_end<cutoff]


@pytest.mark.parametrize("model",["Seasonal naive","Seasonal regression","Bayesian seasonal","Ridge autoregressive"])
def test_future_values_do_not_change_prefix_predictions(model):
    s=series()
    altered=s.copy();altered.iloc[-20:]+=500
    cutoff=s.index[-20].date().isoformat()
    first=forecast(s,"daily",model,include_horizons=True)
    second=forecast(altered,"daily",model,include_horizons=True)
    assert trace(first,cutoff)
    # Targets may include revised future labels: compare predictions, not labels.
    assert trace(first,cutoff)==trace(second,cutoff)


@pytest.mark.parametrize("model",["ARIMA","SARIMAX"])
@pytest.mark.parametrize("failure",["final_fit","final_predict","later_predict","later_advance"])
def test_state_space_historical_evidence_survives_future_failure(monkeypatch,model,failure):
    s=series()
    control={}
    class State:
        order=(1,0,0)
        seasonal=(0,0,0,0)
        def __init__(self,history):
            self.final=len(history)==len(s)
            self.last=history.index[-1]
            self.n=0
        def predict(self,dates):
            assert dates[0]==self.last+pd.Timedelta(1, unit="D")
            mode=control.get("mode")
            if self.final and mode=="final_predict" or not self.final and self.n==20 and mode=="later_predict":
                raise ValueError("synthetic forecast failure")
            return np.full(len(dates),100.),np.full(len(dates),90.),np.full(len(dates),110.)
        def advance(self,obs):
            if self.n==20 and control.get("mode")=="later_advance":
                raise ValueError("synthetic update failure")
            self.last=obs.index[0];self.n+=1
    def fit_state(history,daily,name):
        if len(history)==len(s) and control.get("mode")=="final_fit":return None
        return State(history)
    monkeypatch.setattr(econometrics,"fit_state",fit_state)
    reference=forecast(s,"daily",model,include_horizons=True)
    control["mode"]=failure
    candidate=forecast(s,"daily",model,include_horizons=True)
    base=forecast(s,"daily","Seasonal naive",include_horizons=True)
    data=audit(s,"daily",{model:candidate,base.model:base})
    assert data["trace_diagnostics"][model]==candidate.horizon_diagnostics
    if failure.startswith("final"):
        assert not candidate.points
        assert candidate.horizon_backtest==reference.horizon_backtest
        assert candidate.horizon_diagnostics["historical_status"]=="completed"
        assert not candidate.horizon_diagnostics["final_forecast_available"]
        assert not forecast(s,"daily",model).backtest
    else:
        d=candidate.horizon_diagnostics
        assert d["historical_status"]=="interrupted"
        failed=d["failed_origin"]
        assert trace(candidate,failed)==trace(reference,failed)
        expected=[p for p in reference.horizon_backtest if p.train_end<failed
                  or failure=="later_advance" and p.train_end==failed]
        assert candidate.horizon_backtest==expected
        assert d["failure_stage"]==failure.split("_")[1]
        assert not candidate.backtest
        row=next(r for r in data["rows"] if r["model"]==model and r["horizon"]==1)
        assert row["unpaired"]>0


@pytest.mark.parametrize("grain",["daily","monthly"])
def test_assumed_label_delay_purges_more_origins_not_test_window(grain):
    s=series(grain);b=forecast(s,grain,"Seasonal naive",include_horizons=True)
    data=audit(s,grain,{b.model:b})
    original=data["chronological_selection"]
    assert original["assumed_label_delay_periods"]==0
    for delay,d in enumerate(data["label_delay_sensitivity"],start=1):
        assert d["assumed_label_delay_periods"]==delay
        for before,after in zip(original["rows"],d["rows"],strict=True):
            assert before["horizon"]==after["horizon"]
            assert after["verification"]["expected"]==before["verification"]["expected"]
            assert after["verification"]["origin_from"]==before["verification"]["origin_from"]
            assert after["purged_origins"]==before["purged_origins"]+delay
            assert after["selection"]["expected"]==before["selection"]["expected"]-delay
            offset=pd.DateOffset(days=delay) if grain=="daily" else pd.DateOffset(months=delay)
            assert pd.Timestamp(after["selection"]["target_to"])+offset<=pd.Timestamp(after["verification"]["origin_from"])
            assert not after["model_promotion"]


def test_stateless_final_failure_and_single_origin_failure_do_not_erase_history(monkeypatch):
    from gasops_app import forecast as module
    s=series()
    reference=forecast(s,"daily","Seasonal regression",include_horizons=True)
    failed=s.index[-15].date().isoformat()
    original=module._predict
    def predict(history,dates,daily,model):
        if len(history)==len(s) or history.index[-1].date().isoformat()==failed:
            raise ValueError("synthetic numerical failure")
        return original(history,dates,daily,model)
    monkeypatch.setattr(module,"_predict",predict)
    candidate=forecast(s,"daily","Seasonal regression",include_horizons=True)
    assert not candidate.points
    assert candidate.horizon_backtest==[p for p in reference.horizon_backtest if p.train_end!=failed]
    assert candidate.horizon_diagnostics=={"historical_status":"partial",
        "failed_origins":[failed],"final_forecast_available":False}
