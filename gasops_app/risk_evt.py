"""Exploratory peaks-over-threshold fits on original observations only.

No extrapolation from resampled Monte Carlo runs or synthetic scenarios.
These engineering screening thresholds are not regulatory validation.
"""
from math import expm1, isfinite, log

import numpy as np

MIN_OBSERVATIONS=500
MIN_EXCEEDANCES=40
MIN_DISTINCT_EXCEEDANCES=20
THRESHOLDS=(.80,.85,.90)
REFERENCE=.85
LEVELS=(.95,.99)
MAX_SHAPE_SPREAD=.25
MAX_RELATIVE_SPREAD=.25


def _fit(excess):
    # SciPy is already installed by the econometric/scikit-learn stack.
    # Normalize to improve numerical conditioning; location must be zero.
    from scipy.stats import genpareto
    scale0=float(np.mean(excess))
    shape,_,scale=genpareto.fit(excess/scale0,floc=0)
    return float(shape),float(scale*scale0)


def _tail(u,rate,shape,scale,confidence):
    # P(X>x)=rate*(1+shape*(x-u)/scale)**(-1/shape)
    if not 0<1-confidence<rate:
        raise ValueError("Target quantile must exceed the threshold.")
    factor=log(rate/(1-confidence))
    excess=scale*factor if abs(shape)<1e-8 else scale*expm1(shape*factor)/shape
    var=u+excess
    es=var+(scale+shape*excess)/(1-shape)
    if not all(isfinite(x) for x in (var,es)) or not u<var<=es:
        raise ValueError("Invalid tail moments.")
    if shape<0 and es>=u-scale/shape:
        raise ValueError("Tail exceeds fitted finite endpoint.")
    return {"var":var,"cvar":es}


def diagnose(observations, *, expected=None):
    """Fixed threshold sensitivity on a retrospective original-period sample.

    Signed observations are allowed (e.g. adverse daily price movement);
    do not call this on simulated losses. No date or vintage guarantee is
    implied by this function: caller must validate identity and chronology.
    """
    values=np.asarray(observations,dtype=float)
    if values.ndim!=1 or not np.isfinite(values).all():
        raise ValueError("Original observations must be finite and one-dimensional.")
    n=len(values)
    expected=n if expected is None else expected
    if type(expected) is not int or expected<n:raise ValueError("Invalid expected observation count.")
    result={"version":1,"method":"gpd_pot_fixed_threshold_sensitivity",
            "status":"insufficient_history","n":n,"expected":expected,"missing":expected-n,
            "minimum_coverage":.8,"minimum_observations":MIN_OBSERVATIONS,
            "minimum_exceedances":MIN_EXCEEDANCES,"minimum_distinct_exceedances":MIN_DISTINCT_EXCEEDANCES,
            "threshold_quantiles":list(THRESHOLDS),"reference_quantile":REFERENCE,
            "max_shape_spread":MAX_SHAPE_SPREAD,"max_relative_tail_spread":MAX_RELATIVE_SPREAD,
            "original_tail_mass":{str(round(100*c)):n*(100-round(100*c))/100 for c in LEVELS},
            "fits":[],"estimates":None,"prospective_verified":False,"operational_promotion":False,
            "limitation":"Retrospective exploratory fit; threshold sensitivity is not a goodness-of-fit test or confidence interval. Serial dependence, regime shifts and vintage revisions are not controlled. No risk certification."}
    if n<MIN_OBSERVATIONS:return result
    if n*5<expected*4:
        result["status"]="insufficient_coverage"
        return result
    for q in THRESHOLDS:
        u=float(np.quantile(values,q))
        excess=values[values>u]-u
        count=len(excess)
        row={"threshold_quantile":q,"threshold":u,"exceedances":count,
             "distinct_exceedances":int(len(np.unique(excess))),"rate":count/n,
             "shape":None,"scale":None,"status":"insufficient_exceedances","tails":None}
        result["fits"].append(row)
        if count<MIN_EXCEEDANCES or row["distinct_exceedances"]<MIN_DISTINCT_EXCEEDANCES:continue
        # A mass of equal observations can make POT fits unidentifiable.
        try:
            shape,scale=_fit(excess)
            if not all(isfinite(x) for x in (shape,scale)) or scale<=0:
                row["status"]="invalid_fit";continue
            row.update(shape=shape,scale=scale)
            # MLE regularity and existence of finite conditional mean.
            if shape>=1:
                row["status"]="infinite_mean_or_unverified";continue
            if shape<=-.5 or np.any(1+shape*(excess/scale)<=0):
                row["status"]="nonregular_or_invalid_support";continue
            row["tails"]={str(round(100*c)):_tail(u,count/n,shape,scale,c) for c in LEVELS}
            row["status"]="fitted"
        except (ValueError,RuntimeError,ArithmeticError,RuntimeWarning,np.linalg.LinAlgError):
            row["status"]="fit_failed"
    fits=result["fits"]
    if any(r["status"]!="fitted" for r in fits):
        result["status"]="threshold_fit_unqualified"
        return result
    reference=next(r for r in fits if r["threshold_quantile"]==REFERENCE)
    shape_spread=max(r["shape"] for r in fits)-min(r["shape"] for r in fits)
    spread={}
    for level in ("95","99"):
        for metric in ("var","cvar"):
            v=[r["tails"][level][metric] for r in fits]
            denominator=reference["tails"][level][metric]-reference["threshold"]
            spread[level+"_"+metric]=(max(v)-min(v))/denominator
    result.update(shape_spread=shape_spread,relative_tail_spread=spread)
    if shape_spread>MAX_SHAPE_SPREAD or any(x>MAX_RELATIVE_SPREAD for x in spread.values()):
        result["status"]="threshold_unstable"
        return result
    result.update(status="exploratory_stable",estimates=reference["tails"])
    return result
