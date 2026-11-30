"""Retrospective one-day tail calibration, with explicit sample limitations.

Signed changes in EUR/MWh are not portfolio P&L. No raw price paths exported.
Tests are diagnostic reference distributions, not evidence of iid losses or
point-in-time calibration. No automatic model promotion.
"""
from dataclasses import dataclass
from datetime import date,timedelta
from math import isfinite,log
from fractions import Fraction

import numpy as np
from scipy.stats import chi2,binomtest

from .risk import tail_metrics

TRAIN_DAYS=250
TEST_DAYS=300
MIN_TRAIN=200
MIN_TEST=240
LEVELS=(.95,.99)


@dataclass(frozen=True)
class TailPoint:
    day: date
    origin: date
    actual: float
    var: float
    es: float
    training_n: int


def _loglike(success,fail,p):
    # 0*log(0) is zero, including boundary MLEs.
    if success and p<=0 or fail and p>=1:return float("-inf")
    return (success*log(p) if success else 0.)+(fail*log(1-p) if fail else 0.)


def _lr(alternative,null):
    return max(0.,2*(alternative-null))


def coverage_test(hits,alpha,*,allow_reference=True):
    n=len(hits);k=sum(hits)
    if not n:return {"status":"insufficient","statistic":None,"p_value":None,"exact_binomial_p":None}
    lr=_lr(_loglike(k,n-k,k/n),_loglike(k,n-k,alpha))
    # Exact binomial reference is not an exact test of rolling estimated
    # quantiles, serial dependence or discretized price changes.
    enough=allow_reference and min(n*alpha,n*(1-alpha))>=5
    return {"status":"reference_only" if enough else "insufficient_support",
            "statistic":lr,"p_value":float(chi2.sf(lr,1)) if enough else None,
            "exact_binomial_p":float(binomtest(k,n,alpha).pvalue) if enough else None}


def independence_test(dated_hits,*,allow_reference=True):
    counts=[[0,0],[0,0]]
    for day,hit in dated_hits.items():
        prev=day-timedelta(days=1)
        if prev in dated_hits:counts[int(dated_hits[prev])][int(hit)]+=1
    n00,n01=counts[0];n10,n11=counts[1]
    n=n00+n01+n10+n11
    out={"status":"insufficient_transitions","n00":n00,"n01":n01,"n10":n10,"n11":n11,
         "adjacent_pairs":n,"statistic":None,"p_value":None}
    if not n or not (n00+n01) or not (n10+n11) or not (n00+n10) or not (n01+n11):return out
    p=(n01+n11)/n
    lr=_lr(_loglike(n01,n00,n01/(n00+n01))+_loglike(n11,n10,n11/(n10+n11)),
           _loglike(n01+n11,n00+n10,p))
    expected=[row*q for row in (n00+n01,n10+n11) for q in (1-p,p)]
    enough=allow_reference and min(expected)>=5
    out.update(status="reference_only" if enough else "sparse_transition_cells",
               statistic=lr,p_value=float(chi2.sf(lr,1)) if enough else None)
    return out


