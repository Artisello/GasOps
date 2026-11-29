"""Retrospective horizon audit; no model promotion or publication-vintage claim."""
from math import isfinite, sqrt
from statistics import mean

import pandas as pd

from .forecast import MODELS
from .predictive_validation import BASELINE

HORIZONS={"daily":(1,3,7,14),"monthly":(1,2,3,6)}
HOLDOUT={"daily":56,"monthly":30}
MIN_PAIRS=12


def _scores(rows):
    if not rows:return None
    errors=[p.estimate-p.actual for p in rows]
    total=sum(p.actual for p in rows)
    return {"mae":mean(map(abs,errors)),"rmse":sqrt(mean(e*e for e in errors)),
            "bias":mean(errors),"wape_pct":100*sum(map(abs,errors))/total if total else None}


def audit(series,grain,projections):
    """Fixed origin calendar independent of model availability and missing labels.

    Each candidate is paired with Seasonal naive on identical origin/target
    dates. Pairwise scores across different candidate sets are not rankings.
    All targets derive from revised historical data, not archived vintages.
    """
    if grain not in HORIZONS:raise ValueError("Unsupported forecast grain")
    freq="D" if grain=="daily" else "MS"
    if (not isinstance(series.index,pd.DatetimeIndex) or series.index.tz is not None
            or not series.index.is_monotonic_increasing or series.index.has_duplicates
            or not series.index.equals(series.index.normalize())
            or grain=="monthly" and any(series.index.day!=1)):
        raise ValueError("Invalid forecast calendar")
    series=series.asfreq(freq)
    cut=max(1,len(series)-HOLDOUT[grain])
    schedules={}
    for h in HORIZONS[grain]:
        schedules[h]={(series.index[i-1].date().isoformat(),
                       series.index[i+h-1].date().isoformat()):series.iloc[i+h-1]
                      for i in range(cut,len(series)-h+1)}
    by_model={}
    for model in MODELS:
        fit=projections.get(model)
        records={h:{} for h in HORIZONS[grain]}
        if fit is not None:
            if fit.model!=model:raise ValueError("Forecast model identity mismatch")
            for p in fit.horizon_backtest:
                if p.horizon not in schedules:raise ValueError("Unexpected horizon")
                key=(p.train_end,p.period)
                schedule=schedules[p.horizon]
                if key not in schedule or key in records[p.horizon]:
                    raise ValueError("Invalid or duplicate origin/target")
                label=schedule[key]
                if not all(isfinite(v) and v>=0 for v in (label,p.actual,p.estimate)) or p.actual!=label:
                    raise ValueError("Backtest actual differs from frozen historical label")
                if (p.lower_80 is None)!=(p.upper_80 is None) or (p.lower_80 is not None and
                    (not all(isfinite(v) for v in (p.lower_80,p.upper_80)) or
                     not 0<=p.lower_80<=p.estimate<=p.upper_80)):
                    raise ValueError("Invalid recorded interval")
                records[p.horizon][key]=p
        by_model[model]=records
    rows=[]
    for h,schedule in schedules.items():
        labels={key for key,v in schedule.items() if isfinite(v) and v>=0}
        baseline=by_model[BASELINE][h]
        for model in MODELS:
            candidate=by_model[model][h]
            common=sorted(candidate.keys() & baseline.keys())
            a=[candidate[k] for k in common];b=[baseline[k] for k in common]
            intervals=[p for p in a if p.lower_80 is not None]
            rows.append({"model":model,"horizon":h,"expected":len(schedule),
                "actual_available":len(labels),"actual_missing":len(schedule)-len(labels),
                "candidate_available":len(candidate),"baseline_available":len(baseline),
                "paired_n":len(common),"unpaired":len(schedule)-len(common),
                "candidate_score":_scores(a),"baseline_score":_scores(b),
                "interval_n":len(intervals),
                "interval_coverage_80_pct":100*mean(p.lower_80<=p.actual<=p.upper_80 for p in intervals) if intervals else None,
                "diagnostic_minimum_met":len(common)>=MIN_PAIRS,
                "origin_from":min(schedule)[0] if schedule else None,
                "origin_to":max(schedule)[0] if schedule else None,
                "paired_origins":[{"train_end":k[0],"target":k[1]} for k in common]})
    return {"version":1,"scope":"retrospective_revised_calendar","grain":grain,
            "horizons":list(HORIZONS[grain]),"minimum_pairs":MIN_PAIRS,"rows":rows,
            "prospective_verified":False,"model_promotion":False,
            "limitation":"Pairwise common origins and targets, revised historical labels; no archived publication vintages or independent prospective accuracy. Model-specific sample sets are not rankings."}
