"""Bounded retrospective SRG daily forecast and path-bootstrap demand risk.

No network, no national balance or price/settlement implication.
"""
from datetime import date,timedelta
import numpy as np
import pandas as pd

from .gas_calendar import closed_gas_day
from .temporal_provenance import srg_acquired
from .models import Kind
from .quality import inspect
from .public_data import SourceUnavailable
from . import entsog
from .risk import tail_metrics
from .forecast_calendar import seasonal_reference

WINDOW=entsog.FORECAST_DAYS
ANNUAL_MIN_DAYS=730
ANNUAL_MIN_OBS=650
ANNUAL_BACKTEST_DAYS=730
ANNUAL_SELECTION_DAYS=365
MIN_ANNUAL_SELECTION_DAYS=90
RESERVED_CALIBRATION_DAYS=180
ANNUAL="Seasonal regression"
ADAPTIVE="Seasonal regression · recent level"
AUTOREGRESSIVE="Ridge · direct 7-day path"
ENSEMBLE="Ensemble · seasonal + Ridge"
MIN_RIDGE_PATHS=120
LEVEL_DAYS=7
LEVEL_WEIGHT=.5
HORIZON=7
MIN_TRAIN=14
MIN_SELECTION=14
MIN_PATHS=20
SEASON_RADIUS_DAYS=45
MIN_SEASON_NONOVERLAP=4
SEED=42
SIMULATIONS=10000
BASELINE="weekly_naive"
CHALLENGER="weekday_median"


def cached_bundle(store,now):
    """Reuse the bounded SRG window cache and existing monthly SRG snapshots.

    No retrieve/load calls; never touch API credentials or use bundled demo data.
    """
    last=closed_gas_day(now)
    first=last-timedelta(days=WINDOW-1)
    months=[m for _,_,m in entsog.cached_windows(store,first,last,now)]
    try:return entsog.combine(months,first,last)
    except SourceUnavailable:return None


def history(bundle,now,*,usable=None):
    if (bundle is None or bundle.origin.name!="ENTSOG · aggregati di prelievo SRG"
        or bundle.origin.archive or bundle.origin.kind not in (Kind.LIVE,Kind.HISTORICAL)
        or bundle.origin.grain!="daily" or bundle.origin.retrieved_at>now):
        return None
    end=pd.Timestamp(closed_gas_day(now))
    calendar=pd.date_range(end-timedelta(days=WINDOW-1),end)
    values=(inspect(bundle,now).usable if usable is None else usable).reindex(calendar)
    sectors=["distribution_gwh","industry_gwh","power_gwh"]
    complete=values[sectors].notna().all(axis=1)
    total=values[sectors].sum(axis=1,min_count=3)
    valid=complete & np.isclose(total,values.demand_gwh,rtol=0,atol=1e-6)
    series=values.demand_gwh.where(valid)
    raw=bundle.rows
    flags={}
    for d,group in raw.groupby("period"):
        try:day=pd.Timestamp(d)
        except (ValueError,TypeError):continue
        if len(group.drop_duplicates())!=1:
            if day in series.index:series.loc[day]=np.nan
            continue
        flag=str(group.iloc[0]["source_flag"]).split()
        acquired=srg_acquired(" ".join(flag),None,now)
        if ("versioni_in_conflitto" in flag or "aggregati_incompleti" in flag
            or acquired is None or day.date()>closed_gas_day(acquired)):
            if day in series.index:series.loc[day]=np.nan
        flags[d]=flag
    return series,flags


def _annual_evidence(train,*,historical=False):
    """Explain the exact readiness window without changing its threshold."""
    days=365 if historical else ANNUAL_MIN_DAYS
    minimum=330 if historical else ANNUAL_MIN_OBS
    month_minimum=20 if historical else 40
    window=train.iloc[-days:]
    recent=window.dropna()
    per_month=recent.groupby(recent.index.month).size()
    months=[{"month":m,"valid_days":int(per_month.get(m,0)),
             "required_days":month_minimum,
             "missing_days":max(0,month_minimum-int(per_month.get(m,0)))}
            for m in range(1,13)]
    return {"first":window.index[0].date().isoformat() if len(window) else None,
            "last":window.index[-1].date().isoformat() if len(window) else None,
            "calendar_days":len(window),"required_calendar_days":days,
            "valid_days":len(recent),"required_valid_days":minimum,
            "months":months,
            "ready":len(train)>=days and len(recent)>=minimum and all(m["missing_days"]==0 for m in months)}


def _annual_ready(train,*,historical=False):
    # Keep the hot historical replay path lightweight.
    days=365 if historical else ANNUAL_MIN_DAYS
    minimum=330 if historical else ANNUAL_MIN_OBS
    if len(train)<days:return False
    recent=train.iloc[-days:].dropna()
    per_month=recent.groupby(recent.index.month).size()
    return len(recent)>=minimum and all(per_month.get(m,0)>=(20 if historical else 40) for m in range(1,13))


