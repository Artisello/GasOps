from datetime import date,datetime,timedelta,timezone
from dataclasses import replace
import json
import numpy as np
import pandas as pd
import pytest
from gasops_app import operational_demand_forecast as f
from gasops_app.data import frame_bundle,utc_starts
from gasops_app.models import Origin,Kind
from gasops_app.gas_calendar import closed_gas_day

NOW=datetime(2026,12,1,18,tzinfo=timezone.utc)
LAST=closed_gas_day(NOW)

def fixture(n=365,*,gap=(),last=LAST):
    days=pd.date_range(last-timedelta(days=n-1),last)
    rows=[]
    for i,(day,utc) in enumerate(zip(days,utc_starts(days,"daily"),strict=True)):
        if day.date() in gap:continue
        value=1800+100*day.dayofweek+float(80*np.sin(i*1.13))+i*.4
        rows.append({"period":day.date().isoformat(),"timestamp_utc":utc.isoformat(),
            "energy_unit":"GWh","demand_gwh":value,"distribution_gwh":value-500,
            "industry_gwh":300,"power_gwh":200,
            "source_flag":"publication_provisional acquisition_oldest="+NOW.isoformat()})
    return frame_bundle(pd.DataFrame(rows),Origin(name="ENTSOG · aggregati di prelievo SRG",
        kind=Kind.HISTORICAL,grain="daily",fields=("demand_gwh","distribution_gwh","industry_gwh","power_gwh"),
        description="Synthetic regression fixture only",retrieved_at=NOW,latest_period=str(last)))

def test_bounded_forecast_reproducible_and_real_calendar():
    bundle=fixture()
    report=f.build(bundle,NOW)
    assert report["available"] and report["observed_days"]==365
    assert report["last_observed"]==str(LAST)
    assert report["points"][0]["day"]==str(LAST+timedelta(days=1))
    assert len(report["history"])==28 and len(report["points"])==7
    assert report["provisional_inputs"]==365 and not report["historical_vintages_verified"]
    assert report==f.build(bundle,NOW)
    assert report["risk"]["simulations"]==10000
    assert report["calibration_paths"]>=100
    risk=report["risk"]
    assert risk["conditioning"]["method"]=="seasonal_calendar"
    assert 20<=risk["calibration_paths"]<report["calibration_paths"]
    for level in (90,95,99):
        tail=risk["tails"][str(level)]
        assert tail["historical_tail_mass"]==pytest.approx(risk["calibration_paths"]*(100-level)/100)
        assert tail["available"]==(tail["historical_tail_mass"]>=5)
        if tail["available"]:assert tail["cvar"]>=tail["var"]>=0
        else:assert tail["var"] is None and tail["cvar"] is None
    assert not risk["tails"]["99"]["available"]
    assert report["risk"]["nonoverlapping_paths"]<report["risk"]["calibration_paths"]
    assert not report["risk"]["calibrated_probability"]
    total=sum(point["estimate"] for point in report["points"])
    assert risk["empirical_frequency_below_point"]+risk["empirical_frequency_above_point"]<=1
    assert risk["monte_carlo_diagnostics"]["distinct_paths_drawn"]<=risk["calibration_paths"]
    for level,tail in risk["downside_tails"].items():
        assert tail["available"]==risk["tails"][level]["available"]
        if tail["available"]:assert 0<=tail["var"]<=tail["cvar"]<=total
    assert all(point["lower_80"]<=point["empirical_median"]<=point["upper_80"] for point in report["points"])
    json.dumps(report,allow_nan=False)

def test_short_history_point_only_without_invented_uncertainty():
    report=f.build(fixture(14),NOW)
    assert report["available"] and report["model"]==f.BASELINE
    assert not report["risk"]["available"]
    assert all(p["lower_80"] is None for p in report["points"])
    assert not f.build(fixture(13),NOW)["available"]

def test_no_gap_imputation_and_explicit_closed_unobserved():
    r=f.build(fixture(35,last=LAST-timedelta(days=1)),NOW)
    assert r["available"] and r["points"][0]["period_state"]=="closed_unobserved"
    assert not f.build(fixture(35,gap={LAST-timedelta(days=3)}),NOW)["available"]
    assert not f.build(fixture(35,last=LAST-timedelta(days=3)),NOW)["available"]

def test_sector_mismatch_and_acquisition_before_closed_excluded():
    b=fixture(15)
    rows=b.rows.copy()
    rows.loc[0,"demand_gwh"]=99999.0
    rows.loc[1,"source_flag"]="publication_provisional acquisition_oldest="+(NOW-timedelta(days=30)).isoformat()
    r=f.build(replace(b,rows=rows),NOW)
    assert not r["available"] and r["observed_days"]==13

