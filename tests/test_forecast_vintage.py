from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
import pandas as pd
import json

import pytest

from gasops_app.forecast_ledger import capture,observe,report
from gasops_app.forecast_vintage import actual_evidence
from gasops_app.data import frame_bundle, utc_starts
from gasops_app.models import Origin, Kind
from gasops_app.forecast import Forecast, ForecastPoint
from gasops_app.quality import inspect
from gasops_app.store import Store
NOW=datetime(2026,11,29,12,tzinfo=timezone.utc)

def bundle(end,acquired,*,value=100.,grain="daily"):
    dates=pd.date_range(end=end,periods=60,freq="D" if grain=="daily" else "MS")
    rows=pd.DataFrame({"period":dates.strftime("%Y-%m-%d"),"timestamp_utc":[t.isoformat() for t in utc_starts(dates,grain)],
                      "energy_unit":"GWh","demand_gwh":value,"source_flag":"publication_provisional"})
    return frame_bundle(rows,Origin(name="ENTSOG · aggregati di prelievo SRG" if grain=="daily" else "Eurostat · Italia",
                       kind=Kind.HISTORICAL,grain=grain,fields=("demand_gwh",),description="fixture",
                       retrieved_at=acquired))

def context(b,now,targets):
    return SimpleNamespace(bundle=b,as_of=now,inspection=inspect(b,now),model="Automatic",
        projection=Forecast(model="Seasonal regression",points=[ForecastPoint(period=t,estimate=110,lower_80=90,upper_80=130) for t in targets]))


def evidence_bundle(end,at,*,value=100.,state="confirmed",oldest=None,grain="daily",published=None):
    b=bundle(end,at,value=value,grain=grain)
    rows=b.rows.copy()
    rows["source_flag"]=(f"publication_{state} acquisition_oldest={(oldest or at).isoformat()} srg_chronology_verified"
                         if grain=="daily" else "")
    return frame_bundle(rows,b.origin.model_copy(update={"published_at":published}))


def score(data,key="qualified_scores",vintage="first_qualified",h=1,scope="SRG"):
    return next(r for r in data[key] if r["series"]==scope and r["horizon"]==h and r["vintage"]==vintage)


def setup(store,*,confirmed=True):
    b=evidence_bundle("2026-11-27",NOW) if confirmed else bundle("2026-11-27",NOW)
    ctx=context(b,NOW,["2026-11-30","2026-12-01"])
    assert capture(store,ctx,clock=lambda:NOW)==1
    return ctx


def test_provisional_then_confirmed_then_review_preserves_separate_scores(tmp_path):
    store=Store(tmp_path/"ledger.sqlite3")
    setup(store)
    issued=report(store,NOW)["forecasts"][0]
    assert issued["training_evidence"]["state"]=="qualified"
    assert issued["training_evidence"]["qualification_counts"]["qualified"]==60
    assert len(issued["training_evidence"]["training_sha256"])==64
    assert issued["context_as_of"]==NOW.isoformat()
    first=NOW+timedelta(days=3)
    second=first+timedelta(days=1)
    third=second+timedelta(days=1)
    assert observe(store,evidence_bundle("2026-11-30",first,value=105.,state="provisional"),clock=lambda:first)==1
    assert score(report(store,first))["n"]==0
    assert observe(store,evidence_bundle("2026-11-30",second,value=115.),clock=lambda:second)==1
    assert observe(store,evidence_bundle("2026-11-30",third,value=130.,state="mixed"),clock=lambda:third)==1
    data=report(store,third)
    assert data["schema_version"]==2
    assert [v["qualification"]["state"] for v in data["actual_vintages"]]==["review","qualified","review"]
    assert score(data,"scores","first")["mae"]==5
    assert score(data,"scores","latest")["mae"]==20
    assert score(data)["mae"]==5
    assert score(data,vintage="latest_qualified")["mae"]==5
    assert score(data)["wape_pct"]==pytest.approx(500/115)
    assert score(report(store,first))["missing"]==1


