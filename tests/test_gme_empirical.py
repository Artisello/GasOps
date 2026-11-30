from datetime import datetime,timedelta,timezone
from decimal import Decimal
import pytest

from gasops_app import gme_history as h
from gasops_app.gme_empirical import walk_forward,evaluate
from gasops_app.gas_calendar import closed_gas_day

NOW=datetime(2026,11,30,12,tzinfo=timezone.utc)
DAY=closed_gas_day(NOW)


def changes(value=2.):
    return {DAY-timedelta(days=i):value for i in range(270)}


def test_complete_fixed_calendar_and_zero_change_benchmark():
    r=walk_forward(changes(),DAY)
    assert r["status"]=="evaluated" and r["paired_test_changes"]==90
    m=r["metrics"]
    assert m["median_change_mae_eur_mwh"]==0 and m["zero_change_mae_eur_mwh"]==2
    assert m["mae_gain_pct"]==100 and m["interval_coverage"]==1
    assert not r["prospective_verified"] and not r["operational_certification"]


def test_last_target_outlier_cannot_enter_its_training_window():
    v=changes();v[DAY]=92.
    r=walk_forward(v,DAY)["metrics"]
    assert r["median_change_mae_eur_mwh"]==pytest.approx(1.)
    assert r["above_interval"]==1
    assert r["mean_width_eur_mwh"]==0
    assert r["mean_interval_score_eur_mwh"]==pytest.approx(10.)


def test_missing_targets_or_training_coverage_withhold_metrics():
    v=changes()
    for i in range(19):v.pop(DAY-timedelta(days=i))
    r=walk_forward(v,DAY)
    assert r["paired_test_changes"]==71 and r["metrics"] is None
    v={DAY-timedelta(days=i):2. for i in range(90)}
    r=walk_forward(v,DAY)
    assert r["observed_test_changes"]==90 and r["insufficient_training_targets"]==90
    assert r["metrics"] is None


def test_zero_benchmark_error_does_not_divide_by_zero():
    r=walk_forward(changes(0.),DAY)
    assert r["metrics"]["mae_gain_pct"] is None


@pytest.mark.parametrize("bad",["future","nan"])
def test_invalid_input_rejected(bad):
    v=changes()
    if bad=="future":v[DAY+timedelta(days=1)]=0.
    else:v[DAY]=float("nan")
    with pytest.raises(ValueError):walk_forward(v,DAY)


def item(first,last,rows):
    return {"kind":"igi","segment":"IGI","first":first,"last":last,"rows":rows,"origin":"api","acquired":NOW}


def test_dated_changes_do_not_bridge_gaps_and_integrity_conflict_blocks():
    prior=DAY-timedelta(days=1)
    first=DAY-timedelta(days=3)
    def row(d,v):return {"FlowDate":str(d),"Product":"fixture","Price":Decimal(v)}
    a=h.retain({},item(first,DAY,[row(first,"80"),row(prior,"81"),row(DAY,"83")]),NOW)
    movements,_=h.dated_price_movements(a,"IGI","fixture",DAY)
    assert movements=={DAY:2.}
    assert evaluate(a,"IGI","fixture",NOW)["status"]=="insufficient_history"
    a=h.retain(a,item(first,DAY,[row(DAY,"99")]),NOW)
    assert evaluate(a,"IGI","fixture",NOW)["status"]=="integrity_review"


def test_full_session_archive_feeds_retrospective_evaluation():
    a={}
    for _,_,first,last in h.windows(DAY,"igi","IGI"):
        rows=[{"FlowDate":str(d),"Product":"fixture","Price":Decimal(2000+2*(d-DAY).days)}
              for d in (first+timedelta(days=i) for i in range((last-first).days+1))]
        a=h.retain(a,item(first,last,rows),NOW)
    r=evaluate(a,"IGI","fixture",NOW)
    assert r["status"]=="evaluated" and r["metrics"]["median_change_mae_eur_mwh"]==0
    assert "fixture" not in repr(r)
