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
    assert r["model"]==f.ANNUAL
    assert r["model_training_days"]==f.WINDOW
    assert r["model_training_first"]==str(LAST-timedelta(days=f.WINDOW-1))
    assert r["model_training_last"]==str(LAST)
    assert r["annual_candidate_training_days"]==f.WINDOW
    assert r["selection_n"]+r["calibration_paths"]<=f.ANNUAL_BACKTEST_DAYS
    assert r["selection_scores"][f.ANNUAL]["mae_path"]<r["selection_scores"][f.BASELINE]["mae_path"]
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
    assert first["risk"]["empirical_frequency_above_point"]==second["risk"]["empirical_frequency_above_point"]
    assert first["risk"]["interval_method"]=="exact_empirical_support"
    assert first["risk"]["conditioning"]["used_paths"]<=first["calibration_paths"]
