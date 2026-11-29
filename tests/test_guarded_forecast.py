from datetime import date,timedelta
import pytest
from gasops_app.forecast import AUTOMATIC,BAYESIAN,Forecast,ForecastPoint,BacktestPoint,choose,compare
from gasops_app.predictive_validation import BASELINE,guarded_select,adaptive_select,decision_label

def fits(errors,base=10):
    start=date(2026,1,1)
    def model(name,losses):
        return Forecast(model=name,points=[ForecastPoint(period=str(start+timedelta(days=len(losses))),estimate=100)],
                        backtest=[BacktestPoint(period=str(start+timedelta(days=i)),
                           train_end=str(start+timedelta(days=i-1)),actual=100,estimate=100+e)
                           for i,e in enumerate(losses)])
    return {BAYESIAN:model(BAYESIAN,errors),BASELINE:model(BASELINE,[base]*len(errors))}

def test_shadow_underperformance_blocks_recent_challenger():
    # The original rule enters a regime change with poor results and then
    # finds a new recent winner. The guard must not promote it yet.
    p=fits([1]*24+[100]*14+[1]*18)
    original,shadow=adaptive_select(p)
    assert original==BAYESIAN and shadow["test_mae"]>shadow["baseline_test_mae"]
    selected,report=guarded_select(p)
    assert selected==BASELINE and report["decision_reason"]=="shadow_advantage_insufficient"
    assert report["shadow_test_mae"]==shadow["test_mae"]
    assert choose(p,compare(p),AUTOMATIC).model==BASELINE
    assert decision_label(report)

def test_stable_winner_after_warmup_and_no_false_performance_claim():
    p=fits([1]*40)
    selected,r=guarded_select(p)
    assert selected==BAYESIAN and r["decision_reason"]=="challenger_eligible"
    assert all(t["model"]==BASELINE for t in r["trace"][:12])
    assert all(t["model"]==BAYESIAN for t in r["trace"][12:])
    assert r["test_mae"]==pytest.approx((12*10+10*1)/22)
    assert r["shadow_test_mae"]==1
    assert r["one_step_band"]["samples"]==22

def test_future_errors_do_not_change_prior_decisions():
    p=fits([1]*56)
    _,before=guarded_select(p)
    for row in p[BAYESIAN].backtest[40:]:row.estimate=1000
    _,after=guarded_select(p)
    assert before["trace"][:22]==after["trace"][:22]
    assert before["trace"][22]["model"]==after["trace"][22]["model"]
    assert all(t["selection_to"]<=t["train_end"]<t["period"] for t in after["trace"])

def test_short_history_defaults_to_baseline_and_manual_is_unchanged():
    p=fits([1]*29)
    auto=choose(p,compare(p),AUTOMATIC)
    assert auto.model==BASELINE and auto.selection_validation["status"]=="insufficient"
    assert choose(p,{},BAYESIAN) is p[BAYESIAN]

def test_no_advantage_never_promoted():
    p=fits([10]*40)
    selected,r=guarded_select(p)
    assert selected==BASELINE and r["matches_baseline"]
    assert r["test_mae"]==r["baseline_test_mae"]==10
