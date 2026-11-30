"""Retrospective IGI movement validation, not trading or point-in-time proof.

No price paths, product identifiers, or per-day results leave this module.
A fixed calendar holdout is scored on common eligible targets only.
"""
from datetime import timedelta
import math
import numpy as np

from . import gme_history as h
from .gme_history_validation import validate
from .gas_calendar import closed_gas_day

TRAIN_DAYS=180
TEST_DAYS=90
MIN_TRAIN=144
MIN_TEST=72
ALPHA=.20


def walk_forward(changes,cutoff):
    """Fixed rolling 180-calendar-day window, trailing 90 target days.

    A target change on d uses only change observations dated before d.
    Missing adjacent dates remain gaps; no tuning on the holdout.
    """
    if any(d>cutoff or not math.isfinite(v) for d,v in changes.items()):
        raise ValueError("Invalid change chronology or value.")
    start=cutoff-timedelta(days=TEST_DAYS-1)
    actual=0;paired=[]
    insufficient=0
    for i in range(TEST_DAYS):
        day=start+timedelta(days=i)
        if day not in changes:continue
        actual+=1
        train=[v for d,v in changes.items() if day-timedelta(days=TRAIN_DAYS)<=d<day]
        if len(train)<MIN_TRAIN:
            insufficient+=1;continue
        lo,median,hi=np.quantile(train,[ALPHA/2,.5,1-ALPHA/2])
        y=changes[day]
        score=hi-lo+(2/ALPHA)*(max(lo-y,0)+max(y-hi,0))
        paired.append((abs(y-median),abs(y),float(lo<=y<=hi),float(y<lo),
                       float(y>hi),float(hi-lo),float(score)))
    n=len(paired)
    out={"status":"insufficient_history","train_calendar_days":TRAIN_DAYS,
         "minimum_train_changes":MIN_TRAIN,"test_calendar_days":TEST_DAYS,
         "minimum_test_pairs":MIN_TEST,"test_start":start.isoformat(),"test_end":cutoff.isoformat(),
         "observed_test_changes":actual,"paired_test_changes":n,"missing_test_changes":TEST_DAYS-actual,
         "insufficient_training_targets":insufficient,"nominal_coverage":1-ALPHA,
         "metrics":None,"prospective_verified":False,"operational_certification":False,
         "limitation":"Latest acquired copies, not historical publication vintages. Median change versus zero-change baseline, 80% empirical interval. Not portfolio losses, not a VaR/ES backtest or trading signal."}
    if n<MIN_TEST:return out
    mae,baseline,coverage,below,above,width,score=np.mean(paired,axis=0)
    out.update(status="evaluated",metrics={"median_change_mae_eur_mwh":float(mae),
        "zero_change_mae_eur_mwh":float(baseline),"mae_gain_pct":float(100*(1-mae/baseline)) if baseline>0 else None,
        "interval_coverage":float(coverage),"below_interval":int(round(below*n)),
        "above_interval":int(round(above*n)),"mean_width_eur_mwh":float(width),
        "mean_interval_score_eur_mwh":float(score)})
    return out


def evaluate(archive,segment,product,now):
    audit=validate(archive,"igi",segment,now)
    cutoff=closed_gas_day(now)
    if audit["status"]=="review":
        result=walk_forward({},cutoff)
        result["status"]="integrity_review"
        return result
    changes,_=h.dated_price_movements(archive,segment,product,cutoff)
    return walk_forward(changes,cutoff)