def test_other_scope_archive_future_rejected():
    b=fixture(30)
    for changes in ({"archive":True},{"name":"Eurostat · Italia"},{"retrieved_at":NOW+timedelta(seconds=1)}):
        assert not f.build(replace(b,origin=b.origin.model_copy(update=changes)),NOW)["available"]

def test_selection_and_calibration_targets_do_not_overlap():
    b=fixture()
    series,_=f.history(b,NOW)
    paths=f._paths(series)
    r=f.build(b,NOW)
    cut=pd.Timestamp(r["calibration_start"])
    selection=[p for p in paths if p[0]+timedelta(days=6)<cut]
    calibration=[p for p in paths if p[0]>=cut]
    assert len(selection)==r["selection_n"]
    assert len(calibration)==r["calibration_paths"]
    assert selection[-1][0]+timedelta(days=6)<calibration[0][0]

def test_empty_cache_no_network(monkeypatch,tmp_path):
    from gasops_app.store import Store
    monkeypatch.setattr(f.entsog,"retrieve",lambda *a,**kw:pytest.fail("Unexpected network request"))
    assert f.cached_bundle(Store(tmp_path/"forecast.sqlite3"),NOW) is None


def seasonal_fixture(n=f.WINDOW):
    b=fixture(n)
    rows=b.rows.copy()
    dates=pd.DatetimeIndex(pd.to_datetime(rows["period"]))
    annual=700*np.cos(2*np.pi*(dates.dayofyear.to_numpy()-20)/365.2425)
    total=2000+annual+120*(dates.dayofweek.to_numpy()<5)
    rows["demand_gwh"]=total
    rows["distribution_gwh"]=total-500
    return frame_bundle(rows,b.origin)


def test_multiyear_model_uses_existing_regression_and_full_input_span():
    r=f.build(seasonal_fixture(),NOW)
    assert r["available"] and r["annual_candidate_ready"]
    assert r["observed_days"]==f.WINDOW and r["observed_days_last_730"]==730
    assert r["model"]==f.AUTOREGRESSIVE
    assert r["model_training_days"]==f.WINDOW
    assert r["model_training_first"]==str(LAST-timedelta(days=f.WINDOW-1))
    assert r["model_training_last"]==str(LAST)
    assert r["annual_candidate_training_days"]==f.WINDOW
    assert r["selection_n"]+r["calibration_paths"]<=f.ANNUAL_BACKTEST_DAYS
    assert r["calibration_paths"]>=f.RESERVED_CALIBRATION_DAYS
    assert r["selection_decision"]["selection_calendar_days"]==365
    assert r["selection_decision"]["seasons_represented"]==4
    assert r["selection_decision"]["full_year_selection"]
    replay=r["replay_history"]
    assert replay["selection_last_target"]<replay["calibration_first"]
    assert replay["calibration_last_target"]==str(LAST)
    assert replay["calibration_nonoverlapping_paths"]>=50
    assert r["risk"]["conditioning"]["used_midpoint_years"]==[2025,2026]
    assert r["risk"]["conditioning"]["method"]=="seasonal_calendar"
    assert r["risk"]["backtest"]["windows"]>=20
    assert not r["risk"]["backtest"]["validated"]
    assert r["selection_scores"][f.ANNUAL]["mae_path"]<r["selection_scores"][f.BASELINE]["mae_path"]
    assert set(r["selection_scores"])=={f.BASELINE,f.ANNUAL,f.ADAPTIVE,f.AUTOREGRESSIVE,f.ENSEMBLE}
    assert all(v["n"]==r["selection_n"] for v in r["selection_scores"].values())
    assert r["selection_decision"]["autoregressive_training"]["training_paths"]==f.WINDOW-13
    assert r["selection_decision"]["autoregressive_exclusion"] is None
    json.dumps(r,allow_nan=False)


def test_one_year_is_not_claimed_as_biennial_training():
    r=f.build(fixture(),NOW)
    assert not r["annual_candidate_ready"]
    assert r["model"] in (f.BASELINE,f.CHALLENGER)
    assert r["model_training_days"]<=28 and r["observed_days"]==365
    assert r["annual_candidate_training_days"]==0


def test_annual_readiness_requires_all_seasons_not_just_oldest_date():
    calendar=pd.date_range(LAST-timedelta(days=729),LAST)
    s=pd.Series(100.,index=calendar)
    assert f._annual_ready(s)
    s.loc[s.index.month==7]=np.nan
    assert s.notna().sum()>=f.ANNUAL_MIN_OBS
    assert not f._annual_ready(s)


