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



# Fixed protocol, not tuned using the verification block.
SELECTION_NUMERATOR=3
SELECTION_DENOMINATOR=5
MIN_COVERAGE_NUMERATOR=4
MIN_COVERAGE_DENOMINATOR=5
MIN_GAIN=.05


def _enough(n,expected):
    return n>=MIN_PAIRS and n*MIN_COVERAGE_DENOMINATOR>=expected*MIN_COVERAGE_NUMERATOR


def _block(keys):
    return {"expected":len(keys),"origin_from":keys[0][0] if keys else None,
            "origin_to":keys[-1][0] if keys else None,
            "target_from":keys[0][1] if keys else None,
            "target_to":keys[-1][1] if keys else None}


def chronological_selection(schedules,by_model,*,grain="daily",label_delay_periods=0):
    """Freeze model choice before verification, using only matured selection targets.

    This is a retrospective, fixed-block diagnostic. Calendar maturity assumes
    immediate availability of the last training-period label; historical
    publication timestamps are not available.
    """
    if grain not in HORIZONS or type(label_delay_periods) is not int or not 0<=label_delay_periods<=2:
        raise ValueError("Invalid label-delay sensitivity")
    offset=pd.DateOffset(days=label_delay_periods) if grain=="daily" else pd.DateOffset(months=label_delay_periods)
    rows=[]
    for h,schedule in schedules.items():
        ordered=sorted(schedule)
        cut=len(ordered)*SELECTION_NUMERATOR//SELECTION_DENOMINATOR
        verification=ordered[cut:]
        first_test_origin=verification[0][0] if verification else None
        # A long-horizon target in the selection block can extend into the
        # verification origins. Its error cannot be used at the first test origin.
        selection=[k for k in ordered[:cut] if first_test_origin is not None and
                   pd.Timestamp(k[1])+offset<=pd.Timestamp(first_test_origin)]
        purged=len(ordered[:cut])-len(selection)
        baseline=by_model[BASELINE][h]
        selection_keys=[k for k in selection if k in baseline]
        selection_baseline=_scores([baseline[k] for k in selection_keys])
        baseline_ready=_enough(len(selection_keys),len(selection))
        candidates=[]
        eligible=[]
        for model in MODELS:
            records=by_model[model][h]
            pairs=[k for k in selection_keys if k in records]
            score=_scores([records[k] for k in pairs])
            same_sample=len(pairs)==len(selection_keys) and bool(pairs)
            reason=("insufficient_baseline_selection" if not baseline_ready else
                    "incomplete_common_selection_sample" if not same_sample else
                    "baseline" if model==BASELINE else
                    "no_baseline_advantage" if selection_baseline["mae"]<=0 or
                    score["mae"]>selection_baseline["mae"]*(1-MIN_GAIN) else "eligible")
            if reason in ("baseline","eligible"):eligible.append((score["mae"],model))
            candidates.append({"model":model,"paired_n":len(pairs),"same_selection_sample":same_sample,
                               "score":score,"reason":reason})
        selected=min(eligible,key=lambda v:(v[0],v[1]!=BASELINE,v[1]))[1] if eligible else None
        # Only the already frozen choice is evaluated. Never replace a losing
        # or missing challenger with a model that looks better in verification.
        test_baseline=[k for k in verification if k in baseline]
        test_model=by_model[selected][h] if selected is not None else {}
        test_keys=[k for k in test_baseline if k in test_model]
        test_score=_scores([test_model[k] for k in test_keys])
        test_base_score=_scores([baseline[k] for k in test_keys])
        sufficient=selected is not None and _enough(len(test_keys),len(verification))
        outcome=("selection_insufficient" if selected is None else
                 "verification_insufficient" if not sufficient else
                 "baseline_reference" if selected==BASELINE else
                 "challenger_beats_baseline" if test_score["mae"]<test_base_score["mae"] else
                 "challenger_not_better")
        rows.append({"horizon":h,"selected_model":selected,"status":outcome,
                     "selection":{**_block(selection),"baseline_n":len(selection_keys),
                                  "baseline_score":selection_baseline,"candidates":candidates},
                     "purged_origins":purged,
                     "verification":{**_block(verification),"baseline_n":len(test_baseline),
                                     "paired_n":len(test_keys),"candidate_available":sum(k in test_model for k in verification),
                                     "missing_pairs":len(verification)-len(test_keys),"score":test_score,
                                     "baseline_score":test_base_score,
                                     "beats_baseline":test_score["mae"]<test_base_score["mae"] if sufficient else None,
                                     "paired_origins":[{"train_end":k[0],"target":k[1]} for k in test_keys]},
                     "decision_frozen_before_verification":selected is not None,
                     "model_promotion":False})
    return {"version":1,"protocol":"fixed_origin_split_purged_v1","selection_fraction":.6,
            "minimum_pairs":MIN_PAIRS,"minimum_coverage":.8,"minimum_selection_mae_gain":MIN_GAIN,
            "assumed_label_delay_periods":label_delay_periods,
            "rows":rows,"prospective_verified":False,"model_promotion":False,
            "limitation":"Fixed chronological split on revised calendar data. Selection targets must mature by first verification training origin plus the stated delay rule (target + delay <= origin). Delay affects selection labels only, not model input training. Identical selection sample required; verification does not reselect. No historical publication-vintage or statistical significance claim."}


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
    from .horizon_calibration import calibration
    return {"version":1,"scope":"retrospective_revised_calendar","grain":grain,
            "horizons":list(HORIZONS[grain]),"minimum_pairs":MIN_PAIRS,"rows":rows,
            "chronological_selection":chronological_selection(schedules,by_model,grain=grain),
            "interval_calibration":calibration(schedules,by_model,grain=grain),
            "interval_delay_sensitivity":[calibration(schedules,by_model,grain=grain,label_delay_periods=d) for d in (1,2)],
            "label_delay_sensitivity":[chronological_selection(schedules,by_model,grain=grain,label_delay_periods=d) for d in (1,2)],
            "trace_diagnostics":{m:{"final_forecast_available":bool(projections[m].points),
                                    **projections[m].horizon_diagnostics} for m in MODELS if m in projections},
            "prospective_verified":False,"model_promotion":False,
            "limitation":"Pairwise common origins and targets, revised historical labels; no archived publication vintages or independent prospective accuracy. Model-specific sample sets are not rankings."}
