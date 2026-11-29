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


# Fixed before evaluation; not optimized on the archive or live observations.
GUARD_WINDOW=12
GUARD_MIN_GAIN=.05


def _guard(proposed,shadow,realized):
    """Use only previously completed one-step comparisons, never target errors."""
    if proposed==BASELINE:return BASELINE,"candidate_baseline"
    if len(shadow)<GUARD_WINDOW:return BASELINE,"insufficient_policy_history"
    for subset in (shadow,shadow[-GUARD_WINDOW:]):
        base=mean(r["baseline_absolute_error"] for r in subset)
        loss=mean(r["absolute_error"] for r in subset)
        if base<=0 or loss>base*(1-GUARD_MIN_GAIN):
            return BASELINE,"shadow_advantage_insufficient"
    # The deployed rule must not itself be worse on the recent completed
    # targets. Equality is allowed (warm-up uses the baseline).
    recent=realized[-GUARD_WINDOW:]
    if recent and mean(r["absolute_error"] for r in recent)>mean(r["baseline_absolute_error"] for r in recent):
        return BASELINE,"guarded_recent_underperformance"
    return proposed,"challenger_eligible"


def guarded_select(projections):
    """Prequential replay of the exact conservative decision rule.

    The original adaptive rule runs in shadow on the same common targets.
    Both shadow and guarded outcomes are appended only after each decision.
    The final choice uses all completed comparisons, not the next actual.
    """
    proposed,original=adaptive_select(projections)
    if proposed is None:
        return None,{**original,"policy":"guarded_v2"}
    candidates,_=common_rows(projections)
    shadow=[];trace=[];errors=[];covered=[]
    for row in original["trace"]:
        selected,reason=_guard(row["model"],shadow,trace)
        day=row["period"]
        p=candidates[selected][day]
        error=abs(p.actual-p.estimate)
        bound=radius(errors)
        if bound is not None:covered.append(error<=bound)
        trace.append({**row,"model":selected,"absolute_error":error,
                      "shadow_model":row["model"],"decision_reason":reason,
                      "prior_policy_n":len(shadow)})
        shadow.append(row)
        errors.append(error)
    selected,reason=_guard(proposed,shadow,trace)
    base=original["baseline_test_mae"]
    mae=mean(errors)
    split=len(errors)//2
    early,late=mean(errors[:split]),mean(errors[split:])
    bound=radius(errors)
    point=projections[selected].points[0]
    band=None
    if bound is not None and isfinite(point.estimate) and point.estimate>=0 and isfinite(point.estimate+bound):
        band={"period":point.period,"lower":max(0.,point.estimate-bound),"upper":point.estimate+bound,
              "samples":len(errors),"nominal":NOMINAL}
    return selected,{**original,"policy":"guarded_v2","current_model":selected,
        "shadow_current_model":proposed,"decision_reason":reason,
        "guard_min_history":GUARD_WINDOW,"guard_min_gain":GUARD_MIN_GAIN,
        "shadow_test_mae":original["test_mae"],"shadow_trace":shadow,
        "test_mae":mae,"beats_baseline":mae<base,"matches_baseline":mae==base,
        "deterioration":late>1.5*early if early>0 else late>0,
        "empirical_coverage":mean(covered) if covered else None,"coverage_n":len(covered),
        "one_step_band":band,"trace":trace,
        "limitation":"Regola prudente: riferimento stagionale durante i primi 12 confronti della regola adattiva; challenger solo con vantaggio MAE almeno 5% della regola ombra sia complessivo sia negli ultimi 12 periodi, oltre ai criteri adattivi originali e senza peggioramento recente rispetto al riferimento della regola prudente. Ogni scelta usa soltanto errori precedenti. Backtest ricostruito su dati revisionabili, non vintage archiviate; verifica a un passo, non multi-orizzonte. Nessuna garanzia di superiorità futura."}


GUARD_LABELS={
    "candidate_baseline":"Riferimento stagionale preferito dalla selezione recente.",
    "insufficient_policy_history":"Riferimento stagionale: storia della regola adattiva insufficiente.",
    "shadow_advantage_insufficient":"Riferimento stagionale: vantaggio della regola adattiva non dimostrato.",
    "guarded_recent_underperformance":"Riferimento stagionale: regola prudente peggiore negli ultimi confronti.",
    "challenger_eligible":"Modello alternativo ammesso dai controlli storici a un passo.",
}


def decision_label(validation):
    return GUARD_LABELS.get(validation.get("decision_reason"))
