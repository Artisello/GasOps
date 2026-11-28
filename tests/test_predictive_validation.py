from datetime import date,timedelta

import pytest

from gasops_app.forecast import AUTOMATIC,BAYESIAN,BacktestPoint,Forecast,ForecastPoint,choose,compare
from gasops_app.predictive_validation import common_rows,radius,select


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
    assert choose(fits,compare(fits),AUTOMATIC).model==BAYESIAN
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
    assert auto is not fits[BAYESIAN]
    assert not fits[BAYESIAN].selection_validation
    auto.model_dump_json()