def _models(train):
    return (BASELINE,ANNUAL,ADAPTIVE,AUTOREGRESSIVE,ENSEMBLE) if _annual_ready(train) else (BASELINE,CHALLENGER)


def _annual_pair(train,dates):
    """Fixed correction based on the last fully observed out-of-sample week.

    Both fits use only observations available by their respective origins.
    The fixed half-weight is not optimized on selection or calibration.
    """
    if not (_annual_ready(train) or _annual_ready(train,historical=True)):
        missing=np.full(len(dates),np.nan)
        return missing,missing.copy()
    from .forecast import _baseline
    ordinary=_baseline(train,dates,True,ANNUAL)
    recent=train.iloc[-LEVEL_DAYS:]
    previous=train.iloc[:-LEVEL_DAYS]
    if (len(recent)!=LEVEL_DAYS or not recent.notna().all()
            or not (_annual_ready(previous) or _annual_ready(previous,historical=True))):
        return ordinary,np.full(len(dates),np.nan)
    earlier=_baseline(previous,recent.index,True,ANNUAL)
    correction=LEVEL_WEIGHT*float(np.mean(recent.to_numpy()-earlier))
    return ordinary,np.maximum(0,ordinary+correction)


def _ridge_path(train,dates):
    """Direct multi-output Ridge: every historical target is fully matured.

    Index is the first target day, not the issue timestamp. The seven input
    days precede it; the seven labels must all end by the current cutoff.
    Calendar features are deterministic. No recursive actuals or HDD.
    """
    from .forecast import direct_ridge_path
    if len(dates)!=HORIZON:
        return np.full(HORIZON,np.nan),{"training_paths":0,"minimum_paths":MIN_RIDGE_PATHS,
            "training_first":None,"training_last":None,"training_days":0,
            "input_days":HORIZON,"output_days":HORIZON,"publication_vintages_verified":False}
    return direct_ridge_path(train,dates,input_periods=HORIZON,minimum_paths=MIN_RIDGE_PATHS)


def _predictions(train,dates,models,*,evidence=None):
    result={}
    if AUTOREGRESSIVE in models or ENSEMBLE in models:
        result[AUTOREGRESSIVE],info=_ridge_path(train,dates)
        if evidence is not None:evidence.update(info)
    if ANNUAL in models and ADAPTIVE in models:
        result[ANNUAL],result[ADAPTIVE]=_annual_pair(train,dates)
    for model in models:
        if model!=ENSEMBLE and model not in result:result[model]=_predict(train,dates,model)
    if ENSEMBLE in models:
        if ANNUAL not in result:result[ANNUAL]=_predict(train,dates,ANNUAL)
        # Fixed before selection; no fitted weights or additional model fit.
        result[ENSEMBLE]=(result[ANNUAL]+result[AUTOREGRESSIVE])/2
    return {model:result[model] for model in models}


def _predict(train,dates,model):
    if model==ENSEMBLE:return _predictions(train,dates,(ENSEMBLE,))[ENSEMBLE]
    if model==AUTOREGRESSIVE:return _ridge_path(train,dates)[0]
    if model==ADAPTIVE:return _annual_pair(train,dates)[1]
    if model==ANNUAL:
        if not (_annual_ready(train) or _annual_ready(train,historical=True)):
            return np.full(len(dates),np.nan)
        # Reuse the production seasonal regression with calendar and annual
        # harmonics. No new estimator or provider call.
        from .forecast import _baseline
        return _baseline(train,dates,True,ANNUAL)
    if model==BASELINE:
        return seasonal_reference(train,dates,True,allow_older=False)
    values=[]
    for d in dates:
        same=train.loc[(train.index.dayofweek==d.dayofweek)].tail(4)
        observed=same.dropna()
        values.append(float(observed.median()) if len(observed)>=2 else np.nan)
    return np.asarray(values,dtype=float)


def _paths(series,models=None):
    """Same calendar, all seven outcomes present; no compressed-time lag."""
    models=models or _models(series)
    result=[]
    # At most two years of origins, each with a strictly earlier training
    # prefix. The annual candidate still needs a complete seasonal cycle
    # at each historical origin; no in-sample fitted residuals.
    replay_days=ANNUAL_BACKTEST_DAYS if ANNUAL in models else 365
    for i in range(max(MIN_TRAIN,len(series)-replay_days),len(series)-HORIZON+1):
        train=series.iloc[:i]
        actual=series.iloc[i:i+HORIZON]
        if train.notna().sum()<MIN_TRAIN or not actual.notna().all():continue
        predictions=_predictions(train,actual.index,models)
        if not all(np.isfinite(p).all() for p in predictions.values()):continue
        result.append((actual.index[0],actual.to_numpy(),predictions))
    return result


