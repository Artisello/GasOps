from copy import deepcopy
import pandas as pd
import pytest

from gasops_app.forecast import Forecast, forecast
from gasops_app.horizon_validation import audit, HORIZONS

BASE="Seasonal naive"
CHALLENGER="Seasonal regression"


def fixture(grain="daily",base_error=10.):
    s=pd.Series(100.,index=pd.date_range("2020-01-01",periods=200 if grain=="daily" else 80,
                                      freq="D" if grain=="daily" else "MS"))
    baseline=forecast(s,grain,BASE,include_horizons=True)
    for p in baseline.horizon_backtest:p.estimate=p.actual+base_error
    return s,baseline


def challenger(baseline,loss=1.,model=CHALLENGER):
    return Forecast(model=model,horizon_backtest=[
        p.model_copy(update={"estimate":p.actual+loss}) for p in baseline.horizon_backtest])


def result(s,base,*others,grain="daily",horizon=1):
    fits={p.model:p for p in (base,*others)}
    data=audit(s,grain,fits)["chronological_selection"]
    assert not data["prospective_verified"] and not data["model_promotion"]
    assert data["minimum_selection_mae_gain"]==.05
    return next(r for r in data["rows"] if r["horizon"]==horizon)


@pytest.mark.parametrize("grain",["daily","monthly"])
def test_split_is_fixed_and_purges_unrealized_targets(grain):
    s,b=fixture(grain)
    f=challenger(b)
    for h in HORIZONS[grain]:
        r=result(s,b,f,grain=grain,horizon=h)
        expected=(56 if grain=="daily" else 30)-h+1
        cut=expected*3//5
        assert r["selection"]["expected"]==cut-(h-1)
        assert r["purged_origins"]==h-1
        assert r["verification"]["expected"]==expected-cut
        assert r["selection"]["target_to"]<=r["verification"]["origin_from"]
        if grain=="monthly" and h==6:
            assert r["status"]=="selection_insufficient" and r["selected_model"] is None
            assert not r["decision_frozen_before_verification"]
        else:
            assert r["selected_model"]==CHALLENGER and r["status"]=="challenger_beats_baseline"
            assert r["verification"]["score"]["mae"]==1.
            assert r["verification"]["baseline_score"]["mae"]==10.


def test_future_loss_does_not_reselect_or_promote_verification_winner():
    s,b=fixture()
    f=challenger(b);alternative=challenger(b,2.,model="ARIMA")
    first=result(s,b,f,alternative,horizon=14)
    boundary=first["verification"]["origin_from"]
    for p in f.horizon_backtest:
        if p.horizon==14 and p.period>boundary:p.estimate=p.actual+50.
    for p in alternative.horizon_backtest:
        if p.horizon==14 and p.train_end>=boundary:p.estimate=p.actual
    after=result(s,b,f,alternative,horizon=14)
    assert first["selection"]==after["selection"]
    assert first["selected_model"]==after["selected_model"]==CHALLENGER
    assert after["status"]=="challenger_not_better"
    assert after["verification"]["score"]["mae"]==50.
    assert not after["model_promotion"]


def test_challenger_missing_verification_remains_frozen_not_replaced():
    s,b=fixture()
    f=challenger(b)
    before=result(s,b,f)
    boundary=before["verification"]["origin_from"]
    f.horizon_backtest=[p for p in f.horizon_backtest if p.horizon!=1 or p.train_end<boundary]
    after=result(s,b,f)
    assert after["selection"]==before["selection"]
    assert after["selected_model"]==CHALLENGER
    assert after["status"]=="verification_insufficient"
    assert after["verification"]["paired_n"]==0 and after["verification"]["score"] is None
    assert after["verification"]["beats_baseline"] is None


def test_selection_rejects_candidate_with_one_missing_common_origin():
    s,b=fixture()
    f=challenger(b)
    f.horizon_backtest.remove(next(p for p in f.horizon_backtest if p.horizon==1))
    r=result(s,b,f)
    candidate=next(c for c in r["selection"]["candidates"] if c["model"]==CHALLENGER)
    assert candidate["reason"]=="incomplete_common_selection_sample"
    assert not candidate["same_selection_sample"] and r["selected_model"]==BASE


@pytest.mark.parametrize("base_error,loss,selected",[(10.,9.6,BASE),(10.,9.5,CHALLENGER),(0.,0.,BASE)])
def test_fixed_gain_and_zero_baseline(base_error,loss,selected):
    s,b=fixture(base_error=base_error)
    r=result(s,b,challenger(b,loss))
    assert r["selected_model"]==selected


def test_missing_baseline_selection_cannot_be_rescued_by_future_availability():
    s,b=fixture()
    f=challenger(b)
    first=result(s,b,f)
    boundary=first["verification"]["origin_from"]
    b.horizon_backtest=[p for p in b.horizon_backtest if p.horizon!=1 or p.train_end>=boundary]
    r=result(s,b,f)
    assert r["selected_model"] is None and r["status"]=="selection_insufficient"
    assert r["selection"]["baseline_n"]==0
    assert r["verification"]["baseline_n"]==r["verification"]["expected"]
    assert r["verification"]["beats_baseline"] is None


def test_verification_coverage_gate_counts_missing_without_claiming_win():
    s,b=fixture()
    f=challenger(b)
    first=result(s,b,f)
    boundary=first["verification"]["origin_from"]
    test_rows=[p for p in f.horizon_backtest if p.horizon==1 and p.train_end>=boundary]
    drop={p.period for p in test_rows[12:]}
    f.horizon_backtest=[p for p in f.horizon_backtest if p.horizon!=1 or p.period not in drop]
    r=result(s,b,f)
    assert r["selected_model"]==CHALLENGER and r["status"]=="verification_insufficient"
    assert r["verification"]["paired_n"]==12 and r["verification"]["score"]["mae"]==1.
    assert r["verification"]["beats_baseline"] is None
    assert r["verification"]["missing_pairs"]==11
