"""Retrospective conditional variance of signed daily IGI changes.

Fixed zero conditional mean; forecasts of variance in (EUR/MWh)^2.
No price paths or fitted daily parameters exported. Missing days break
the recursion. No model selection or operational promotion.
"""
from datetime import date,timedelta
from math import isfinite,sqrt,log
import numpy as np
from scipy.optimize import minimize
from scipy.stats import norm
from .risk_backtest import LEVELS,TRAIN_DAYS,MIN_TRAIN

TEST_DAYS=90
MIN_TEST=72
LAMBDA=.94
MODELS=("historical","ewma","garch")
FLOOR=1e-10


def ewma(values):
    """Fixed lambda; first 20 observed changes initialize second moment."""
    x=np.asarray(values,dtype=float)
    if x.ndim!=1 or len(x)<20 or not np.isfinite(x).all():
        raise ValueError("Invalid EWMA input.")
    v=float(np.mean(x[:20]**2))
    if not isfinite(v) or v<=0:raise ValueError("Degenerate volatility.")
    for y in x[20:]:v=LAMBDA*v+(1-LAMBDA)*y*y
    if not isfinite(v) or v<=0:raise ValueError("Invalid variance.")
    return float(v)


def _recursion(x,omega,alpha,beta,initial):
    v=initial
    total=0.
    # Conditional variance for x[t] uses only x[t-1].
    for y in x:
        if not isfinite(v) or v<=FLOOR:return float("inf"),None
        total+=log(v)+y*y/v
        v=omega+alpha*y*y+beta*v
    return .5*total,float(v)


def garch(values):
    """Gaussian QMLE, normalized scale, constrained stationary GARCH(1,1)."""
    x=np.asarray(values,dtype=float)
    if x.ndim!=1 or len(x)<MIN_TRAIN or not np.isfinite(x).all():
        raise ValueError("Invalid GARCH input.")
    scale=float(np.mean(x*x))
    if not isfinite(scale) or scale<=0:raise ValueError("Degenerate volatility.")
    x=x/sqrt(scale)
    if np.ptp(x*x)<1e-10:raise ValueError("Conditional variance dynamics not identifiable.")
    # Initialization using an earlier prefix; score likelihood only after it.
    initial=max(float(np.mean(x[:20]**2)),FLOOR*10)
    sample=x[20:]
    def objective(p):
        return _recursion(sample,*p,initial)[0]/len(sample)
    constraint={"type":"ineq","fun":lambda p:.995-p[1]-p[2]}
    result=minimize(objective,[.05,.10,.85],method="SLSQP",
                    bounds=((1e-6,5.),(0.,.995),(0.,.995)),
                    constraints=(constraint,),options={"maxiter":100,"ftol":1e-8})
    if not result.success or not np.isfinite(result.x).all() or not isfinite(result.fun):
        raise ValueError("GARCH fit did not converge.")
    omega,alpha,beta=map(float,result.x)
    if omega<=0 or alpha<0 or beta<0 or alpha+beta>.995+1e-9:
        raise ValueError("Nonstationary GARCH fit.")
    _,v=_recursion(sample,omega,alpha,beta,initial)
    if v is None or not isfinite(v*scale) or v*scale<=0:
        raise ValueError("Invalid GARCH variance.")
    return {"variance":v*scale,"omega":omega*scale,"alpha":alpha,"beta":beta}


def _training(changes,day):
    # No recursion across a missing calendar day. Use most recent
    # uninterrupted suffix, capped at 250 calendar days.
    values=[]
    for i in range(1,TRAIN_DAYS+1):
        d=day-timedelta(days=i)
        if d not in changes:break
        values.append(changes[d])
    return np.asarray(values[::-1],dtype=float)


def next_variances(changes,cutoff):
    """Separate latest one-step conditional variance candidates, not a live quote."""
    train=_training(changes,cutoff+timedelta(days=1))
    result={"origin":cutoff.isoformat(),"target":(cutoff+timedelta(days=1)).isoformat(),
            "training_n":len(train),"status":"insufficient_history","models":{}}
    if len(train)<MIN_TRAIN:return result
    try:
        v=float(np.mean(train*train))
        if not isfinite(v) or v<=0:raise ValueError("Degenerate volatility.")
        result["models"]["historical"]={"volatility_eur_mwh":sqrt(v)}
        result["models"]["ewma"]={"volatility_eur_mwh":sqrt(ewma(train))}
        fit=garch(train)
        result["models"]["garch"]={"volatility_eur_mwh":sqrt(fit["variance"]),
                                   "alpha":fit["alpha"],"beta":fit["beta"],"persistence":fit["alpha"]+fit["beta"]}
    except (ValueError,RuntimeError,ArithmeticError,np.linalg.LinAlgError):
        result["status"]="partial_fit"
        return result
    result["status"]="candidates_only"
    return result


