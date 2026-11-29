from copy import deepcopy
import pandas as pd
import pytest

from gasops_app.forecast import forecast, Forecast
from gasops_app.horizon_validation import audit
from gasops_app.horizon_calibration import _metrics

BASE="Seasonal naive"
MODEL="Seasonal regression"


def fixture(grain="daily"):
    s=pd.Series(100.,index=pd.date_range("2020-01-01",periods=200 if grain=="daily" else 80,
                                       freq="D" if grain=="daily" else "MS"))
    b=forecast(s,grain,BASE,include_horizons=True)
    for p in b.horizon_backtest:p.estimate=110.
    f=Forecast(model=MODEL,horizon_backtest=[p.model_copy(update={"lower_80":105.,"upper_80":115.})
                                              for p in b.horizon_backtest])
    return s,b,f


def row(s,b,f,h=1,grain="daily",delay=0,model=MODEL):
    data=audit(s,grain,{b.model:b,f.model:f})
    d=data["interval_calibration"] if delay==0 else data["interval_delay_sensitivity"][delay-1]
    assert d["assumed_label_delay_periods"]==delay
    assert not d["prospective_verified"] and not d["operational_intervals_changed"]
    return next(r for r in d["rows"] if r["model"]==model and r["horizon"]==h)


def test_native_and_empirical_comparison_uses_identical_targets():
    s,b,f=fixture()
    r=row(s,b,f)
    assert r["expected"]==r["evaluated"]==23
    assert r["empirical"]==r["matched_empirical"]
    assert r["empirical"]["coverage_pct"]==100
    assert r["empirical"]["mean_width"]==20
    assert r["empirical"]["mean_interval_score"]==20
    assert r["matched_native"]["coverage_pct"]==0
    assert r["matched_native"]["mean_width"]==10
    assert r["matched_native"]["mean_interval_score"]==pytest.approx(60)
    assert r["diagnostic_minimum_met"] and r["matched_minimum_met"]
    assert r["matched_native"]["below_lower"]==23


def test_native_missing_does_not_change_empirical_denominator():
    s,b,f=fixture()
    for p in f.horizon_backtest:
        if p.horizon==1 and p.period>=s.index[-10].date().isoformat():
            p.lower_80=p.upper_80=None
    r=row(s,b,f)
    assert r["empirical"]["n"]==23
    assert r["matched_native"]["n"]==r["matched_empirical"]["n"]==13
    base=row(s,b,f,model=BASE)
    assert base["empirical"]["n"]==23 and base["matched_native"] is None
    assert not base["matched_minimum_met"]


@pytest.mark.parametrize("delay",[0,1,2])
def test_long_horizon_residuals_must_mature_before_origin(delay):
    s,b,f=fixture()
    r=row(s,b,f,h=14,delay=delay)
    assert r["expected"]==18
    assert r["evaluated"]==10-delay
    assert r["insufficient_history"]==8+delay
    assert not r["diagnostic_minimum_met"]
    for t in r["trace"]:
        assert t["calibration_n"]>=20
        assert pd.Timestamp(t["last_calibration_target"])+pd.Timedelta(delay, unit="D")<=pd.Timestamp(t["train_end"])
    assert r["expected"]==r["missing_pairs"]+r["insufficient_history"]+r["invalid_band"]+r["evaluated"]


def test_pending_and_future_errors_cannot_change_existing_band():
    s,b,f=fixture()
    before=row(s,b,f,h=7)
    t=before["trace"][0]
    boundary=t["train_end"]
    # Change errors for pending targets issued at earlier origins, not the
    # prediction whose band we inspect. Keep native bands valid.
    for p in f.horizon_backtest:
        if p.horizon==7 and p.train_end<boundary<p.period:
            p.estimate=500.
            p.lower_80=p.upper_80=None
    after=row(s,b,f,h=7)
    actual=next(x for x in after["trace"] if x["train_end"]==boundary)
    assert actual==t


def test_calibration_has_no_band_when_monthly_history_insufficient():
    s,b,f=fixture("monthly")
    r=row(s,b,f,h=6,grain="monthly")
    assert r["evaluated"]==0 and r["empirical"] is None
    assert r["insufficient_history"]==r["expected"]==10
    assert not r["diagnostic_minimum_met"]


def test_missing_forecast_is_not_a_coverage_failure_or_zero():
    s,b,f=fixture()
    final=s.index[-1].date().isoformat()
    f.horizon_backtest=[p for p in f.horizon_backtest if p.period!=final or p.horizon!=1]
    r=row(s,b,f)
    assert r["missing_pairs"]==1 and r["evaluated"]==22
    assert r["empirical"]["coverage_pct"]==100


def test_interval_score_penalizes_both_tails_and_width():
    m=_metrics([(0.,1.,3.),(5.,1.,3.),(2.,1.,3.)])
    assert m["below_lower"]==m["above_upper"]==1
    assert m["coverage_pct"]==pytest.approx(100/3)
    assert m["mean_interval_score"]==pytest.approx(12)
    assert m["mean_width"]==2
