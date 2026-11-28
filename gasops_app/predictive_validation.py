"""Chronological model selection, independent verification, empirical one-step bands.

Uses reconstructed historical forecasts of revised data, not archived vintages.
No provider or model fitting calls; no assertion of future coverage.
"""
from datetime import date,timedelta
from math import ceil,isfinite
from statistics import mean

MIN_SELECTION=18
MIN_TEST=12
MIN_CALIBRATION=20
NOMINAL=.8
BASELINE="Seasonal naive"


def _adjacent(a,b):
    try:
        x,y=date.fromisoformat(a),date.fromisoformat(b)
        return y-x==timedelta(days=1) or (x.day==y.day==1 and
            (y.year-x.year)*12+y.month-x.month==1)
    except (ValueError,TypeError):
        return False


def common_rows(projections):
    """Exclude duplicate, invalid and conflicting actual/origin records."""
    candidates={}
    for model,fit in projections.items():
        if not fit.points:continue
        rows={}
        duplicates=set();seen=set()
        for p in fit.backtest:
            if p.period in seen:duplicates.add(p.period)
            seen.add(p.period)
            if not _adjacent(p.train_end,p.period) or not all(isfinite(x) and x>=0 for x in (p.actual,p.estimate)):
                continue
            rows[p.period]=p
        for period in duplicates:rows.pop(period,None)
        if len(rows)>=12:candidates[model]=rows
    if not candidates:return {},[]
    common=sorted(set.intersection(*(set(rows) for rows in candidates.values())))
    common=[d for d in common if len({(rows[d].actual,rows[d].train_end) for rows in candidates.values()})==1]
    return candidates,common


def _mae(rows,periods):
    return mean(abs(rows[d].actual-rows[d].estimate) for d in periods)


def radius(errors):
    """Finite-sample empirical absolute error quantile, not a coverage guarantee."""
    if len(errors)<MIN_CALIBRATION:return None
    rank=ceil((len(errors)+1)*NOMINAL)
    return sorted(errors)[min(rank,len(errors))-1]


def select(projections):
    candidates,common=common_rows(projections)
    if len(candidates)<2 or BASELINE not in candidates or len(common)<MIN_SELECTION+MIN_TEST:
        return None,{"status":"insufficient","common_periods":len(common),
                     "reason":"Confronto indipendente non disponibile: servono modello stagionale e almeno 30 periodi comuni.",
                     "limitation":"Backtest ricostruito su dati storici revisionabili, non previsioni archiviate."}
    cut=max(MIN_SELECTION,int(len(common)*.6))
    cut=min(cut,len(common)-MIN_TEST)
    earlier,later=common[:cut],common[cut:]
    ranking={m:_mae(rows,earlier) for m,rows in candidates.items()}
    # In a tie prefer the simple baseline.
    selected=min(ranking,key=lambda m:(ranking[m],m!=BASELINE,m))
    rows=candidates[selected]
    selection_mae=ranking[selected]
    test_mae=_mae(rows,later)
    baseline_mae=_mae(candidates[BASELINE],later)
    errors=[abs(rows[d].actual-rows[d].estimate) for d in earlier]
    covered=[]
    for d in later:
        bound=radius(errors)
        if bound is not None:covered.append(abs(rows[d].actual-rows[d].estimate)<=bound)
        errors.append(abs(rows[d].actual-rows[d].estimate))
    bound=radius(errors)
    point=projections[selected].points[0]
    band=None
    if bound is not None and _adjacent(common[-1],point.period) and isfinite(point.estimate) and point.estimate>=0:
        upper=point.estimate+bound
        if isfinite(upper):
            band={"period":point.period,"lower":max(0.,point.estimate-bound),"upper":upper,
                  "samples":len(errors),"nominal":NOMINAL}
    deterioration=test_mae>1.5*selection_mae if selection_mae>0 else test_mae>0
    return selected,{"status":"evaluated","selection_from":earlier[0],"selection_to":earlier[-1],
        "selection_n":len(earlier),"test_from":later[0],"test_to":later[-1],"test_n":len(later),
        "selection_mae":selection_mae,"selection_scores":ranking,"test_mae":test_mae,
        "baseline_test_mae":baseline_mae,"beats_baseline":test_mae<baseline_mae,
        "deterioration":deterioration,"deterioration_threshold":1.5,
        "empirical_coverage":mean(covered) if covered else None,"coverage_n":len(covered),
        "one_step_band":band,
        "limitation":"Modelli con previsione attuale disponibile; selezione sul primo blocco e verifica sul successivo. Backtest ricostruito su dati revisionabili, non vintage archiviate. Fascia empirica a un passo; copertura futura non garantita. Peggioramento euristico, non prova di drift."}


# Fixed before evaluation; not tuned on the verification block.
ADAPTIVE_WINDOW=18
MIN_IMPROVEMENT=.05


