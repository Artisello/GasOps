from datetime import date,timedelta

import pytest

from gasops_app.forecast import AUTOMATIC,BAYESIAN,BacktestPoint,Forecast,ForecastPoint,choose,compare
from gasops_app.predictive_validation import common_rows,radius,select,adaptive_select


def projection(model,errors,actual=100):
    start=date(2026,1,1)
    rows=[BacktestPoint(period=(start+timedelta(days=i)).isoformat(),
        train_end=(start+timedelta(days=i-1)).isoformat(),actual=actual,
        estimate=actual+error) for i,error in enumerate(errors)]
    return Forecast(model=model,backtest=rows,points=[ForecastPoint(
        period=(start+timedelta(days=len(errors))).isoformat(),estimate=100)])


def pair():
    return {BAYESIAN:projection(BAYESIAN,[1]*24+[30]*16),
            "Seasonal naive":projection("Seasonal naive",[5]*40)}


def test_selection_does_not_use_later_errors_to_reselect():
    fits=pair()
    selected,validation=select(fits)
    assert selected==BAYESIAN
    assert validation["selection_n"]==24 and validation["test_n"]==16
    assert validation["selection_to"]<validation["test_from"]
    assert validation["test_mae"]==30 and validation["baseline_test_mae"]==5
    assert not validation["beats_baseline"] and validation["deterioration"]
    assert choose(fits,compare(fits),AUTOMATIC).model=="Seasonal naive"
    assert compare(fits)["Seasonal naive"].mae<compare(fits)[BAYESIAN].mae


def test_interval_uses_only_previous_errors_and_stays_one_step():
    fits=pair()
    _,validation=select(fits)
    assert radius([1]*19) is None
    assert radius([1]*24)==1
    assert validation["coverage_n"]==16
    assert validation["empirical_coverage"]<1
    band=validation["one_step_band"]
    assert band["lower"]==70 and band["upper"]==130 and band["samples"]==40
    fits[BAYESIAN].points[0].period="2026-03-01"
    assert select(fits)[1]["one_step_band"] is None


def test_conflicting_actuals_duplicate_and_invalid_origins_excluded():
    fits=pair()
    fit=fits[BAYESIAN]
    conflict=fit.backtest[0].period
    duplicate=fit.backtest[1].period
    invalid=fit.backtest[2].period
    fit.backtest[0].actual=999
    fit.backtest.append(fit.backtest[1].model_copy())
    fit.backtest[2].train_end=invalid
    _,dates=common_rows(fits)
    assert len(dates)==37
    assert not {conflict,duplicate,invalid}.intersection(dates)
    assert all(score.periods==37 for score in compare(fits).values())


def test_short_or_missing_baseline_cannot_claim_independent_selection():
    fits={BAYESIAN:projection(BAYESIAN,[1]*29),
          "Seasonal naive":projection("Seasonal naive",[5]*29)}
    chosen=choose(fits,compare(fits),AUTOMATIC)
    assert chosen.model=="Seasonal naive"
    assert chosen.selection_validation["status"]=="insufficient"
    assert "test_mae" not in chosen.selection_validation
    selected,data=select({BAYESIAN:projection(BAYESIAN,[1]*40)})
    assert selected is None and data["status"]=="insufficient"


def test_manual_selection_stays_manual_and_no_models_are_refit():
    fits=pair()
    explicit=choose(fits,{},BAYESIAN)
    assert explicit is fits[BAYESIAN] and not explicit.selection_validation
    auto=choose(fits,compare(fits),AUTOMATIC)
    assert auto is not fits[auto.model]
    assert not fits[BAYESIAN].selection_validation
    auto.model_dump_json()


def test_adaptive_policy_switches_only_after_observed_errors():
    selected,report=adaptive_select(pair())
    assert selected=="Seasonal naive" and report["initial_model"]==BAYESIAN
    assert report["selection_n"]==18 and report["test_n"]==22
    trace=report["trace"]
    assert trace[0]["model"]==BAYESIAN
    assert trace[6]["model"]==BAYESIAN  # first bad outcome not yet known
    assert trace[-1]["model"]=="Seasonal naive"
    assert all(r["selection_to"]<=r["train_end"]<r["period"] for r in trace)
    assert report["test_mae"]==pytest.approx(sum(r["absolute_error"] for r in trace)/len(trace))
    assert report["baseline_test_mae"]==5
    assert report["current_selection_to"]==trace[-1]["period"]


def test_future_errors_cannot_change_earlier_policy_choices():
    fits=pair()
    _,before=adaptive_select(fits)
    for p in fits[BAYESIAN].backtest[30:]:
        p.estimate=1000
    _,after=adaptive_select(fits)
    assert before["trace"][:12]==after["trace"][:12]
    assert before["trace"][12]["model"]==after["trace"][12]["model"]


@pytest.mark.parametrize("errors,base,expected",[
    ([9.6]*40,10,"Seasonal naive"),
    ([9.5]*40,10,BAYESIAN),
    ([1]*9+[11]*9+[1]*4+[1]*9+[11]*9,10,"Seasonal naive"),
    ([0]*40,0,"Seasonal naive"),
    ([1]*40,10,BAYESIAN),
])
def test_adaptive_minimum_advantage_and_stability(errors,base,expected):
    fits={BAYESIAN:projection(BAYESIAN,errors),
          "Seasonal naive":projection("Seasonal naive",[base]*40)}
    selected,report=adaptive_select(fits)
    assert selected==expected
    if expected=="Seasonal naive" and len(set(errors))==1:
        assert report["matches_baseline"]


def test_adaptive_requires_common_next_target():
    fits=pair()
    fits[BAYESIAN].points[0].period="2026-03-01"
    selected,report=adaptive_select(fits)
    assert selected is None and report["status"]=="insufficient"
    assert choose(fits,compare(fits),AUTOMATIC).model=="Seasonal naive"


def test_adaptive_band_calibrated_only_on_policy_errors():
    _,report=adaptive_select(pair())
    assert report["one_step_band"]["samples"]==22
    assert report["coverage_n"]==2
    assert report["one_step_band"]["upper"]>=100
    fits={m:projection(m,[1 if m==BAYESIAN else 5]*30) for m in (BAYESIAN,"Seasonal naive")}
    _,short=adaptive_select(fits)
    assert short["test_n"]==12 and short["one_step_band"] is None