def score(points,confidence,*,expected):
    """Reusable diagnostic on exact one-step, unique, matched loss forecasts."""
    if confidence not in LEVELS or type(expected) is not int or expected<0:
        raise ValueError("Unsupported confidence or calendar.")
    rows=sorted(points,key=lambda p:p.day)
    n=len(rows)
    if n>expected or len({p.day for p in rows})!=n or (n and (rows[-1].day-rows[0].day).days>=expected):
        raise ValueError("Duplicate or excess targets.")
    if any(type(p.day) is not date or type(p.origin) is not date or type(p.training_n) is not int
           or p.origin!=p.day-timedelta(days=1) or p.training_n<MIN_TRAIN
           or p.training_n>TRAIN_DAYS or p.es<p.var
           or not all(isfinite(x) for x in (p.actual,p.var,p.es)) for p in rows):
        raise ValueError("Invalid tail forecast evidence.")
    alpha=float(1-Fraction(str(confidence)))
    hits={p.day:p.actual>p.var for p in rows}
    ties=sum(p.actual==p.var for p in rows)
    k=sum(hits.values())
    mass=min((p.training_n*alpha for p in rows),default=0.)
    out={"confidence":confidence,"n":n,"expected":expected,"missing":expected-n,
         "exceptions":k,"expected_exceptions":n*alpha,"ties_at_var":ties,
         "exception_rate":k/n if n else None,"minimum_training_tail_mass":mass,
         "status":"insufficient_history","kupiec":None,"christoffersen":None,
         "conditional_coverage":None,"es_excess_diagnostic":None,"mean_pinball":None}
    if n<MIN_TEST or n*5<expected*4:return out
    # Nominal strict-exceedance probability is not equality for atoms.
    # Require adequate expected tail counts and no observed ties for the
    # reference p-values; still not a certification of assumptions.
    reference=not ties and mass>=10 and n*alpha>=5
    uc=coverage_test(list(hits.values()),alpha,allow_reference=reference)
    ind=independence_test(hits,allow_reference=reference)
    conditional=None
    # Christoffersen joint LR requires the same uninterrupted sequence for
    # unconditional and transition tests. Never bridge calendar gaps.
    if ind["statistic"] is not None and ind["adjacent_pairs"]==n-1:
        # Condition on the first observation: both likelihoods evaluate the
        # same n-1 transitions. Standalone Kupiec still uses all n targets.
        conditional_uc=coverage_test(list(hits.values())[1:],alpha,allow_reference=reference)
        lr=conditional_uc["statistic"]+ind["statistic"]
        conditional={"statistic":lr,"n":n-1,"p_value":float(chi2.sf(lr,2)) if
                     conditional_uc["p_value"] is not None and ind["p_value"] is not None else None}
    loss=np.asarray([p.actual for p in rows])
    q=np.asarray([p.var for p in rows]);es=np.asarray([p.es for p in rows])
    excess=np.maximum(loss-q,0.)
    # ES identity holds with atoms: E[(L-q)+] = alpha*(ES-q)
    # under calibrated conditional quantile and ES. Not a formal ES test.
    observed=float(excess.mean());predicted=float((alpha*(es-q)).mean())
    supported=mass>=10 and n*alpha>=10 and k>=10 and predicted>0
    out.update(status="evaluated_reference" if reference else "descriptive_only",
               kupiec=uc,christoffersen=ind,conditional_coverage=conditional,
               mean_pinball=float(np.mean(np.maximum(confidence*(loss-q),(confidence-1)*(loss-q)))),
               es_excess_diagnostic={"status":"descriptive" if supported else "insufficient_tail_support",
                   "observed_mean_excess":observed,"predicted_mean_excess":predicted,
                   "mean_residual":observed-predicted,
                   "excess_ratio":observed/predicted if supported else None,
                   "formal_test":False})
    return out


def walk_forward(changes,cutoff):
    """Fixed rolling historical VaR/ES; two signed adverse price directions."""
    if any(type(d) is not date or d>cutoff or not isfinite(v) for d,v in changes.items()):
        raise ValueError("Invalid changes.")
    start=cutoff-timedelta(days=TEST_DAYS-1)
    points={(side,level):[] for side in ("buy","sell") for level in LEVELS}
    observed=0
    for i in range(TEST_DAYS):
        day=start+timedelta(days=i)
        if day not in changes:continue
        observed+=1
        train=[v for d,v in changes.items() if day-timedelta(days=TRAIN_DAYS)<=d<day]
        if len(train)<MIN_TRAIN:continue
        for side,sign in (("buy",1),("sell",-1)):
            for level in LEVELS:
                tail=tail_metrics(np.asarray(train)*sign,level)
                points[side,level].append(TailPoint(day,day-timedelta(days=1),sign*changes[day],
                                                     tail["var"],tail["cvar"],len(train)))
    return {"version":1,"method":"rolling_historical_signed_price_changes",
            "unit":"EUR/MWh","train_days":TRAIN_DAYS,"test_days":TEST_DAYS,
            "test_start":start.isoformat(),"test_end":cutoff.isoformat(),
            "observed_test_changes":observed,"minimum_training_changes":MIN_TRAIN,
            "minimum_test_pairs":MIN_TEST,
            "sides":{side:{str(round(level*100)):score(points[side,level],level,expected=TEST_DAYS)
                          for level in LEVELS} for side in ("buy","sell")},
            "prospective_verified":False,"operational_certification":False,
            "limitation":"Latest acquired copies, not historical publication vintages. Signed price changes, not portfolio losses. Reference tests assume correctly specified continuous conditional quantiles and independent hits; rolling estimated quantiles, discreteness and serial dependence can invalidate reference p-values. ES excess diagnostic is not a formal ES test."}


def evaluate(archive,segment,product,now):
    from .gme_history_validation import validate
    from .gme_history import dated_price_movements
    from .gas_calendar import closed_gas_day
    cutoff=closed_gas_day(now)
    integrity=validate(archive,"igi",segment,now)
    if integrity["status"]=="review":
        result=walk_forward({},cutoff)
        result["status"]="integrity_review"
        return result
    changes,_=dated_price_movements(archive,segment,product,cutoff)
    result=walk_forward(changes,cutoff)
    result["status"]="evaluated" if result["sides"]["buy"]["95"]["n"]>=MIN_TEST else "insufficient_history"
    return result
