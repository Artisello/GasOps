"""Retrospective interval calibration, separate from operational forecasts."""
from math import isfinite
from statistics import mean

import pandas as pd

from .forecast import MODELS
from .predictive_validation import radius, MIN_CALIBRATION, NOMINAL

MIN_EVALUATION=12
ALPHA=1-NOMINAL


def _metrics(rows):
    if not rows:return None
    def score(a,lo,hi):
        return hi-lo+2/ALPHA*(max(lo-a,0)+max(a-hi,0))
    n=len(rows)
    below=sum(a<lo for a,lo,hi in rows)
    above=sum(a>hi for a,lo,hi in rows)
    coverage=(n-below-above)/n
    return {"n":n,"coverage_pct":100*coverage,"mean_width":mean(hi-lo for a,lo,hi in rows),
            "mean_interval_score":mean(score(a,lo,hi) for a,lo,hi in rows),
            "below_lower":below,"above_upper":above,
            "coverage_gap_pp":100*(coverage-NOMINAL)}


def calibration(schedules,by_model,*,grain,label_delay_periods=0):
    """Only call with traces validated against the fixed calendar by horizon audit.

    Each model/horizon has its own expanding error history. The current target
    and overlapping still-unrealized earlier forecasts cannot calibrate a band.
    Score only the fixed later 40% origin block. No model or interval selection.
    """
    if grain not in ("daily","monthly") or type(label_delay_periods) is not int or not 0<=label_delay_periods<=2:
        raise ValueError("Invalid calibration delay")
    offset=pd.DateOffset(days=label_delay_periods) if grain=="daily" else pd.DateOffset(months=label_delay_periods)
    result=[]
    for h,schedule in schedules.items():
        ordered=sorted(schedule)
        test=ordered[len(ordered)*3//5:]
        for model in MODELS:
            records=by_model[model][h]
            trace=[];empirical=[];native=[];matched_empirical=[]
            warmup=0;invalid=0;missing=0
            for key in test:
                p=records.get(key)
                if p is None:
                    missing+=1
                    continue
                history=[records[k] for k in ordered if k[0]<key[0] and k in records
                         and pd.Timestamp(k[1])+offset<=pd.Timestamp(key[0])]
                bound=radius([abs(r.actual-r.estimate) for r in history])
                if bound is None:
                    warmup+=1
                    continue
                lo=max(0.,p.estimate-bound);hi=p.estimate+bound
                if not all(isfinite(x) for x in (lo,hi)):
                    invalid+=1
                    continue
                empirical.append((p.actual,lo,hi))
                has_native=p.lower_80 is not None
                if has_native:
                    native.append((p.actual,p.lower_80,p.upper_80))
                    matched_empirical.append((p.actual,lo,hi))
                trace.append({"train_end":key[0],"target":key[1],
                              "calibration_n":len(history),
                              "last_calibration_target":max(r.period for r in history),
                              "radius":bound,"lower_80":lo,"upper_80":hi,
                              "covered":lo<=p.actual<=hi,"native_available":has_native})
            n=len(empirical)
            result.append({"model":model,"horizon":h,"expected":len(test),
                           "missing_pairs":missing,"insufficient_history":warmup,"invalid_band":invalid,
                           "evaluated":n,"empirical":_metrics(empirical),
                           "matched_native":_metrics(native),"matched_empirical":_metrics(matched_empirical),
                           "diagnostic_minimum_met":n>=MIN_EVALUATION,
                           "matched_minimum_met":len(native)>=MIN_EVALUATION,
                           "trace":trace})
    return {"version":1,"protocol":"expanding_matured_absolute_error_v1",
            "nominal_coverage":NOMINAL,"minimum_calibration_errors":MIN_CALIBRATION,
            "minimum_evaluation_pairs":MIN_EVALUATION,"assumed_label_delay_periods":label_delay_periods,
            "rows":result,"prospective_verified":False,"operational_intervals_changed":False,
            "limitation":"Retrospective revised labels, assumed availability; serial dependence and overlapping targets invalidate generic coverage guarantees. Native and empirical interval scores compared only on identical targets. No interval promotion."}