def test_annual_replay_uses_only_training_prefix(monkeypatch):
    from gasops_app import forecast as module
    actual=module._baseline
    ends=[]
    def checked(train,dates,daily,model):
        assert train.index.max()<dates.min()
        ends.append((len(train),model))
        return actual(train,dates,daily,model)
    monkeypatch.setattr(module,"_baseline",checked)
    s,_=f.history(seasonal_fixture(),NOW)
    paths=f._paths(s)
    assert paths and len(paths)<=f.ANNUAL_BACKTEST_DAYS
    assert ends and all(n>=365 and model==f.ANNUAL for n,model in ends)


def test_calendar_distance_wrap_and_leap_day():
    assert f._season_distance(date(2024,12,31),date(2025,1,1))==1
    assert f._season_distance(date(2024,2,29),date(2025,3,1))==1
    assert f._season_distance(date(2026,1,1),date(2025,7,1))>f.SEASON_RADIUS_DAYS


def test_seasonal_pool_excludes_summer_and_preserves_whole_paths():
    dates=pd.date_range("2026-12-01",periods=7)
    def rows(start,n):
        return [(pd.Timestamp(start)+timedelta(days=i),np.full(7,100.),
                 {f.BASELINE:np.arange(7,dtype=float)+90}) for i in range(n)]
    winter=rows("2025-11-15",35)
    summer=rows("2026-07-01",35)
    pool,info=f._calibration_pool(winter+summer,dates)
    assert len(pool)==35 and all(a is b for a,b in zip(pool,winter,strict=True))
    assert info["method"]=="seasonal_calendar" and info["used_nonoverlapping_paths"]==5
    assert info["available_paths"]==70 and not info["seasonal_skill_verified"]


def test_too_few_disjoint_seasonal_paths_keep_explicit_pooled_fallback():
    dates=pd.date_range("2026-12-01",periods=7)
    # 20 consecutive starts give only three disjoint seven-day windows.
    starts=list(pd.date_range("2025-11-15",periods=20))+list(pd.date_range("2026-07-01",periods=25))
    rows=[(d,np.ones(7),{f.BASELINE:np.ones(7)}) for d in starts]
    pool,info=f._calibration_pool(rows,dates)
    assert pool is rows and info["method"]=="pooled_fallback"
    assert info["seasonal_paths"]==20 and info["seasonal_nonoverlapping_paths"]==3
    assert info["used_paths"]==45


def test_exact_empirical_bands_and_tails_do_not_depend_on_seed(monkeypatch):
    bundle=fixture(90)
    first=f.build(bundle,NOW)
    monkeypatch.setattr(f,"SEED",1234)
    monkeypatch.setattr(f,"SIMULATIONS",1000)
    second=f.build(bundle,NOW)
    assert first["risk"]["available"] and second["risk"]["available"]
    assert first["points"]==second["points"]
    assert first["risk"]["p80_total_gwh"]==second["risk"]["p80_total_gwh"]
    assert first["risk"]["tails"]==second["risk"]["tails"]
    assert first["risk"]["downside_tails"]==second["risk"]["downside_tails"]
    assert first["risk"]["empirical_median_total_gwh"]==second["risk"]["empirical_median_total_gwh"]
    a,b=first["risk"]["monte_carlo_diagnostics"],second["risk"]["monte_carlo_diagnostics"]
    assert b["mean_total_mc_se_gwh"]==pytest.approx(a["mean_total_mc_se_gwh"]*np.sqrt(10))
    assert not a["historical_evidence_increased"] and not a["forecast_uncertainty"]
    assert first["risk"]["empirical_frequency_above_point"]==second["risk"]["empirical_frequency_above_point"]
    assert first["risk"]["interval_method"]=="exact_empirical_support"
    assert first["risk"]["conditioning"]["used_paths"]<=first["calibration_paths"]


def test_risk_replay_uses_only_matured_targets_and_disjoint_evaluations():
    r=f.build(fixture(),NOW)
    back=r["risk"]["backtest"]
    assert back["windows"]>0
    assert back["windows"]==len(back["evaluations"])
    starts=[date.fromisoformat(x["start"]) for x in back["evaluations"]]
    assert all(b-a>=timedelta(days=7) for a,b in zip(starts,starts[1:]))
    assert all(x["calibration_last_end"]<x["start"] for x in back["evaluations"])
    assert all(x["paths"]>=f.MIN_PATHS for x in back["evaluations"])
    assert not back["validated"] and not back["historical_vintages_verified"]
    assert 0<=back["interval80_coverage"]<=1
    json.dumps(back,allow_nan=False)


def test_risk_replay_reports_insufficient_history_without_fake_zero_risk():
    r=f.build(fixture(14),NOW)
    back=r["risk"]["backtest"]
    assert back["windows"]==0 and back["interval80_coverage"] is None
    for t in back["tails"].values():
        assert t["windows"]==0
        assert t["strict_exceedances"] is None
        assert t["mean_es_identification_residual_gwh"] is None
        assert t["status"]=="insufficient_evaluation_support"