def test_unqualified_training_remains_documentary_even_with_confirmed_actual(tmp_path):
    store=Store(tmp_path/"ledger.sqlite3")
    setup(store,confirmed=False)
    at=NOW+timedelta(days=3)
    observe(store,evidence_bundle("2026-11-30",at),clock=lambda:at)
    data=report(store,at)
    assert data["forecasts"][0]["training_evidence"]["state"]=="review"
    assert score(data,"scores","first")["n"]==1
    assert score(data)["n"]==0 and score(data)["mae"] is None


def test_same_acquisition_conflicting_actual_is_not_overwritten(tmp_path):
    store=Store(tmp_path/"ledger.sqlite3")
    setup(store)
    at=NOW+timedelta(days=3)
    first=evidence_bundle("2026-11-30",at,value=100.)
    assert observe(store,first,clock=lambda:at)==1
    assert observe(store,first,clock=lambda:at)==0
    with pytest.raises(ValueError,match="conflitto"):
        observe(store,evidence_bundle("2026-11-30",at,value=101.),clock=lambda:at)
    assert report(store,at)["actual_vintages"][0]["actual"]==100.


@pytest.mark.parametrize("delta",[-2,1])
def test_bad_constituent_chronology_not_recorded(tmp_path,delta):
    store=Store(tmp_path/"ledger.sqlite3")
    setup(store)
    at=NOW+timedelta(days=3)
    bad=evidence_bundle("2026-11-30",at,oldest=at+timedelta(days=delta))
    assert observe(store,bad,clock=lambda:at)==0
    assert score(report(store,at),"scores","first")["missing"]==1


def test_source_acquired_after_context_is_rejected(tmp_path):
    store=Store(tmp_path/"ledger.sqlite3")
    b=evidence_bundle("2026-11-27",NOW)
    ctx=context(b,NOW-timedelta(seconds=1),["2026-11-30"])
    with pytest.raises(ValueError,match="origine temporale"):
        capture(store,ctx,clock=lambda:NOW)
    assert not report(store,NOW)["forecasts"]


def test_dataset_update_after_acquisition_rejected(tmp_path):
    store=Store(tmp_path/"ledger.sqlite3")
    b=evidence_bundle("2026-10-01",NOW,grain="monthly",published=NOW+timedelta(seconds=1))
    with pytest.raises(ValueError):
        capture(store,context(b,NOW,["2026-12-01"]),clock=lambda:NOW)


def test_eurostat_dataset_update_not_cell_publication():
    closed=NOW-timedelta(days=2)
    result=actual_evidence("IT","",NOW,NOW-timedelta(days=1),closed)
    assert result["state"]=="qualified" and result["publication_status"]=="dataset_only"
    assert result["target_publication_at"] is None and not result["finality_certified"]
    assert actual_evidence("IT","p",NOW,NOW,closed)["state"]=="review"
    assert actual_evidence("IT","",NOW,None,closed)["state"]=="review"


def test_legacy_rows_never_count_as_qualified(tmp_path):
    store=Store(tmp_path/"ledger.sqlite3")
    setup(store)
    at=NOW+timedelta(days=3)
    observe(store,evidence_bundle("2026-11-30",at),clock=lambda:at)
    with store._connect() as db:
        for table,field in (("forecast_ledger","training_evidence"),("forecast_actuals","qualification")):
            raw=db.execute(f"SELECT payload FROM {table}").fetchone()[0]
            row=json.loads(raw);row.pop(field)
            db.execute(f"UPDATE {table} SET payload=?",(json.dumps(row),))
    data=report(store,at)
    assert score(data,"scores","first")["n"]==1
    assert score(data)["n"]==0


def test_legacy_confirmed_label_does_not_prove_constituent_publication_chronology():
    flags=f"publication_confirmed acquisition_oldest={NOW.isoformat()}"
    evidence=actual_evidence("SRG",flags,NOW,None,NOW-timedelta(days=1))
    assert evidence["state"]=="review"
    assert "constituent_publication_chronology_unverified" in evidence["reasons"]