def _score(rows,model):
    if not rows:return None
    # Compare one-step errors at identical dates; every origin also has
    # a fully observed seven-day target path.
    actual=np.array([r[1][0] for r in rows])
    pred=np.array([r[2][model][0] for r in rows])
    error=pred-actual
    path_errors=np.array([r[2][model]-r[1] for r in rows])
    return {"n":len(rows),"mae":float(np.abs(error).mean()),"rmse":float(np.sqrt(np.mean(error**2))),
            "bias":float(error.mean()),"wape":float(100*np.abs(error).sum()/actual.sum()) if actual.sum()>0 else None,
            "mae_h7":float(np.abs(path_errors[:,-1]).mean()),
            "mae_path":float(np.abs(path_errors).mean()),
            "mae_total_gwh":float(np.abs(path_errors.sum(axis=1)).mean()),
            "bias_total_gwh":float(path_errors.sum(axis=1).mean()),
            "rmse_path":float(np.sqrt(np.mean(path_errors**2)))}


def _annual_split(paths,last):
    """Calendar-only split, reserving recent origins for risk when possible.

    Choose the cut without inspecting actual values, prediction errors or
    winning models. With shorter histories, report partial seasonal coverage
    rather than consuming the entire calibration archive.
    """
    if not paths:
        return last+timedelta(days=1),0
    span=(paths[-1][0]-paths[0][0]).days+1
    days=min(ANNUAL_SELECTION_DAYS,max(MIN_ANNUAL_SELECTION_DAYS,
                                      span-RESERVED_CALIBRATION_DAYS))
    return paths[0][0]+timedelta(days=days),days