def test_replay_zero_loss_atoms_are_ties_not_var_breaches():
    starts=[d for year in (2024,2025,2026) for d in pd.date_range(f"{year}-11-01",periods=60)]
    rows=[(d,np.full(7,100.),{f.BASELINE:np.full(7,100.)}) for d in starts]
    back=f._risk_replay(rows,f.BASELINE)
    t=back["tails"]["95"]
    assert t["windows"]>0 and t["strict_exceedances"]==0
    assert t["ties_at_var"]==t["windows"]
    assert t["at_or_above_var_rate"]==1
    assert t["mean_quantile_loss_gwh"]==0
    assert t["mean_es_identification_residual_gwh"]==0
    assert back["interval80_coverage"]==1
    assert back["downside_tails"]["95"]["ties_at_var"]==back["downside_tails"]["95"]["windows"]
    assert not back["validated"]


def test_replay_future_shock_cannot_change_earlier_evaluations():
    starts=pd.date_range("2026-09-01",periods=80)
    rows=[(d,np.full(7,100.),{f.BASELINE:np.full(7,100.)}) for d in starts]
    before=f._risk_replay(rows,f.BASELINE)
    changed=[(d,a if i<60 else a+1000,p) for i,(d,a,p) in enumerate(rows)]
    after=f._risk_replay(changed,f.BASELINE)
    cut=starts[60].date().isoformat()
    earlier=lambda r:[x for x in r["evaluations"] if x["start"]<cut]
    assert earlier(before) and earlier(before)==earlier(after)


def test_tail_gate_uses_actual_support_not_simulation_count():
    losses=np.arange(48,dtype=float)
    t=f._tail_summary(losses,7)
    assert all(not x["available"] and x["var"] is None and x["cvar"] is None for x in t.values())
    assert t["90"]["historical_tail_mass"]==pytest.approx(4.8)
    assert t["95"]["nonoverlapping_tail_mass"]==pytest.approx(.35)
    t=f._tail_summary(np.arange(100,dtype=float),14)
    assert t["95"]["available"] and t["95"]["var"]==94 and t["95"]["cvar"]==97
    assert not t["99"]["available"]


def test_short_weekly_reference_is_explicit_and_monthly_coverage_is_exact():
    r=f.build(fixture(35),NOW)
    assert r["reference_only"] and not r["annual_candidate_ready"]
    assert r["model"]==f.BASELINE and r["selection_n"]==0
    assert sum(x["valid_days"] for x in r["history_months"])==35
    assert sum(x["expected_days"] for x in r["history_months"])==f.WINDOW
    assert r["model_training_days"]==7
    assert r["history_months"][-1]=={"month":"2026-11","valid_days":30,"expected_days":30}

@pytest.mark.parametrize("n",[35,214,365,649])
def test_publication_requires_biennial_history_before_fitting(n,monkeypatch):
    monkeypatch.setattr(f,"_predict",lambda *a,**kw:pytest.fail("Premature model fit"))
    r=f.build(fixture(n),NOW,require_annual=True)
    assert not r["available"] and not r["risk"]["available"]
    assert r["publication_state"]=="insufficient_history"
    assert r["observed_days"]==n and "points" not in r
    assert len(r["reference"]["points"])==7
    assert [p["estimate"] for p in r["reference"]["points"]]==[p["value"] for p in r["reference"]["history"][-7:]]
    assert all(p["lower_80"] is None and p["upper_80"] is None for p in r["reference"]["points"])


@pytest.mark.parametrize("n,gap,last",[(13,(),LAST),(30,(LAST-timedelta(days=2),),LAST),
                                      (30,(),LAST-timedelta(days=3))])
def test_preliminary_reference_requires_recent_complete_week(n,gap,last):
    assert f.build(fixture(n,gap=gap,last=last),NOW,require_annual=True)["reference"] is None


def test_preliminary_reference_marks_closed_unobserved_day():
    report=f.build(fixture(14,last=LAST-timedelta(days=1)),NOW,require_annual=True)
    points=report["reference"]["points"]
    assert points[0]["day"]==str(LAST) and points[0]["period_state"]=="closed_unobserved"
    assert all(p["period_state"]=="forecast" for p in points[1:])

def test_publication_waits_for_active_batch_even_with_history(monkeypatch):
    monkeypatch.setattr(f,"_predict",lambda *a,**kw:pytest.fail("Premature model fit"))
    r=f.build(fixture(730),NOW,require_annual=True,history_in_progress=True)
    assert r["annual_candidate_ready"] and not r["available"]
    assert r["publication_state"]=="acquiring" and "points" not in r
    assert len(r["reference"]["points"])==7