def _scores(rows):
    v=np.asarray([r[1] for r in rows])
    y=np.asarray([r[0] for r in rows])
    return {"qlike":float(np.mean(np.log(v)+y*y/v)),
            "variance_mse":float(np.mean((y*y-v)**2)),
            "mean_forecast_volatility":float(np.mean(np.sqrt(v))),
            "mean_realized_squared_change":float(np.mean(y*y)),
            "n":len(rows)}


def walk_forward(changes,cutoff):
    if type(cutoff) is not date or any(type(d) is not date or d>cutoff or not isfinite(v) for d,v in changes.items()):
        raise ValueError("Invalid dated changes.")
    start=cutoff-timedelta(days=TEST_DAYS-1)
    rows={m:[] for m in MODELS}
    tails={m:{side:{str(round(c*100)):[] for c in LEVELS} for side in ("buy","sell")} for m in MODELS}
    observed=eligible=failed=degenerate=0
    for i in range(TEST_DAYS):
        day=start+timedelta(days=i)
        if day not in changes:continue
        observed+=1
        train=_training(changes,day)
        if len(train)<MIN_TRAIN:continue
        eligible+=1
        historical=float(np.mean(train*train))
        if not isfinite(historical) or historical<=0:
            degenerate+=1;continue
        try:
            variances={"historical":historical,"ewma":ewma(train),"garch":garch(train)["variance"]}
        except (ValueError,RuntimeError,ArithmeticError,np.linalg.LinAlgError):
            failed+=1;continue
        if any(not isfinite(v) or v<=0 for v in variances.values()):
            failed+=1;continue
        y=changes[day]
        for m,v in variances.items():
            rows[m].append((y,v))
            for side,sign in (("buy",1),("sell",-1)):
                for c in LEVELS:
                    z=float(norm.ppf(c));sd=sqrt(v)
                    q=sd*z;es=sd*float(norm.pdf(z))/(1-c)
                    tails[m][side][str(round(c*100))].append((sign*y,q,es))
    n=len(rows["historical"])
    result={"version":1,"status":"insufficient_history","test_start":start.isoformat(),
            "test_end":cutoff.isoformat(),"test_days":TEST_DAYS,"train_days":TRAIN_DAYS,
            "minimum_contiguous_training":MIN_TRAIN,"minimum_common_test":MIN_TEST,
            "observed_targets":observed,"eligible_training_targets":eligible,"fit_failures":failed,
            "degenerate_targets":degenerate,"common_targets":n,"lambda":LAMBDA,
            "models":None,"next_day":next_variances(changes,cutoff),"prospective_verified":False,"operational_certification":False,
            "limitation":"Fixed zero-mean Gaussian conditional tails; QLIKE on squared changes as noisy variance proxy. Common successful fits only; no model promotion. Latest revised copies, not point-in-time. Tail counts descriptive, not formal VaR/ES inference."}
    if n<MIN_TEST:return result
    metrics={}
    for m in MODELS:
        measures=_scores(rows[m])
        tail_metrics={}
        for side,levels in tails[m].items():
            tail_metrics[side]={}
            for c,values in levels.items():
                a=1-int(c)/100
                y,q,es=np.asarray(values).T
                tail_metrics[side][c]={"exceptions":int(np.sum(y>q)),"ties":int(np.sum(y==q)),
                    "expected_exceptions":n*a,"mean_pinball":float(np.mean(np.maximum((1-a)*(y-q),-a*(y-q)))),
                    "mean_es_excess_residual":float(np.mean(np.maximum(y-q,0)-a*(es-q))),
                    "inference_supported":False}
        metrics[m]={**measures,"tails":tail_metrics}
    result.update(status="evaluated",models=metrics)
    return result


def evaluate(archive,segment,product,now):
    from .gme_history_validation import validate
    from .gme_history import dated_price_movements
    from .gas_calendar import closed_gas_day
    cutoff=closed_gas_day(now)
    if validate(archive,"igi",segment,now)["status"]=="review":
        r=walk_forward({},cutoff);r["status"]="integrity_review";return r
    changes,_=dated_price_movements(archive,segment,product,cutoff)
    return walk_forward(changes,cutoff)
