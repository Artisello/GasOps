from datetime import date,timedelta
from types import SimpleNamespace
import json

import numpy as np
import pytest

from gasops_app import risk_volatility as v

DAY=date(2026,11,29)


def series():
    return {DAY-timedelta(days=i):float(1+i%7) for i in range(350)}


def test_ewma_exact_recursion_and_recent_shock():
    x=[2.]*20+[10.]
    assert v.ewma(x)==pytest.approx(.94*4+.06*100)
    assert v.ewma([2.]*21)==pytest.approx(4.)


def test_garch_real_stationary_fit_and_scale_equivariance():
    rng=np.random.default_rng(42)
    variance=1.;x=[]
    for z in rng.standard_normal(250):
        value=float(np.sqrt(variance)*z)
        x.append(value)
        variance=.1+.12*value**2+.78*variance
    a=v.garch(x)
    b=v.garch(np.asarray(x)*10)
    assert a["variance"]>0 and a["omega"]>0
    assert a["alpha"]>=0 and a["beta"]>=0 and a["alpha"]+a["beta"]<=.995+1e-9
    assert b["variance"]==pytest.approx(a["variance"]*100,rel=1e-4)


@pytest.mark.parametrize("values",[[0.]*250,[2.]*250,[float("nan")]*250,[1.]*199])
def test_garch_rejects_invalid_or_unidentifiable_sample(values):
    with pytest.raises(ValueError):v.garch(values)


def test_failed_optimizer_is_not_a_valid_fit(monkeypatch):
    monkeypatch.setattr(v,"minimize",lambda *a,**k:SimpleNamespace(success=False,x=[.1,.1,.8],fun=1.))
    with pytest.raises(ValueError):v.garch(list(range(1,251)))


def test_common_targets_no_lookahead_and_next_day_separate(monkeypatch):
    monkeypatch.setattr(v,"garch",lambda x:{"variance":float(np.mean(x*x)),"alpha":.1,"beta":.8})
    changes=series()
    base=v.walk_forward(changes,DAY)
    changes[DAY]=1000.
    stressed=v.walk_forward(changes,DAY)
    assert base["common_targets"]==stressed["common_targets"]==90
    for m in v.MODELS:
        assert base["models"][m]["n"]==90
        assert base["models"][m]["mean_forecast_volatility"]==stressed["models"][m]["mean_forecast_volatility"]
        assert stressed["models"][m]["qlike"]>base["models"][m]["qlike"]
        assert stressed["models"][m]["tails"]["buy"]["95"]["inference_supported"] is False
    assert stressed["next_day"]["models"]["ewma"]["volatility_eur_mwh"]>base["next_day"]["models"]["ewma"]["volatility_eur_mwh"]
    assert stressed["next_day"]["target"]==str(DAY+timedelta(days=1))
    json.dumps(stressed,allow_nan=False)


def test_missing_day_breaks_recursion_and_withholds_common_metrics(monkeypatch):
    monkeypatch.setattr(v,"garch",lambda x:{"variance":float(np.mean(x*x)),"alpha":.1,"beta":.8})
    changes=series();changes.pop(DAY-timedelta(days=50))
    r=v.walk_forward(changes,DAY)
    assert r["common_targets"]==39 and r["models"] is None
    assert r["next_day"]["training_n"]==50 and r["next_day"]["models"]=={}


def test_failed_fit_excluded_from_all_models(monkeypatch):
    count=0
    def fit(x):
        nonlocal count
        count+=1
        if count<=19:raise ValueError("fixture")
        return {"variance":float(np.mean(x*x)),"alpha":.1,"beta":.8}
    monkeypatch.setattr(v,"garch",fit)
    r=v.walk_forward(series(),DAY)
    assert r["fit_failures"]==19 and r["common_targets"]==71 and r["models"] is None


def test_private_integrity_review_blocks_all_estimates(monkeypatch):
    from gasops_app import gme_history_validation
    from datetime import datetime,timezone
    monkeypatch.setattr(gme_history_validation,"validate",lambda *a:{"status":"review"})
    r=v.evaluate({},"IGI","fixture",datetime(2026,11,30,12,tzinfo=timezone.utc))
    assert r["status"]=="integrity_review" and r["models"] is None
    assert r["next_day"]["models"]=={}