def test_publication_resumes_after_complete_batch():
    r=f.build(fixture(1096),NOW,require_annual=True)
    assert r["available"] and r["annual_candidate_ready"]
    assert r["publication_state"] in ("evaluated_reference","evaluated_challenger")
    assert len(r["points"])==7


def test_biennial_history_extends_calibration_without_using_selection_targets():
    r=f.build(seasonal_fixture(730),NOW,require_annual=True)
    assert r["available"] and r["annual_candidate_ready"]
    assert r["selection_n"]>=f.MIN_SELECTION
    assert r["calibration_paths"]==f.RESERVED_CALIBRATION_DAYS
    assert not r["selection_decision"]["full_year_selection"]
    assert 90<=r["selection_decision"]["selection_calendar_days"]<365
    replay=r["replay_history"]
    assert replay["selection_policy"]=="calendar_year_with_reserved_calibration_purged_v2"
    assert replay["selection_last_target"]<replay["calibration_first"]
    assert replay["calibration_nonoverlapping_paths"]>=20
    assert all(x["calibration_last_end"]<x["start"] for x in r["risk"]["backtest"]["evaluations"])
    assert not r["risk"]["calibrated_probability"]


def test_multiyear_seasonal_support_preserves_distinct_years():
    dates=pd.date_range("2026-12-01",periods=7)
    starts=[d for y in (2024,2025,2026) for d in pd.date_range(f"{y}-11-01",periods=30)]
    rows=[(d,np.full(7,100.),{f.BASELINE:np.full(7,90.)}) for d in starts]
    pool,info=f._calibration_pool(rows,dates)
    assert len(pool)==90
    assert info["used_midpoint_years"]==[2024,2025,2026]
    assert info["used_nonoverlapping_paths"]==15
    assert not f._tail_summary(np.full(len(pool),70.),15)["99"]["available"]


