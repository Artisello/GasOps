from datetime import date,datetime,timedelta,timezone
from decimal import Decimal
import math
import json

import pytest

from gasops_app.risk_backtest import (TailPoint,score,walk_forward,coverage_test,
    independence_test,evaluate)
from gasops_app import gme_history as h
from gasops_app.gas_calendar import closed_gas_day

NOW=datetime(2026,11,30,12,tzinfo=timezone.utc)
DAY=closed_gas_day(NOW)


def points(n=300,*,hit_every=20,confidence=.95):
    return [TailPoint(DAY-timedelta(days=n-1-i),DAY-timedelta(days=n-i),
                      3. if i%hit_every==0 else -1.,1.,3.,250) for i in range(n)]


def test_kupiec_exact_nominal_rate_and_boundary():
    r=coverage_test([True]*15+[False]*285,.05)
    assert r["statistic"]==pytest.approx(0.)
    assert r["p_value"]==pytest.approx(1.)
    assert r["exact_binomial_p"]==pytest.approx(1.)
    r=coverage_test([False]*300,.05)
    assert r["statistic"]==pytest.approx(-600*math.log(.95))
    assert math.isfinite(r["statistic"])


def test_christoffersen_detects_clustered_hits():
    values=[False]*10+[True]*10
    hits={DAY-timedelta(days=199-i):v for i,v in enumerate(values*10)}
    r=independence_test(hits)
    assert r["adjacent_pairs"]==199
    assert (r["n00"],r["n01"],r["n10"],r["n11"])==(90,10,9,90)
    assert r["statistic"]>100 and r["p_value"]<.001


def test_no_gap_bridging_and_sparse_independence():
    r=independence_test({DAY-timedelta(days=2):True,DAY:True})
    assert r["adjacent_pairs"]==0 and r["p_value"] is None
    r=score(points(),.95,expected=300)
    assert r["christoffersen"]["p_value"] is None
    assert r["conditional_coverage"]["p_value"] is None
    assert r["conditional_coverage"]["n"]==299
    assert r["kupiec"]["p_value"]==pytest.approx(1.)
    subset=points();subset.pop(80)
    r=score(subset,.95,expected=300)
    assert r["christoffersen"]["adjacent_pairs"]==297
    assert r["conditional_coverage"] is None


def test_es_excess_identity_and_tail_support():
    r=score(points(),.95,expected=300)
    d=r["es_excess_diagnostic"]
    assert d["observed_mean_excess"]==pytest.approx(.1)
    assert d["predicted_mean_excess"]==pytest.approx(.1)
    assert d["excess_ratio"]==pytest.approx(1.)
    assert d["mean_residual"]==pytest.approx(0.) and not d["formal_test"]
    r=score(points(),.99,expected=300)
    assert r["status"]=="descriptive_only"
    assert r["expected_exceptions"]==pytest.approx(3.)
    assert r["kupiec"]["p_value"] is None
    assert r["es_excess_diagnostic"]["excess_ratio"] is None


def test_ties_and_insufficient_test_withhold_reference():
    rows=points()
    p=rows[0]
    rows[0]=TailPoint(p.day,p.origin,p.var,p.var,p.es,p.training_n)
    r=score(rows,.95,expected=300)
    assert r["ties_at_var"]==1 and r["exceptions"]==14
    assert r["status"]=="descriptive_only" and r["kupiec"]["p_value"] is None
    assert score(rows[:239],.95,expected=300)["status"]=="insufficient_history"


@pytest.mark.parametrize("defect",["duplicate","origin","crossed","nan","calendar"])
def test_invalid_forecast_evidence_rejected(defect):
    rows=points();p=rows[0]
    if defect=="duplicate":rows[1]=p
    elif defect=="origin":rows[0]=TailPoint(p.day,p.day,p.actual,p.var,p.es,p.training_n)
    elif defect=="crossed":rows[0]=TailPoint(p.day,p.origin,p.actual,4.,3.,p.training_n)
    elif defect=="nan":rows[0]=TailPoint(p.day,p.origin,float("nan"),p.var,p.es,p.training_n)
    else:
        d=p.day-timedelta(days=10)
        rows[0]=TailPoint(d,d-timedelta(days=1),p.actual,p.var,p.es,p.training_n)
    with pytest.raises(ValueError):score(rows,.95,expected=300)


def test_last_target_cannot_enter_own_calibration_and_directions_separate():
    changes={DAY-timedelta(days=i):2. for i in range(550)}
    changes[DAY]=92.
    r=walk_forward(changes,DAY)
    b=r["sides"]["buy"]["95"];s=r["sides"]["sell"]["95"]
    assert b["n"]==s["n"]==300
    assert b["exceptions"]==1 and s["exceptions"]==0
    assert b["ties_at_var"]==s["ties_at_var"]==299
    assert b["es_excess_diagnostic"]["observed_mean_excess"]==pytest.approx(.3)
    assert b["es_excess_diagnostic"]["predicted_mean_excess"]==0
    assert s["es_excess_diagnostic"]["observed_mean_excess"]==0
    assert not r["prospective_verified"] and not r["operational_certification"]
    json.dumps(r,allow_nan=False)


def test_missing_training_or_targets_not_filled():
    r=walk_forward({DAY-timedelta(days=i):1. for i in range(100)},DAY)
    assert r["sides"]["buy"]["95"]["n"]==0
    changes={DAY-timedelta(days=i):1. for i in range(550)}
    for i in range(61):changes.pop(DAY-timedelta(days=i))
    r=walk_forward(changes,DAY)
    assert r["sides"]["buy"]["95"]["n"]==239
    assert r["sides"]["buy"]["95"]["kupiec"] is None


def test_private_integrity_gate_and_full_original_archive():
    a={}
    for _,_,first,last in h.windows(DAY,"igi","IGI"):
        rows=[{"FlowDate":str(d),"Product":"fixture","Price":Decimal(2000+2*(d-DAY).days)}
              for d in (first+timedelta(days=i) for i in range((last-first).days+1))]
        item={"kind":"igi","segment":"IGI","first":first,"last":last,"rows":rows,"origin":"api","acquired":NOW}
        a=h.retain(a,item,NOW)
    r=evaluate(a,"IGI","fixture",NOW)
    assert r["status"]=="evaluated" and r["sides"]["buy"]["95"]["n"]==300
    assert "fixture" not in repr(r)
    a=h.retain(a,{**item,"rows":[]},NOW)
    r=evaluate(a,"IGI","fixture",NOW)
    assert r["status"]=="integrity_review" and r["sides"]["buy"]["95"]["kupiec"] is None