def _selection_seasons(rows,models):
    groups={"winter":[],"spring":[],"summer":[],"autumn":[]}
    season_by_month=("winter","winter","spring","spring","spring","summer",
                     "summer","summer","autumn","autumn","autumn","winter")
    for row in rows:
        midpoint=row[0]+timedelta(days=HORIZON//2)
        groups[season_by_month[midpoint.month-1]].append(row)
    return {name:{"paths":len(group),"nonoverlapping_paths":_nonoverlap(group),
                  "scores":{m:_score(group,m) for m in models}}
            for name,group in groups.items()}


def _select_model(selection,scores,candidates,models):
    """Keep the original promotion thresholds and expose every rejection.

    Rank eligible candidates by full-path MAE on the same purged selection
    sample. Keep the established model order for exact ties. Never select
    using the separate calibration sample.
    """
    base=scores.get(BASELINE)
    selected=BASELINE
    decisions={}
    for model in models[1:]:
        score=scores.get(model)
        checks={"enough_paths":len(selection)>=MIN_SELECTION,
                "positive_baseline_mae":bool(base and base["mae"]>0),
                "finite_final_path":bool(np.isfinite(candidates[model]).all())}
        for key,metric,factor in (("mae_gain_5pct","mae",.95),("rmse_no_worse","rmse",1.),
                                  ("mae_path_no_worse","mae_path",1.),("rmse_path_no_worse","rmse_path",1.)):
            checks[key]=bool(base and score and score[metric]<=factor*base[metric])
        eligible=all(checks.values())
        decisions[model]={"eligible":eligible,"checks":checks,
                          "failed_checks":[k for k,v in checks.items() if not v]}
    eligible=[m for m in models[1:] if decisions[m]["eligible"]]
    if eligible:selected=min(eligible,key=lambda m:(scores[m]["mae_path"],scores[m]["mae"]))
    return selected,{"policy":"lowest_eligible_selection_path_mae_v1",
                     "selected":selected,"candidates":decisions,
                     "ensemble_weights":{ANNUAL:.5,AUTOREGRESSIVE:.5} if ENSEMBLE in models else None,
                     "recent_level_days":LEVEL_DAYS if ADAPTIVE in models else None,
                     "recent_level_weight":LEVEL_WEIGHT if ADAPTIVE in models else None}


def _nonoverlap(rows):
    """Count disjoint seven-day target windows, not independent samples."""
    starts=[]
    for start,_,_ in sorted(rows,key=lambda row:row[0]):
        if not starts or start>=starts[-1]+timedelta(days=HORIZON):starts.append(start)
    return len(starts)


def _season_distance(a,b):
    # Fixed leap-year calendar: dates around New Year remain adjacent and
    # February 29 has an explicit, deterministic position.
    x=date(2000,a.month,a.day)
    y=date(2000,b.month,b.day)
    gap=abs((x-y).days)
    return min(gap,366-gap)


def _calibration_pool(rows,dates):
    """Condition complete residual vectors on the calendar of their midpoint.

    No calibration observation may be drawn from the model-selection block.
    If too few nearby paths survive, use the whole existing calibration
    block and explicitly mark it as pooled, not seasonally calibrated.
    """
    midpoint=dates[HORIZON//2]
    nearby=[r for r in rows if _season_distance(r[0]+timedelta(days=HORIZON//2),midpoint)<=SEASON_RADIUS_DAYS]
    nearby_disjoint=_nonoverlap(nearby)
    seasonal=len(nearby)>=MIN_PATHS and nearby_disjoint>=MIN_SEASON_NONOVERLAP
    used=nearby if seasonal else rows
    return used,{"method":"seasonal_calendar" if seasonal else "pooled_fallback",
                 "radius_days":SEASON_RADIUS_DAYS,"target_midpoint":midpoint.date().isoformat(),
                 "available_paths":len(rows),"seasonal_paths":len(nearby),
                 "seasonal_nonoverlapping_paths":nearby_disjoint,
                 "minimum_paths":MIN_PATHS,"minimum_nonoverlapping_paths":MIN_SEASON_NONOVERLAP,
                 "used_paths":len(used),"used_nonoverlapping_paths":_nonoverlap(used),
                 "used_midpoint_years":sorted({(r[0]+timedelta(days=HORIZON//2)).year for r in used}),
                 "first_path":used[0][0].date().isoformat() if used else None,
                 "last_path":used[-1][0].date().isoformat() if used else None,
                 "seasonal_skill_verified":False}


TAIL_LEVELS=(90,95,99)
MIN_TAIL_MASS=5
MIN_EVALUATION_WINDOWS=20


def _support(rows,model,estimates):
    errors=np.asarray([a-p[model] for _,a,p in rows],dtype=float)
    return np.maximum(0,estimates+errors)


def _required_tail_windows(level):
    return (100*MIN_TAIL_MASS+100-level-1)//(100-level)


def _tail_summary(losses,nonoverlap,*,starts=None):
    """Exact finite-support tails, with separate disjoint evidence.

    Calendar phases are fixed before inspecting losses. Each phase has
    disjoint seven-day target windows, not necessarily independent data.
    Their ranges measure sensitivity, never confidence intervals.
    """
    tails={}
    phases=None
    if starts is not None:
        starts=tuple(starts)
        if len(starts)!=len(losses) or len(set(starts))!=len(starts):
            raise ValueError("Origini della calibrazione non valide.")
        phase_ids=np.asarray([d.toordinal()%HORIZON for d in starts])
        phases=[np.asarray(losses)[phase_ids==i] for i in range(HORIZON)]
    for level in TAIL_LEVELS:
        required=_required_tail_windows(level)
        mass=len(losses)*(100-level)/100
        available=len(losses)>=required
        sufficient=nonoverlap>=required
        row={"historical_tail_mass":mass,
            "available":available,"nonoverlapping_tail_mass":nonoverlap*(100-level)/100,
            "required_nonoverlapping_paths":required,
            "additional_nonoverlapping_paths":max(0,required-nonoverlap),
            "support_status":"insufficient_nominal_support" if not available else
                "insufficient_disjoint_support" if not sufficient else "descriptive_disjoint_support",
            "independence_verified":False,"validated":False,
            **(tail_metrics(losses,level/100) if available else {"var":None,"cvar":None})}
        if phases is not None:
            valid=[tail_metrics(p,level/100) for p in phases if len(p)>=required]
            row["phase_sensitivity"]={"method":"fixed_calendar_week_phases",
                "phase_counts":[len(p) for p in phases],
                "eligible_phases":len(valid),
                "var_range_gwh":[min(t["var"] for t in valid),max(t["var"] for t in valid)] if len(valid)>=2 else None,
                "cvar_range_gwh":[min(t["cvar"] for t in valid),max(t["cvar"] for t in valid)] if len(valid)>=2 else None,
                "confidence_interval":False}
        tails[str(level)]=row
    return tails


def _interval_diagnostics(rows):
    """Central 80% interval score: width plus ten times each missed GWh."""
    keys=("coverage","mae","rmse","bias","mean_width","mean_interval_score","coverage_gap_pp")
    if not rows:return {"n":0,**dict.fromkeys(keys)}
    actual,predicted,low,high=np.asarray(rows,dtype=float).T
    error=predicted-actual
    coverage=float(np.mean((low<=actual)&(actual<=high)))
    width=high-low
    score=width+10*(np.maximum(low-actual,0)+np.maximum(actual-high,0))
    return {"n":len(rows),"coverage":coverage,"mae":float(np.abs(error).mean()),
            "rmse":float(np.sqrt(np.mean(error**2))),"bias":float(error.mean()),
            "mean_width":float(width.mean()),"mean_interval_score":float(score.mean()),
            "coverage_gap_pp":100*(coverage-.8)}


def _replay_tail_scores(tails):
    summary={}
    for level,entries in tails.items():
        n=len(entries)
        expected=n*(100-level)/100
        required=max(MIN_EVALUATION_WINDOWS,_required_tail_windows(level))
        row={"windows":n,"expected_strict_exceedances_reference":expected,
             "required_evaluation_windows":required,
             "additional_evaluation_windows":max(0,required-n),
             "strict_exceedances":None,"ties_at_var":None,
             "strict_exceedance_rate":None,"at_or_above_var_rate":None,
             "mean_quantile_loss_gwh":None,"mean_es_identification_residual_gwh":None,
             "status":"insufficient_evaluation_support" if n<required
                      else "descriptive_only"}
        if n:
            loss,var,es=np.asarray(entries,dtype=float).T
            alpha=level/100
            # Atoms at VaR matter (especially zero-loss weeks). Report both
            # strict and inclusive frequencies, not a naive Bernoulli test.
            strict=int(np.count_nonzero(loss>var))
            ties=int(np.count_nonzero(loss==var))
            row.update(strict_exceedances=strict,ties_at_var=ties,
                strict_exceedance_rate=strict/n,at_or_above_var_rate=(strict+ties)/n,
                mean_quantile_loss_gwh=float(np.mean(np.maximum(alpha*(loss-var),(alpha-1)*(loss-var)))),
                # ES = VaR + E[(L-VaR)+]/(1-alpha), valid also at atoms.
                mean_es_identification_residual_gwh=float(np.mean(es-var-np.maximum(loss-var,0)/(1-alpha))))
        summary[str(level)]=row
    return summary


def _risk_replay(calibration,model):
    """Replay disjoint target weeks using only fully matured prior paths.

    The frozen point model is never selected on this block. Daily and total
    intervals share the same joint empirical support; no coverage tuning.
    """
    rows=sorted(calibration,key=lambda r:r[0])
    intervals=[]
    daily=[]
    tails={level:[] for level in TAIL_LEVELS}
    downside={level:[] for level in TAIL_LEVELS}
    last_eval=None
    for start,actual,predictions in rows:
        if last_eval is not None and start<last_eval+timedelta(days=HORIZON):continue
        prior=[r for r in rows if r[0]+timedelta(days=HORIZON)<=start]
        dates=pd.date_range(start,periods=HORIZON)
        pool,info=_calibration_pool(prior,dates)
        if len(pool)<MIN_PATHS:continue
        estimates=predictions[model]
        support=_support(pool,model,estimates)
        totals=support.sum(axis=1)
        low,high=np.quantile(totals,[.1,.9])
        day_low,day_high=np.quantile(support,[.1,.9],axis=0)
        daily.append(np.asarray((actual,estimates,day_low,day_high)))
        observed=float(actual.sum())
        point=float(estimates.sum())
        intervals.append({"start":start.date().isoformat(),
            "calibration_last_end":(pool[-1][0]+timedelta(days=HORIZON-1)).date().isoformat(),
            "paths":len(pool),"method":info["method"],"actual_total_gwh":observed,
            "point_total_gwh":point,"lower80_total_gwh":float(low),"upper80_total_gwh":float(high),
            "covered":bool(low<=observed<=high)})
        last_eval=start
        for direction,entries in ((1,tails),(-1,downside)):
            loss=max(0.,direction*(observed-point))
            empirical=np.maximum(0,direction*(totals-point))
            for level,tail in _tail_summary(empirical,info["used_nonoverlapping_paths"]).items():
                if tail["available"]:entries[int(level)].append((loss,tail["var"],tail["cvar"]))
    n=len(intervals)
    totals=[tuple(row[k] for k in ("actual_total_gwh","point_total_gwh","lower80_total_gwh","upper80_total_gwh")) for row in intervals]
    horizons=[{"horizon":i+1,**_interval_diagnostics([tuple(row[:,i]) for row in daily])} for i in range(HORIZON)]
    return {"method":"chronological_disjoint_target_replay_v1","windows":n,
            "interval80_covered":sum(r["covered"] for r in intervals),
            "interval80_coverage":sum(r["covered"] for r in intervals)/n if n else None,
            "interval_status":"descriptive_only" if n>=MIN_EVALUATION_WINDOWS else "insufficient_evaluation_support",
            "tails":_replay_tail_scores(tails),"downside_tails":_replay_tail_scores(downside),
            "total_diagnostics":_interval_diagnostics(totals),"horizon_diagnostics":horizons,
            "evaluations":intervals,
            "historical_vintages_verified":False,"validated":False,
            "limitation":"Retrospective replay on revised labels. Disjoint targets are not necessarily independent. No formal coverage or ES acceptance test."}


def _forecast_points(dates,estimates,closed):
    return [{"day":d.date().isoformat(),"estimate":float(v),"lower_80":None,"upper_80":None,
             "period_state":"closed_unobserved" if d.date()<=closed else "forecast"}
            for d,v in zip(dates,estimates,strict=True)]


def _history_rows(series,flags):
    return [{"day":d.date().isoformat(),"value":float(v) if np.isfinite(v) else None,
             "publication":"confirmed" if "publication_confirmed" in flags.get(d.date().isoformat(),[]) else "review"}
            for d,v in series.tail(28).items()]


def _reference(series,flags,last,closed):
    """A seven-day reference from validated observations while evaluation is pending."""
    if last is None or series.count()<MIN_TRAIN or (closed-last.date()).days>2:
        return None
    available=series.loc[series.first_valid_index():last].tail(28)
    dates=pd.date_range(last+timedelta(days=1),periods=HORIZON)
    estimates=seasonal_reference(available,dates,True,allow_older=False)
    if not np.isfinite(estimates).all():return None
    return {"model":BASELINE,"last_observed":last.date().isoformat(),
            "training_first":(last-timedelta(days=HORIZON-1)).date().isoformat(),
            "points":_forecast_points(dates,estimates,closed),"history":_history_rows(available,flags)}


def build(bundle,now,*,require_annual=False,history_in_progress=False):
    data=history(bundle,now)
    if data is None:return {"available":False,"reason":"Fonte SRG giornaliera non disponibile."}
    series,flags=data
    last=series.last_valid_index()
    closed=closed_gas_day(now)
    observed=series.dropna()
    report={"available":False,"expected_days":WINDOW,"observed_days":len(observed),
            "history_first":observed.index[0].date().isoformat() if len(observed) else None,
            "history_last":observed.index[-1].date().isoformat() if len(observed) else None,
            "observed_days_last_730":int(series.iloc[-730:].notna().sum()),
            "history_months":[{"month":str(month),"valid_days":int(group.notna().sum()),"expected_days":len(group)}
                for month,group in series.groupby(series.index.to_period("M"))],
            "source":"ENTSOG · prelievi SRG","source_fingerprint":bundle.fingerprint,
            "source_acquired":bundle.origin.retrieved_at.isoformat(),
            "refresh_failed":bundle.origin.refresh_failed,"historical_vintages_verified":False}
    evidence=_annual_evidence(series.loc[series.first_valid_index():last] if last is not None else series.iloc[:0])
    ready=evidence["ready"]
    # Missing observations in the older year can block annual/risk readiness
    # despite a well-covered recent seasonal cycle. A short autoregressive
    # path is a separate candidate, never an exemption for the annual model.
    short_term=bool(require_annual and not ready and not history_in_progress and last is not None
        and evidence['calendar_days']>=ANNUAL_MIN_DAYS
        and _annual_ready(series.loc[series.first_valid_index():last],historical=True))
    report.update(annual_readiness=evidence,annual_candidate_ready=ready,annual_candidate_min_observations=ANNUAL_MIN_OBS,
        annual_candidate_min_calendar_days=ANNUAL_MIN_DAYS,
        publication_policy="biennial_or_verified_short_term_v2" if require_annual else "exploratory",
        history_in_progress=history_in_progress)
    if require_annual and (history_in_progress or not ready and not short_term):
        return {**report,"publication_state":"acquiring" if history_in_progress else "insufficient_history",
                "reference":_reference(series,flags,last,closed),
                "reason":("Lotto storico SRG in corso. Modello stagionale e rischio in attesa."
                    if history_in_progress else "Servono più dati storici per il modello stagionale e il rischio."),
                "risk":{"available":False,"reason":"Pubblicazione sospesa; nessuna simulazione eseguita."}}
    if last is None or len(observed)<MIN_TRAIN:
        return {**report,"reason":"Servono almeno 14 giornate complete con tutti e tre i settori SRG."}
    if (closed-last.date()).days>2:
        return {**report,"reason":"Ultima osservazione SRG troppo distante dal giorno gas chiuso."}
    series=series.loc[series.first_valid_index():last]
    dates=pd.date_range(last+timedelta(days=1),periods=HORIZON)
    models=(BASELINE,CHALLENGER,AUTOREGRESSIVE) if short_term else _models(series)
    ridge_evidence={}
    candidates=_predictions(series,dates,models,evidence=ridge_evidence)
    if not np.isfinite(candidates[BASELINE]).all():
        return {**report,"reason":"Settimana di riferimento incompleta; nessuna imputazione."}
    # Broaden the initial selection toward a full calendar year while
    # reserving subsequent origins for risk. Never choose the cut based
    # on model scores. Short exploratory histories retain their split.
    paths=_paths(series,models)
    # Do not let an optional challenger with unavailable paths suppress an
    # otherwise publishable comparison of the established annual models.
    # Fall back only on insufficient common support, never on its scores.
    ridge_exclusion=None
    if AUTOREGRESSIVE in models and (not np.isfinite(candidates[AUTOREGRESSIVE]).all()
                                      or len(paths)<MIN_SELECTION):
        ridge_exclusion="insufficient_common_paths_or_final_fit"
        models=tuple(m for m in models if m not in (AUTOREGRESSIVE,ENSEMBLE))
        candidates.pop(AUTOREGRESSIVE)
        candidates.pop(ENSEMBLE,None)
        paths=_paths(series,models)
    selection_days=None
    if ANNUAL in models:
        split,selection_days=_annual_split(paths,last)
    else:
        split=last-timedelta(days=max(27,int(min(len(series),365)*.60)-1))
    selection=[r for r in paths if r[0]+timedelta(days=HORIZON-1)<split]
    calibration=[r for r in paths if r[0]>=split]
    scores={m:_score(selection,m) for m in candidates}
    selected,decision=_select_model(selection,scores,candidates,models)
    if ANNUAL in models:
        seasons=_selection_seasons(selection,models)
        decision.update(selection_calendar_days=selection_days,
                        reserved_calibration_origin_days=RESERVED_CALIBRATION_DAYS,
                        selection_seasons=seasons,
                        seasons_represented=sum(v["paths"]>0 for v in seasons.values()),
                        full_year_selection=selection_days==ANNUAL_SELECTION_DAYS,
                        policy_evaluated_on_original_vintages=False)
    if ridge_evidence:
        decision["autoregressive_training"]=ridge_evidence
        decision["autoregressive_exclusion"]=ridge_exclusion
    estimates=candidates[selected]
    verification=None
    if short_term:
        # Freeze the candidate on the earlier purged selection sample. A
        # failed held-out check withholds publication; never reselect on it.
        scores_later={m:_score(calibration,m) for m in (BASELINE,selected)}
        verified,verification=_select_model(calibration,scores_later,candidates,(BASELINE,selected))
        verification.update(candidate=selected,scores=scores_later,paths=len(calibration),
            selection_last_target=(selection[-1][0]+timedelta(days=HORIZON-1)).date().isoformat() if selection else None,
            verification_first_origin=calibration[0][0].date().isoformat() if calibration else None,
            selection_nonoverlapping_paths=_nonoverlap(selection),nonoverlapping_paths=_nonoverlap(calibration),
            prospective_verified=False,annual_coverage_verified=False)
        if (selected==BASELINE or verified!=selected or len(calibration)<MIN_PATHS
                or min(_nonoverlap(selection),_nonoverlap(calibration))<MIN_SEASON_NONOVERLAP):
            return {**report,'publication_state':'insufficient_short_term_skill',
                'selection_scores':scores,'selection_n':len(selection),'selection_decision':decision,
                'short_term_validation':verification,'reference':_reference(series,flags,last,closed),
                'reason':'Le verifiche del modello breve non superano il riferimento settimanale; nessuna previsione promossa.',
                'risk':{'available':False,'reason':'Copertura annuale insufficiente.'}}
    if require_annual and len(selection)<MIN_SELECTION:
        return {**report,"selection_decision":decision,"selection_scores":scores,"selection_n":len(selection),
                "publication_state":"insufficient_selection","reference":_reference(series,flags,last,closed),
                "reason":"Servono più confronti cronologici per il modello stagionale e il rischio.",
                "risk":{"available":False,"reason":"Selezione insufficiente."}}
    train=series if selected in (ANNUAL,ADAPTIVE,AUTOREGRESSIVE,ENSEMBLE) else series.iloc[-7 if selected==BASELINE else -28:]
    used=train.dropna()
    # Actual input span of the published point model, separate from the
    # broader data available for retrospective comparison and risk.
    report.update(annual_candidate_ready=ANNUAL in models,
        reference_only=selected==BASELINE and len(selection)<MIN_SELECTION,
        model_training_first=used.index[0].date().isoformat(),
        model_training_last=used.index[-1].date().isoformat(),
        model_training_days=len(used),
        annual_candidate_training_days=len(observed) if ANNUAL in models else 0,
        annual_candidate_min_observations=ANNUAL_MIN_OBS,
        annual_candidate_min_calendar_days=ANNUAL_MIN_DAYS)
    if selected==AUTOREGRESSIVE:
        report.update(model_training_first=ridge_evidence["training_first"],
                      model_training_last=ridge_evidence["training_last"],
                      model_training_days=ridge_evidence["training_days"])
    pool,conditioning=_calibration_pool(calibration,dates)
    points=_forecast_points(dates,estimates,closed)
    risk={"available":False,"calibration_paths":len(pool),"conditioning":conditioning,"reason":
          "Copertura annuale insufficiente: rischio non pubblicato." if short_term else "Campione insufficiente per simulare percorsi.",
          "loss_definition":"max(sum(SRG simulated)-sum(SRG point forecast),0) GWh over 7 gas days"}
    if len(pool)>=MIN_PATHS:
        # Draw complete error vectors, retaining cross-horizon dependence.
        # Overlapping historical paths are not independent tail observations.
        # The finite empirical distribution is already known exactly.
        # Monte Carlo scenarios remain reproducible, but display bands and
        # tail statistics do not depend on sampling noise or seed.
        support=_support(pool,selected,estimates)
        low,median,high=np.quantile(support,[.1,.5,.9],axis=0)
        for i,p in enumerate(points):
            p.update(lower_80=float(low[i]),upper_80=float(high[i]),empirical_median=float(median[i]))
        if not short_term:
            rng=np.random.default_rng(SEED)
            indices=rng.integers(len(support),size=SIMULATIONS)
            sampled_totals=support[indices].sum(axis=1)
            totals=support.sum(axis=1)
            point=float(estimates.sum())
            losses=np.maximum(0,sampled_totals-point)
            empirical=np.maximum(0,totals-point)
            below=np.maximum(0,point-totals)
            # Discrete empirical support, not number of Monte Carlo draws.
            nonoverlap=conditioning["used_nonoverlapping_paths"]
            tails=_tail_summary(empirical,nonoverlap,starts=[r[0] for r in pool])
            risk={"available":True,"calibration_paths":len(pool),"conditioning":conditioning,"simulations":SIMULATIONS,"seed":SEED,
                  "loss_definition":risk["loss_definition"],"tails":tails,
                  "downside_loss_definition":"max(sum(SRG point forecast)-sum(SRG simulated),0) GWh over 7 gas days",
                  "downside_tails":_tail_summary(below,nonoverlap,starts=[r[0] for r in pool]),
                  "p80_total_gwh":[float(x) for x in np.quantile(totals,[.1,.9])],
                  "empirical_median_total_gwh":float(np.median(totals)),
                  "interval_method":"exact_empirical_support",
                  "empirical_frequency_above_point":float(np.mean(empirical>0)),
                  "empirical_frequency_below_point":float(np.mean(below>0)),
                  "scenario_frequency_above_point":float(np.mean(losses>0)),
                  "monte_carlo_diagnostics":{
                      "method":"iid_complete_residual_paths","distinct_paths_drawn":int(len(np.unique(indices))),
                      "mean_total_error_gwh":float(sampled_totals.mean()-totals.mean()),
                      "mean_total_mc_se_gwh":float(totals.std()/np.sqrt(SIMULATIONS)),
                      "max_p80_endpoint_error_gwh":float(np.max(np.abs(np.quantile(sampled_totals,[.1,.9])-np.quantile(totals,[.1,.9])))),
                      "frequency_above_point_abs_error":abs(float(np.mean(losses>0))-float(np.mean(empirical>0))),
                      "historical_evidence_increased":False,"forecast_uncertainty":False},
                  "overlapping_paths":True,"nonoverlapping_paths":nonoverlap,"calibrated_probability":False,
                  "limitation":"Retrospective empirical scenario frequencies; calendar conditioning is not validated weather conditioning; revised labels and overlapping paths; not market shortfall or monetary VaR."}
    risk["backtest"]={} if short_term else _risk_replay(calibration,selected)
    return {**report,"available":True,'short_term_only':short_term,'short_term_validation':verification,
            "publication_state":"evaluated_short_term" if short_term else "evaluated_reference" if selected==BASELINE else "evaluated_challenger","model":selected,"last_observed":last.date().isoformat(),
            "selection_scores":scores,"selection_n":len(selection),"selection_decision":decision,
            "calibration_scores":{m:_score(calibration,m) for m in models},
            "calibration_start":split.date().isoformat(),
            "calibration_paths":len(calibration),
            "replay_history":{"maximum_calendar_days":ANNUAL_BACKTEST_DAYS if ANNUAL in models else 365,
                "selection_first":selection[0][0].date().isoformat() if selection else None,
                "selection_last_target":(selection[-1][0]+timedelta(days=HORIZON-1)).date().isoformat() if selection else None,
                "calibration_first":calibration[0][0].date().isoformat() if calibration else None,
                "calibration_last_target":(calibration[-1][0]+timedelta(days=HORIZON-1)).date().isoformat() if calibration else None,
                "calibration_nonoverlapping_paths":_nonoverlap(calibration),
                "calibration_years":sorted({r[0].year for r in calibration}),
                "selection_policy":"calendar_year_with_reserved_calibration_purged_v2" if ANNUAL in models else "existing_recent_split"},
            "points":points,"history":_history_rows(series,flags),"risk":risk,
            "provisional_inputs":sum("publication_confirmed" not in flags.get(d.date().isoformat(),[]) for d in observed.index),
            "limitation":"Retrospective latest observed SRG series, not verified historical vintages or national demand."}