@pytest.mark.parametrize("level,required",[(90,50),(95,100),(99,500)])
def test_tail_support_distinguishes_numeric_and_disjoint_evidence(level,required):
    losses=np.arange(required,dtype=float)
    row=f._tail_summary(losses,required//7)[str(level)]
    assert row["available"] and row["support_status"]=="insufficient_disjoint_support"
    assert row["required_nonoverlapping_paths"]==required
    assert row["additional_nonoverlapping_paths"]==required-required//7
    assert not row["independence_verified"] and not row["validated"]
    full=f._tail_summary(losses,required)[str(level)]
    assert full["support_status"]=="descriptive_disjoint_support"
    assert full["additional_nonoverlapping_paths"]==0 and not full["validated"]
    insufficient=f._tail_summary(losses[:-1],0)[str(level)]
    assert not insufficient["available"] and insufficient["var"] is None
    assert insufficient["support_status"]=="insufficient_nominal_support"


def test_phase_sensitivity_uses_fixed_disjoint_calendar_subsets():
    starts=pd.date_range("2025-01-01",periods=350)
    losses=np.arange(len(starts),dtype=float)
    row=f._tail_summary(losses,50,starts=starts)["90"]
    phase=row["phase_sensitivity"]
    assert phase["phase_counts"]==[50]*7 and phase["eligible_phases"]==7
    expected=[f.tail_metrics(losses[[d.toordinal()%7==i for d in starts]],.9) for i in range(7)]
    assert phase["var_range_gwh"]==[min(t["var"] for t in expected),max(t["var"] for t in expected)]
    assert phase["cvar_range_gwh"]==[min(t["cvar"] for t in expected),max(t["cvar"] for t in expected)]
    assert not phase["confidence_interval"]
    assert f._tail_summary(losses,50,starts=starts)["95"]["phase_sensitivity"]["var_range_gwh"] is None
    with pytest.raises(ValueError,match="Origini"):
        f._tail_summary(losses,50,starts=[starts[0]]*350)


def test_backtest_reports_missing_weeks_for_every_confidence_level():
    back=f._risk_replay([],f.BASELINE)
    for level,required in ((90,50),(95,100),(99,500)):
        row=back["tails"][str(level)]
        assert row["required_evaluation_windows"]==required
        assert row["additional_evaluation_windows"]==required
        assert row["strict_exceedances"] is None
        assert row["status"]=="insufficient_evaluation_support"
    json.dumps(back,allow_nan=False)


def test_recent_level_correction_uses_matured_out_of_sample_week(monkeypatch):
    from gasops_app import forecast as module
    dates=pd.date_range("2024-01-01",periods=730)
    train=pd.Series(100.,index=dates)
    train.iloc[-7:]=140.
    future=pd.date_range(dates[-1]+timedelta(days=1),periods=7)
    calls=[]
    def baseline(history,target,daily,model):
        assert history.index[-1]<target[0]
        calls.append((history.index[-1],target[0],len(history)))
        return np.full(len(target),100.)
    monkeypatch.setattr(module,"_baseline",baseline)
    plain,adapted=f._annual_pair(train,future)
    assert np.all(plain==100.) and np.all(adapted==120.)
    assert calls==[(dates[-1],future[0],730),(dates[-8],dates[-7],723)]
    train.iloc[-1]=np.nan
    plain,adapted=f._annual_pair(train,future)
    assert np.all(plain==100.) and np.isnan(adapted).all()


def test_adapted_candidate_only_promoted_when_all_original_gates_pass():
    models=(f.BASELINE,f.ANNUAL,f.ADAPTIVE)
    base={"mae":100.,"rmse":130.,"mae_path":110.,"rmse_path":140.}
    scores={f.BASELINE:base,f.ANNUAL:{**base,"mae":98.},
            f.ADAPTIVE:{**base,"mae":90.,"mae_path":100.}}
    candidates={m:np.ones(7) for m in models}
    selection=[None]*f.MIN_SELECTION
    selected,decision=f._select_model(selection,scores,candidates,models)
    assert selected==f.ADAPTIVE
    assert decision["candidates"][f.ANNUAL]["failed_checks"]==["mae_gain_5pct"]
    assert decision["candidates"][f.ADAPTIVE]["eligible"]
    scores[f.ADAPTIVE]["rmse_path"]=141.
    selected,decision=f._select_model(selection,scores,candidates,models)
    assert selected==f.BASELINE
    assert decision["candidates"][f.ADAPTIVE]["failed_checks"]==["rmse_path_no_worse"]
    scores[f.ANNUAL]["mae"]=90.
    selected,_=f._select_model(selection,scores,candidates,models)
    assert selected==f.ANNUAL


def test_adapted_model_selection_has_no_access_to_calibration():
    # The same immutable score and promotion policy apply before calibration;
    # all evaluated challengers must have a finite final path.
    models=(f.BASELINE,f.ANNUAL,f.ADAPTIVE)
    base={"mae":100.,"rmse":100.,"mae_path":100.,"rmse_path":100.}
    scores={f.BASELINE:base,f.ANNUAL:{**base,"mae":110.},f.ADAPTIVE:{k:80. for k in base}}
    predictions={f.BASELINE:np.ones(7),f.ANNUAL:np.ones(7),f.ADAPTIVE:np.full(7,np.nan)}
    selected,decision=f._select_model([None]*f.MIN_SELECTION,scores,predictions,models)
    assert selected==f.BASELINE
    assert decision["candidates"][f.ADAPTIVE]["failed_checks"]==["finite_final_path"]
    selected,decision=f._select_model([None]*(f.MIN_SELECTION-1),scores,predictions,models)
    assert selected==f.BASELINE
    assert not any(d["eligible"] for d in decision["candidates"].values())


def test_annual_ready_selection_ranks_all_eligible_paths_not_first_candidate():
    # Rounded selection metrics from the supplied December 3 export. The
    # later calibration scores are deliberately not inputs to the selector.
    models=(f.BASELINE,f.ANNUAL,f.ADAPTIVE,f.AUTOREGRESSIVE)
    scores={m:dict(zip(("mae","rmse","mae_path","rmse_path"),values)) for m,values in zip(models,(
        (210.35,286.59,210.60,286.96),(199.59,255.60,205.55,263.85),
        (144.64,191.96,170.97,229.48),(99.44,133.32,154.41,204.57)))}
    predictions={m:np.ones(7) for m in models}
    selected,decision=f._select_model([None]*339,scores,predictions,models)
    assert all(c["eligible"] for c in decision["candidates"].values())
    assert selected==f.AUTOREGRESSIVE
    assert decision["selected"]==selected
    assert decision["policy"]=="lowest_eligible_selection_path_mae_v1"
    # A lower one-step MAE cannot outrank the better full seven-day path.
    scores[f.ADAPTIVE]["mae"]=50.
    assert f._select_model([None]*339,scores,predictions,models)[0]==f.AUTOREGRESSIVE
    # The best path must still pass every promotion gate.
    scores[f.AUTOREGRESSIVE]["rmse"]=300.
    assert f._select_model([None]*339,scores,predictions,models)[0]==f.ADAPTIVE


def test_model_selection_exact_ties_keep_established_order():
    models=(f.BASELINE,f.ANNUAL,f.ADAPTIVE,f.AUTOREGRESSIVE)
    scores={m:{k:100. if m==f.BASELINE else 80.
               for k in ("mae","rmse","mae_path","rmse_path")} for m in models}
    predictions={m:np.ones(7) for m in models}
    assert f._select_model([None]*f.MIN_SELECTION,scores,predictions,models)[0]==f.ANNUAL


@pytest.mark.parametrize("span,expected",[(718,365),(545,365),(352,172),(270,90),(210,90)])
def test_annual_split_reserves_calibration_by_calendar_not_scores(span,expected):
    starts=pd.date_range("2024-12-01",periods=span)
    paths=[(d,np.ones(7),{f.BASELINE:np.ones(7),f.ANNUAL:np.zeros(7)}) for d in starts]
    split,days=f._annual_split(paths,starts[-1]+timedelta(days=6))
    assert days==expected
    selection=[r for r in paths if r[0]+timedelta(days=6)<split]
    calibration=[r for r in paths if r[0]>=split]
    assert selection[-1][0]+timedelta(days=6)<calibration[0][0]
    assert len(calibration)==span-days
    assert len(selection)+len(calibration)==span-6
    changed=[(d,a*999,{m:p*888 for m,p in preds.items()}) for d,a,preds in paths]
    assert f._annual_split(changed,starts[-1]+timedelta(days=6))==(split,days)
    seasons=f._selection_seasons(selection,(f.BASELINE,f.ANNUAL))
    assert sum(v["paths"] for v in seasons.values())==len(selection)
    if expected==365:assert all(v["paths"]>0 for v in seasons.values())
    for v in seasons.values():
        for score in v["scores"].values():
            assert score is None if v["paths"]==0 else score["n"]==v["paths"]


def test_direct_ridge_uses_only_complete_matured_input_target_pairs(monkeypatch):
    from gasops_app import predictive
    dates=pd.date_range("2024-01-01",periods=365)
    train=pd.Series(np.arange(len(dates),dtype=float)+100,index=dates)
    future=pd.date_range(dates[-1]+timedelta(days=1),periods=7)
    captured={}
    class Model:
        def fit(self,x,y):
            captured["x"]=x.copy()
            captured["y"]=y.copy()
            return self
        def predict(self,x):
            captured["point"]=x.copy()
            return np.full((1,7),200.)
    monkeypatch.setattr(predictive,"ridge_model",Model)
    result,info=f._ridge_path(train,future)
    assert np.all(result==200.)
    assert info["training_paths"]==352 and info["training_days"]==365
    np.testing.assert_array_equal(captured["x"][0,:7],train.iloc[:7])
    np.testing.assert_array_equal(captured["y"][0],train.iloc[7:14])
    np.testing.assert_array_equal(captured["y"][-1],train.iloc[-7:])
    np.testing.assert_array_equal(captured["point"][0,:7],train.iloc[-7:])
    assert info["training_last"]==dates[-1].date().isoformat()
    # A missing historical day removes every overlapping pair without
    # compressing the calendar or silently imputing the missing value.
    train.iloc[100]=np.nan
    _,info=f._ridge_path(train,future)
    assert info["training_paths"]==338 and info["training_days"]==364
    train.iloc[-1]=np.nan
    prediction,_=f._ridge_path(train,future)
    assert np.isnan(prediction).all()


def test_direct_ridge_fits_seven_outputs_and_rejects_nonconsecutive_targets():
    dates=pd.date_range("2024-01-01",periods=730)
    values=1000+100*np.sin(np.arange(len(dates))*2*np.pi/7)
    train=pd.Series(values,index=dates)
    future=pd.date_range(dates[-1]+timedelta(days=1),periods=7)
    first,info=f._ridge_path(train,future)
    assert first.shape==(7,) and np.isfinite(first).all() and (first>=0).all()
    assert info["training_paths"]==717
    np.testing.assert_allclose(first,1000+100*np.sin(np.arange(730,737)*2*np.pi/7),atol=15)
    bad=future+timedelta(days=1)
    assert np.isnan(f._ridge_path(train,bad)[0]).all()
    assert np.isnan(f._ridge_path(train.drop(dates[100]),future)[0]).all()


def test_optional_direct_ridge_unavailable_does_not_remove_existing_models(monkeypatch):
    monkeypatch.setattr(f,"_ridge_path",lambda *a:(np.full(7,np.nan),
        {"training_paths":0,"minimum_paths":f.MIN_RIDGE_PATHS}))
    r=f.build(seasonal_fixture(730),NOW,require_annual=True)
    assert r["available"] and r["model"]==f.ADAPTIVE
    assert f.AUTOREGRESSIVE not in r["selection_scores"]
    assert f.ENSEMBLE not in r["selection_scores"]
    assert r["selection_decision"]["autoregressive_exclusion"]=="insufficient_common_paths_or_final_fit"


def test_fixed_ensemble_adds_no_fits_and_can_pass_the_original_selection_gates(monkeypatch):
    fits=[]
    def ridge(*args):fits.append("ridge");return np.full(7,80.),{}
    def annual(*args):fits.append("annual");return np.full(7,120.),np.full(7,125.)
    monkeypatch.setattr(f,"_ridge_path",ridge)
    monkeypatch.setattr(f,"_annual_pair",annual)
    monkeypatch.setattr(f,"_predict",lambda *args:np.full(7,200.))
    models=(f.BASELINE,f.ANNUAL,f.ADAPTIVE,f.AUTOREGRESSIVE,f.ENSEMBLE)
    dates=pd.date_range("2026-01-01",periods=7)
    predictions=f._predictions(None,dates,models)
    assert fits==["ridge","annual"]
    np.testing.assert_array_equal(predictions[f.ENSEMBLE],np.full(7,100.))
    rows=[(d,np.full(7,100.),predictions) for d in pd.date_range("2025-01-01",periods=30)]
    scores={m:f._score(rows,m) for m in models}
    selected,decision=f._select_model(rows,scores,predictions,models)
    assert selected==f.ENSEMBLE and decision["candidates"][selected]["eligible"]
    assert decision["ensemble_weights"]=={f.ANNUAL:.5,f.AUTOREGRESSIVE:.5}
    assert scores[selected]["mae_total_gwh"]==scores[selected]["mae_path"]==0
    # A combination cannot bypass the existing promotion gate.
    scores[f.ENSEMBLE]["rmse_path"]=1000.
    assert f._select_model(rows,scores,predictions,models)[0]!=f.ENSEMBLE


def test_interval_score_penalizes_both_misses_and_needlessly_wide_bands():
    rows=[(actual,10.,8.,12.) for actual in (10.,15.,5.)]
    result=f._interval_diagnostics(rows)
    assert result["n"]==3 and result["coverage"]==pytest.approx(1/3)
    assert result["mean_width"]==4 and result["mean_interval_score"]==24
    assert result["bias"]==0 and result["mae"]==pytest.approx(10/3)
    assert result["coverage_gap_pp"]==pytest.approx(100*(1/3-.8))
    wide=f._interval_diagnostics([(a,p,-100.,100.) for a,p,_,_ in rows])
    assert wide["coverage"]==1 and wide["mean_interval_score"]>result["mean_interval_score"]
    missing=f._interval_diagnostics([])
    assert missing["n"]==0 and all(value is None for key,value in missing.items() if key!="n")


def test_replay_diagnoses_seven_horizons_and_both_loss_directions():
    # A previous comparable season is needed to satisfy nominal tail support.
    calendar=pd.date_range("2025-01-01",periods=450)
    series=100+20*np.sin(np.arange(len(calendar))*2*np.pi/31)
    rows=[(calendar[i],series[i:i+7],{f.BASELINE:np.full(7,100.)}) for i in range(len(calendar)-6)]
    report=f._risk_replay(rows,f.BASELINE)
    assert report["windows"]>=f.MIN_EVALUATION_WINDOWS
    assert len(report["horizon_diagnostics"])==7
    assert report["total_diagnostics"]["coverage"]==report["interval80_coverage"]
    assert all(row["n"]==report["windows"] for row in report["horizon_diagnostics"])
    assert all(row["mean_interval_score"]>=row["mean_width"]>=0 for row in report["horizon_diagnostics"])
    for level in f.TAIL_LEVELS:
        assert report["tails"][str(level)]["windows"]==report["downside_tails"][str(level)]["windows"]
    assert report["downside_tails"]["90"]["windows"]>0
    assert all(row["calibration_last_end"]<row["start"] for row in report["evaluations"])
    json.dumps(report,allow_nan=False)


def test_new_risk_directions_render_with_explicit_units_and_no_extra_controls(monkeypatch):
    from streamlit.testing.v1 import AppTest
    from gasops_app import operational_demand_forecast_page as page
    report=f.build(fixture(90),NOW)
    report["model"]=f.ENSEMBLE  # View fixture, not a model promotion.
    report["history_recovery"]={"attempts":{},"last_batch":None,"slice_attempts":{}}
    monkeypatch.setattr(page,"current_report",lambda *args:report)
    monkeypatch.setattr(page,"recovery_control",lambda *args:False)
    app=AppTest.from_string("from gasops_app import operational_demand_forecast_page as page\npage.panel(None,None)",default_timeout=30).run()
    assert not app.exception
    frames=[item.value for item in app.dataframe]
    tail_tables=[frame for frame in frames if "Scostamento" in frame]
    assert tail_tables and all(set(frame["Scostamento"])=={"Sopra previsione","Sotto previsione"} for frame in tail_tables)
    diagnostics=next(frame for frame in frames if "Orizzonte" in frame)
    assert set(diagnostics["Unità"])=={"GWh","GWh/d"}
