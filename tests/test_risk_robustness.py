from datetime import date,timedelta
from types import SimpleNamespace
import numpy as np
import pytest

from gasops_app.risk import (RiskSettings,simulate,tail_diagnostics,tail_metrics,
                            forecast_error_posterior,ForecastErrorPosterior)
from gasops_app.risk_view import Stress,compare_stress


def test_student_t_same_scale_but_heavier_extreme_tail():
    base=dict(simulations=100000,seed=42,demand_cv=.05,supply_cv=0,price_sd=0)
    normal=simulate(1000,1000,40,RiskSettings(**base))
    heavy=simulate(1000,1000,40,RiskSettings(**base,shock_family="student_t",student_df=5))
    assert np.std(heavy.gap)==pytest.approx(50,rel=.04)
    assert np.std(normal.gap)==pytest.approx(50,rel=.04)
    assert heavy.summary["deficit_tail_gwh"]["99"]["cvar"]>normal.summary["deficit_tail_gwh"]["99"]["cvar"]
    assert heavy.summary["inputs"]["student_df"]==5
    assert heavy.summary==simulate(1000,1000,40,RiskSettings(**base,shock_family="student_t",student_df=5)).summary


def test_t_dependence_and_paired_stress():
    s=RiskSettings(shock_family="student_t",student_df=5,rho_ds=1,demand_cv=.05,supply_cv=.05)
    assert np.max(np.abs(simulate(100,100,None,s).gap))<1e-8
    r,base=compare_stress(100,100,40,s,Stress())
    assert r.summary==base


@pytest.mark.parametrize("n,confidence,status",[(1000,.99,"insufficient_tail_support"),
    (10000,.99,"evaluated"),(1000,.95,"insufficient_tail_support")])
def test_tail_sampling_diagnostics_preserve_exact_tail(n,confidence,status):
    losses=np.arange(n,dtype=float)
    d=tail_diagnostics(losses,confidence)
    assert {k:d[k] for k in ("var","cvar","tail_sample_mass")}==tail_metrics(losses,confidence)
    mc=d["mc_diagnostics"]
    assert mc["status"]==status
    assert (mc["cvar_block_se"] is None)==(status!="evaluated")


def test_very_heavy_joint_price_volume_tail_withholds_standard_error():
    s=RiskSettings(shock_family="student_t",student_df=3,simulations=10000)
    r=simulate(1000,1000,40,s).summary
    assert r["gross_cost_tail_eur"]["99"]["mc_diagnostics"]["status"]=="heavy_tail_variance_unverified"
    assert r["gross_cost_tail_eur"]["99"]["mc_diagnostics"]["cvar_block_se"] is None
    assert r["deficit_tail_gwh"]["99"]["mc_diagnostics"]["status"]=="evaluated"


def fixture():
    start=date(2026,1,1)
    rows=[SimpleNamespace(period=(start+timedelta(days=i)).isoformat(),
                          train_end=(start+timedelta(days=i-1)).isoformat(),
                          actual=100.+i,estimate=100.) for i in range(25)]
    last=rows[-1].period
    future=(date.fromisoformat(last)+timedelta(days=1)).isoformat()
    return SimpleNamespace(backtest=rows),last,future


def test_bayesian_residual_predictive_corrects_bias_and_parameter_uncertainty():
    fit,last,target=fixture()
    posterior,n=forecast_error_posterior(fit,"daily",last,target)
    assert n==25 and posterior.mean==12 and posterior.df==24
    assert posterior.sample_sd==pytest.approx(np.std(np.arange(25),ddof=1))
    assert posterior.predictive_sd>posterior.sample_sd
    s=RiskSettings(shock_family="student_t",student_df=24,supply_cv=0,price_sd=0)
    reference=simulate(1000,1000,None,s,demand_sd=posterior.predictive_sd)
    result=simulate(1000,1000,None,s,demand_posterior=posterior)
    np.testing.assert_allclose(result.gap,reference.gap-12,atol=1e-10)
    assert result.summary["inputs"]["demand_posterior"]["n"]==25
    assert result.summary["inputs"]["demand_bias_gwh"]==12
    with pytest.raises(ValueError):simulate(1000,1000,None,s,demand_sd=5,demand_posterior=posterior)


def test_posterior_rejects_duplicate_wrong_origin_future_and_misaligned_target():
    fit,last,target=fixture()
    fit.backtest.append(fit.backtest[0])
    fit.backtest[1].train_end=fit.backtest[1].period
    fit.backtest.append(SimpleNamespace(period=target,train_end=last,actual=1e6,estimate=100))
    posterior,n=forecast_error_posterior(fit,"daily",last,target)
    assert n==23 and posterior.mean==13
    assert forecast_error_posterior(fit,"daily",last,last)==(None,0)
    assert forecast_error_posterior(fit,"monthly",last,target)==(None,0)
    for p in fit.backtest:p.actual=p.estimate
    assert forecast_error_posterior(fit,"daily",last,target)==(None,23)


def test_bayesian_same_draws_and_absolute_sd_across_stress():
    posterior=ForecastErrorPosterior(25,2.,4.)
    s=RiskSettings(supply_cv=0,price_sd=0)
    r,base=compare_stress(1000,1000,40,s,Stress(demand_pct=10),demand_posterior=posterior)
    assert r.summary["inputs"]["demand_sd_gwh"]==base["inputs"]["demand_sd_gwh"]
    assert r.summary["inputs"]["demand_bias_gwh"]==base["inputs"]["demand_bias_gwh"]==2
    assert r.summary["probability_deficit"]>=base["probability_deficit"]


def test_rare_positive_losses_do_not_imply_precise_tail_estimates():
    losses=np.zeros(10000);losses[-2:]=[10.,30.]
    d=tail_diagnostics(losses,.99)
    assert d["var"]==0 and d["cvar"]==pytest.approx(.4)
    assert d["mc_diagnostics"]["status"]=="rare_positive_loss_support"
    assert d["mc_diagnostics"]["cvar_block_se"] is None
