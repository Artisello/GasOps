from datetime import datetime,timezone,timedelta
from types import SimpleNamespace
import pandas as pd
import pytest

from gasops_app.data import frame_bundle,utc_starts
from gasops_app.models import Origin,Kind
from gasops_app.store import Store
from gasops_app.forecast import Forecast,ForecastPoint
from gasops_app.forecast_ledger import capture,observe,report
from gasops_app.quality import inspect

NOW=datetime(2026,11,29,12,tzinfo=timezone.utc)

def bundle(end,acquired,*,value=100.,archive=False,grain="daily"):
    dates=pd.date_range(end=end,periods=60,freq="D" if grain=="daily" else "MS")
    rows=pd.DataFrame({"period":dates.strftime("%Y-%m-%d"),"timestamp_utc":[t.isoformat() for t in utc_starts(dates,grain)],
                      "energy_unit":"GWh","demand_gwh":value,"source_flag":"publication_provisional"})
    return frame_bundle(rows,Origin(name="ENTSOG · aggregati di prelievo SRG" if grain=="daily" else "Eurostat · Italia",
                       kind=Kind.HISTORICAL,grain=grain,fields=("demand_gwh",),description="fixture",
                       retrieved_at=acquired,archive=archive))

def context(b,now,targets):
    return SimpleNamespace(bundle=b,as_of=now,inspection=inspect(b,now),model="Automatic",
        projection=Forecast(model="Seasonal regression",points=[ForecastPoint(period=t,estimate=110,lower_80=90,upper_80=130) for t in targets]))

def test_first_forecast_immutable_no_nowcast_and_revisions(tmp_path):
    store=Store(tmp_path/"state.sqlite3")
    b=bundle("2026-11-27",NOW)
    ctx=context(b,NOW,["2026-11-28","2026-11-29","2026-11-30","2026-12-02","2026-12-06"])
    assert capture(store,ctx,clock=lambda:NOW)==3
    ctx.projection.points[-1].estimate=115
    assert capture(store,ctx,clock=lambda:NOW)==0
    rows=report(Store(store.path),NOW)["forecasts"]
    assert {r["horizon"] for r in rows}=={1,3,7}
    assert all(r["estimate"]==110 and r["baseline"]==100 for r in rows)
    later=NOW+timedelta(days=3)
    obs=bundle("2026-11-30",later,value=105.)
    assert observe(store,obs,clock=lambda:later)==1
    assert observe(store,obs,clock=lambda:later)==0
    latest=later+timedelta(days=1)
    assert observe(store,bundle("2026-11-30",latest,value=115.),clock=lambda:latest)==1
    result=report(store,latest)
    assert len(result["actual_vintages"])==2
    scores={r["vintage"]:r for r in result["scores"] if r["series"]=="SRG" and r["horizon"]==1}
    assert scores["first"]["mae"]==5 and scores["first"]["bias"]==5
    assert scores["latest"]["mae"]==5 and scores["latest"]["bias"]==-5
    assert scores["first"]["baseline_mae"]==5 and scores["latest"]["baseline_mae"]==15
    assert scores["first"]["coverage_80_pct"]==100 and not scores["first"]["diagnostic_minimum_met"]

def test_no_backdated_issue_or_incomplete_training(tmp_path):
    store=Store(tmp_path/"state.sqlite3")
    b=bundle("2026-11-29",NOW)
    with pytest.raises(ValueError,match="Training"):
        capture(store,context(b,NOW,["2026-11-30"]),clock=lambda:NOW)
    assert not report(store,NOW)["forecasts"]
    old=bundle("2026-11-27",NOW,archive=True)
    with pytest.raises(ValueError):capture(store,context(old,NOW,["2026-11-30"]),clock=lambda:NOW)

def test_monthly_period_already_started_excluded(tmp_path):
    store=Store(tmp_path/"state.sqlite3")
    b=bundle("2026-10-01",NOW,grain="monthly")
    assert capture(store,context(b,NOW,["2026-11-01","2026-12-01","2027-01-01"]),clock=lambda:NOW)==2
    rows=report(store,NOW)["forecasts"]
    assert {r["target"] for r in rows}=={"2026-12-01","2027-01-01"}
    assert all(r["unit"]=="GWh/mese" for r in rows)
    assert observe(store,bundle("2026-12-01",NOW,grain="monthly"),clock=lambda:NOW)==0

def test_missing_actual_not_zero_and_budget_independent(tmp_path):
    store=Store(tmp_path/"state.sqlite3")
    b=bundle("2026-11-27",NOW)
    capture(store,context(b,NOW,["2026-11-30"]),clock=lambda:NOW)
    later=NOW+timedelta(days=4)
    rows=report(store,later)["scores"]
    r=next(r for r in rows if r["series"]=="SRG" and r["horizon"]==1)
    assert r["missing"]==1 and r["n"]==0 and r["mae"] is None
    assert store.llm_usage(now=later)==0


def test_earlier_report_does_not_include_later_captures(tmp_path):
    store=Store(tmp_path/"state.sqlite3")
    b=bundle("2026-11-27",NOW)
    capture(store,context(b,NOW,["2026-11-30"]),clock=lambda:NOW)
    later=NOW+timedelta(days=3)
    observe(store,bundle("2026-11-30",later),clock=lambda:later)
    assert not report(store,NOW-timedelta(seconds=1))["forecasts"]
    assert not report(store,NOW)["actual_vintages"]
    assert len(report(store,later)["actual_vintages"])==1
