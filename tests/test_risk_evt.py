from datetime import date,datetime,timedelta,timezone
from decimal import Decimal
import json

import numpy as np
import pytest

from gasops_app import risk_evt
from gasops_app.gme_analysis import price_evt


@pytest.mark.parametrize("shape",[0.,.2,-.2])
def test_gpd_tail_formula(shape):
    u,rate,scale,confidence=10.,.15,5.,.99
    expected=u+scale*np.log(rate/(1-confidence)) if shape==0 else u+scale*((rate/(1-confidence))**shape-1)/shape
    result=risk_evt._tail(u,rate,shape,scale,confidence)
    assert result["var"]==pytest.approx(expected)
    assert result["cvar"]==pytest.approx(expected+(scale+shape*(expected-u))/(1-shape))


@pytest.mark.parametrize("n",[0,30,60,499])
def test_small_original_sample_never_calls_fit(monkeypatch,n):
    def forbidden(*args):raise AssertionError("Must abstain before fitting")
    monkeypatch.setattr(risk_evt,"_fit",forbidden)
    r=risk_evt.diagnose(np.arange(n,dtype=float))
    assert r["status"]=="insufficient_history" and r["estimates"] is None
    assert r["n"]==n and r["fits"]==[]
    assert r["original_tail_mass"]["99"]==pytest.approx(n/100)


def test_constant_or_tied_tail_has_no_estimate():
    r=risk_evt.diagnose(np.concatenate((np.zeros(900),np.ones(100))))
    assert r["status"]=="threshold_fit_unqualified"
    assert all(f["distinct_exceedances"]<=1 for f in r["fits"])
    assert r["estimates"] is None


@pytest.mark.parametrize("shape,status",[(1.1,"infinite_mean_or_unverified"),(-.6,"nonregular_or_invalid_support")])
def test_unqualified_shape_never_promoted(monkeypatch,shape,status):
    monkeypatch.setattr(risk_evt,"_fit",lambda _: (shape,100.))
    r=risk_evt.diagnose(np.arange(1000,dtype=float))
    assert r["status"]=="threshold_fit_unqualified"
    assert all(f["status"]==status for f in r["fits"])
    assert r["estimates"] is None


def test_threshold_instability_abstains(monkeypatch):
    shapes=iter([.1,.4,.7])
    monkeypatch.setattr(risk_evt,"_fit",lambda _: (next(shapes),100.))
    r=risk_evt.diagnose(np.arange(1000,dtype=float))
    assert r["status"]=="threshold_unstable"
    assert r["shape_spread"]>.25 and r["estimates"] is None


def test_real_fit_on_deterministic_exponential_quantile_grid():
    # Known distribution, not an actual market result.
    n=4000
    values=-5*np.log1p(-(np.arange(n)+.5)/n)
    r=risk_evt.diagnose(values)
    assert r["status"]=="exploratory_stable"
    for level in (.95,.99):
        exact=-5*np.log1p(-level)
        tail=r["estimates"][str(round(100*level))]
        assert tail["var"]==pytest.approx(exact,rel=.04)
        assert tail["cvar"]==pytest.approx(exact+5,rel=.08)
    assert not r["prospective_verified"] and not r["operational_promotion"]
    json.dumps(r,allow_nan=False)


@pytest.mark.parametrize("bad",[[1,np.nan],[[1,2]], [1,np.inf]])
def test_invalid_observations_rejected(bad):
    with pytest.raises(ValueError):risk_evt.diagnose(bad)


def igi_snapshot():
    first=date(2026,10,26)
    last=first+timedelta(days=30)
    rows=[{"Product":"IG Index","FlowDate":(first+timedelta(days=i)).isoformat(),
           "Price":Decimal(i-15)} for i in range(31) if i!=12]
    rows.append({"Product":"Other","FlowDate":first.isoformat(),"Price":Decimal(999)})
    return {"origin":"api","kind":"igi","first":first,"last":last,"rows":rows,
            "acquired":datetime(2026,11,28,12,tzinfo=timezone.utc),"sha":"fixture"}


def test_igi_does_not_bridge_gaps_or_mix_products(monkeypatch):
    captured=[]
    original=risk_evt.diagnose
    def spy(values,**kwargs):
        captured.append(list(values));return original(values,**kwargs)
    monkeypatch.setattr(risk_evt,"diagnose",spy)
    r=price_evt(igi_snapshot(),"IG Index")
    assert r["expected_changes"]==30 and r["observed_changes"]==28
    assert captured==[[1.]*28,[-1.]*28]
    assert r["buy_price_increase"]["status"]=="insufficient_history"
    assert r["sell_price_decrease"]["estimates"] is None


def test_igi_duplicate_day_and_import_rejected():
    snapshot=igi_snapshot()
    snapshot["rows"].append(snapshot["rows"][0])
    with pytest.raises(ValueError):price_evt(snapshot,"IG Index")
    snapshot=igi_snapshot();snapshot["origin"]="import"
    with pytest.raises(ValueError):price_evt(snapshot,"IG Index")


def test_sparse_calendar_is_not_a_valid_large_sample(monkeypatch):
    def forbidden(*args):raise AssertionError("Must not fit incomplete calendar")
    monkeypatch.setattr(risk_evt,"_fit",forbidden)
    r=risk_evt.diagnose(np.arange(600,dtype=float),expected=1000)
    assert r["status"]=="insufficient_coverage" and r["missing"]==400
    assert r["estimates"] is None