def _adaptive_choice(candidates,periods):
    """Require material MAE improvement and no worse error in either half."""
    ranking={m:_mae(rows,periods) for m,rows in candidates.items()}
    split=len(periods)//2
    halves=(periods[:split],periods[split:])
    base=ranking[BASELINE]
    eligible=[BASELINE]
    if base>0:
        eligible.extend(m for m in candidates if m!=BASELINE
                        and ranking[m]<=base*(1-MIN_IMPROVEMENT)
                        and all(_mae(candidates[m],p)<=_mae(candidates[BASELINE],p) for p in halves))
    return min(eligible,key=lambda m:(ranking[m],m!=BASELINE,m)),ranking


def adaptive_select(projections):
    """Prequential one-step evaluation of a fixed selection rule.

    Each verification forecast uses only errors preceding that target.
    The next forecast may use the completed verification observations;
    the verification score is the policy's, not the final model's score.
    """
    candidates,common=common_rows(projections)
    insufficient={"status":"insufficient","policy":"adaptive_v1","common_periods":len(common),
                  "reason":"Selezione adattiva non verificabile: servono riferimento stagionale e almeno 30 periodi comuni.",
                  "limitation":"Backtest ricostruito su dati revisionabili; non vintage archiviate."}
    if len(candidates)<2 or BASELINE not in candidates or len(common)<ADAPTIVE_WINDOW+MIN_TEST:
        return None,insufficient
    # Compare forecasts for a common next period, not different horizons.
    target=projections[BASELINE].points[0].period
    if not _adjacent(common[-1],target) or any(projections[m].points[0].period!=target for m in candidates):
        return None,{**insufficient,"reason":"Ultima verifica e prossima previsione non allineate tra i modelli."}
    earlier=common[:ADAPTIVE_WINDOW]
    later=common[ADAPTIVE_WINDOW:]
    initial,ranking=_adaptive_choice(candidates,earlier)
    trace=[]
    errors=[]
    covered=[]
    for i,day in enumerate(later,start=ADAPTIVE_WINDOW):
        history=common[i-ADAPTIVE_WINDOW:i]
        chosen,_=_adaptive_choice(candidates,history)
        p=candidates[chosen][day]
        if history[-1]>p.train_end:
            return None,{**insufficient,"reason":"Origini del backtest non compatibili con le date di selezione."}
        error=abs(p.actual-p.estimate)
        bound=radius(errors)
        if bound is not None:covered.append(error<=bound)
        trace.append({"period":day,"train_end":p.train_end,"selection_to":history[-1],
                      "model":chosen,"absolute_error":error,
                      "baseline_absolute_error":abs(candidates[BASELINE][day].actual-candidates[BASELINE][day].estimate)})
        errors.append(error)
    recent=common[-ADAPTIVE_WINDOW:]
    selected,current_scores=_adaptive_choice(candidates,recent)
    test_mae=mean(errors)
    baseline_mae=mean(r["baseline_absolute_error"] for r in trace)
    split=len(errors)//2
    early_mae,late_mae=mean(errors[:split]),mean(errors[split:])
    deterioration=late_mae>1.5*early_mae if early_mae>0 else late_mae>0
    bound=radius(errors)
    point=projections[selected].points[0]
    band=None
    if bound is not None and isfinite(point.estimate) and point.estimate>=0 and isfinite(point.estimate+bound):
        band={"period":target,"lower":max(0.,point.estimate-bound),"upper":point.estimate+bound,
              "samples":len(errors),"nominal":NOMINAL}
    return selected,{"status":"evaluated","policy":"adaptive_v1",
        "selection_from":earlier[0],"selection_to":earlier[-1],"selection_n":len(earlier),
        "test_from":later[0],"test_to":later[-1],"test_n":len(later),
        "initial_model":initial,"selection_mae":ranking[initial],"selection_scores":ranking,
        "current_model":selected,"current_selection_from":recent[0],"current_selection_to":recent[-1],
        "current_selection_scores":current_scores,"minimum_improvement":MIN_IMPROVEMENT,
        "test_mae":test_mae,"baseline_test_mae":baseline_mae,"beats_baseline":test_mae<baseline_mae,
        "matches_baseline":test_mae==baseline_mae,"deterioration":deterioration,"deterioration_threshold":1.5,
        "empirical_coverage":mean(covered) if covered else None,"coverage_n":len(covered),
        "one_step_band":band,"trace":trace,
        "limitation":"Regola fissa: ultimi 18 errori a un passo, vantaggio MAE almeno 5% e non peggiore in entrambe le metà. Verifica progressiva della regola, non del modello finale; dati revisionabili e candidati oggi disponibili. Nessuna garanzia di prestazioni future; nessuna verifica multi-orizzonte. Fascia della regola da soli errori precedenti; peggioramento tra metà della verifica, non prova di drift."}
