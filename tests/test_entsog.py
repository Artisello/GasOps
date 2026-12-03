import json
from datetime import date,datetime,timedelta,timezone

import pytest

from gasops_app.entsog import POINTS, combine, gas_timestamp, month_windows, parse_month, _last_completed
from gasops_app.quality import inspect

NOW=datetime(2026,11,18,12,tzinfo=timezone.utc)
DAY=date(2026,11,16)

def record(point,day=DAY,value=1_000_000):
    return {"operatorKey":point[:11],"pointKey":point[11:-4],"directionKey":"exit",
            "indicator":"Physical Flow","periodType":"day","unit":"kWh/d",
            "periodFrom":day.isoformat()+"T06:00:00+01:00",
            "periodTo":(day+timedelta(days=1)).isoformat()+"T06:00:00+01:00",
            "flowStatus":"Provisional","value":value}

def test_complete_three_points_and_missing_period():
    records=[record(p,value=1_000_000*(i+1)) for i,p in enumerate(POINTS)]
    records.append(record(next(iter(POINTS)),DAY+timedelta(days=1)))
    m=parse_month({"operationalData":records},DAY,DAY+timedelta(days=1),NOW)
    bundle=combine([m],DAY,DAY+timedelta(days=1))
    values=inspect(bundle,NOW).usable
    assert values.iloc[0]["demand_gwh"]==6
    assert values["demand_gwh"].isna().sum()==1
    assert values["supply_gwh"].isna().all()
    assert bundle.origin.latest_period==DAY.isoformat()
    assert not bundle.origin.archive

def test_unknown_unit_and_no_complete_rejected():
    rows=[record(p) for p in POINTS]
    with pytest.raises(ValueError,match="Nessun giorno"):
        parse_month({"operationalData":rows[:2]},DAY,DAY,NOW)
    rows[0]["unit"]="m3/d"
    with pytest.raises(ValueError,match="Unità"):
        parse_month({"operationalData":rows},DAY,DAY,NOW)

def test_conflicts_not_double_counted():
    rows=[record(p) for p in POINTS]
    next_day=DAY+timedelta(days=1)
    rows += [record(p,next_day) for p in POINTS]
    rows.append(record(next(iter(POINTS)),next_day,2_000_000))
    m=parse_month({"operationalData":rows},DAY,next_day,NOW)
    bundle=combine([m],DAY,next_day)
    assert inspect(bundle,NOW).usable["demand_gwh"].isna().sum()==1
    assert "versioni_in_conflitto" in bundle.rows.iloc[1]["source_flag"]


def test_overlapping_partial_editions_reconcile_closed_day():
    rows=[dict(record(p),lastUpdateDateTime=(NOW-timedelta(hours=2)).isoformat()) for p in POINTS]
    disputed=dict(rows[0],value=2_000_000)
    stale=parse_month({"operationalData":[*rows[:2],disputed]},DAY,DAY,NOW,allow_partial=True)
    repair=parse_month({"operationalData":[dict(rows[0],lastUpdateDateTime=(NOW-timedelta(hours=1)).isoformat()),
                                          rows[2]]},DAY,DAY,NOW,allow_partial=True)
    patched=combine([stale,repair,repair],DAY,DAY)
    assert patched.rows.iloc[0]["demand_gwh"]==3
    flags=patched.rows.iloc[0]["source_flag"]
    assert "copertura_parziale" not in flags and "versioni_in_conflitto" not in flags
    tied=parse_month({"operationalData":[rows[0],rows[2]]},DAY,DAY,NOW,allow_partial=True)
    conflict=combine([stale,tied],DAY,DAY,documentary_only=True)
    assert conflict.rows.iloc[0]["demand_gwh"]==""
    assert "versioni_in_conflitto" in conflict.rows.iloc[0]["source_flag"]

def test_gas_day_dst_and_windows():
    assert gas_timestamp("2026-10-24T06:00:00+02:00")[1].hour==4
    assert gas_timestamp("2026-10-25T06:00:00+01:00")[1].hour==5
    assert gas_timestamp("2026-11-16T05:00:00")[2]
    with pytest.raises(ValueError):
        gas_timestamp("2026-11-16T01:00:00")
    assert _last_completed(NOW)==date(2026,11,17)
    assert _last_completed(NOW.replace(hour=2))==date(2026,11,16)
    assert list(month_windows(DAY,2))==[(date(2026,11,1),DAY),(date(2026,10,1),date(2026,10,31))]


def test_request_uses_documented_point_keys_and_bounded_window(monkeypatch):
    import gasops_app.entsog as en
    calls=[]
    def fake(store,**kwargs):
        calls.append(kwargs)
        raise en.SourceUnavailable("ENTSOG: tempo di risposta superato.")
    monkeypatch.setattr(en,"retrieve",fake)
    with pytest.raises(en.SourceUnavailable,match="tempo di risposta superato"):
        en.load(None,now=NOW)
    assert len(calls)==2
    assert calls[0]["params"]["pointDirection"] == (
        "IT-TSO-0001DIS-00005exit,IT-TSO-0001FNC-00006exit,IT-TSO-0001FNC-00005exit")
    assert calls[0]["params"]["to"]=="2026-11-17"
    assert set(calls[0]["params"]["pointDirection"].split(","))==set(en.QUERY_POINTS)
    assert "operatorKey" not in calls[0]["params"] and "directionKey" not in calls[0]["params"]
    assert calls[0]["params"]["offset"]==0
    # Hosted live evidence: narrow ENTSOG requests took 29–36 seconds.
    assert all(call["timeout"]==(5,65) for call in calls)
    assert all(call["attempts"]==1 for call in calls)
    assert calls[0]["diagnostics"] is True


def test_live_metadata_count_21_total_24_accepts_complete_grid():
    first=date(2026,11,8)
    last=date(2026,11,14)
    rows=[record(p,first+timedelta(days=i)) for i in range(7) for p in POINTS]
    meta={"count":21,"total":24,"offset":0,"limit":500}
    month=parse_month({"meta":meta,"operationalData":rows},first,last,NOW)
    bundle=combine([month],first,last)
    assert len(bundle.rows)==7
    assert inspect(bundle,NOW).usable["demand_gwh"].eq(3).all()
    assert bundle.rows["source_flag"].str.contains("metadati_totale_discordante").all()


@pytest.mark.parametrize("case",["missing","duplicate","conflict","null"])
def test_discrepant_total_rejects_incomplete_grid_even_with_matching_count(case):
    last=DAY+timedelta(days=1)
    rows=[record(p,d) for d in (DAY,last) for p in POINTS]
    if case=="missing":
        rows.pop()
    elif case=="duplicate":
        rows[-1]=dict(rows[0])
    elif case=="conflict":
        rows.append(record(next(iter(POINTS)),DAY,2_000_000))
    else:
        rows[-1]["value"]=None
    meta={"count":len(rows),"total":len(rows)+3,"offset":0,"limit":500}
    with pytest.raises(ValueError,match="Copertura ENTSOG incompleta"):
        parse_month({"meta":meta,"operationalData":rows},DAY,last,NOW)


def test_discrepant_total_only_accepted_on_unsaturated_count_matched_page():
    rows=[record(p) for p in POINTS]
    for bad in ({"count":2,"total":6,"offset":0},
                {"count":3,"total":6,"offset":1},
                {"total":6},
                {"count":3,"total":6,"offset":0,"limit":3},
                {"count":3,"total":2,"offset":0,"limit":500}):
        with pytest.raises(ValueError):
            parse_month({"meta":bad,"operationalData":rows},DAY,DAY,NOW)


def test_controlled_diagnostics_distinguish_empty_from_incomplete():
    from gasops_app.public_data import SourceSchemaError
    with pytest.raises(SourceSchemaError,match="Nessun record"):
        parse_month({"operationalData":[]},DAY,DAY,NOW)
    with pytest.raises(SourceSchemaError,match="campi obbligatori"):
        parse_month({"operationalData":[{}]},DAY,DAY,NOW)



def test_recent_partial_48_of_51_retains_complete_days_and_missing_tail(monkeypatch):
    import gasops_app.entsog as en
    import pandas as pd
    first=date(2026,11,1)
    last=date(2026,11,17)
    rows=[record(p,first+timedelta(days=i)) for i in range(16) for p in POINTS]
    payload={"meta":{"count":48,"total":51,"offset":0,"limit":500},"operationalData":rows}
    def fake(store,**kwargs):
        if kwargs["params"]["from"]==first.isoformat():
            return kwargs["parse"](json.dumps(payload),NOW)
        raise en.SourceUnavailable("Fonte non disponibile")
    monkeypatch.setattr(en,"retrieve",fake)
    bundle,warning=en.load(None,now=NOW)
    usable=inspect(bundle,NOW).usable
    assert bundle.origin.latest_period=="2026-11-16"
    assert usable["demand_gwh"].notna().sum()==16
    assert pd.isna(usable.loc["2026-11-17","demand_gwh"])
    assert "48/51" in warning and "copertura parziale" in warning
    assert "verificata integralmente" not in warning
    assert "copertura_parziale" in bundle.rows.iloc[-1]["source_flag"]


def test_recent_partial_still_rejects_bad_schema_and_conflicting_days():
    rows=[record(p,d) for d in (DAY,DAY+timedelta(days=1)) for p in POINTS]
    rows.append(record(next(iter(POINTS)),DAY+timedelta(days=1),2_000_000))
    payload={"meta":{"count":7,"total":9,"offset":0,"limit":500},"operationalData":rows}
    m=parse_month(payload,DAY,DAY+timedelta(days=1),NOW,allow_partial=True)
    bundle=combine([m],DAY,DAY+timedelta(days=1))
    assert m.valid_slots==5
    assert inspect(bundle,NOW).usable["demand_gwh"].notna().sum()==1
    assert "versioni_in_conflitto" in bundle.rows.iloc[1]["source_flag"]
    payload["meta"]["count"]=6
    with pytest.raises(ValueError,match="Conteggio"):
        parse_month(payload,DAY,DAY+timedelta(days=1),NOW,allow_partial=True)


def test_srg_publication_is_bound_to_selected_revision():
    old=[dict(record(p),lastUpdateDateTime="2026-11-17T07:00:00Z") for p in POINTS]
    latest=[dict(r,flowStatus="Confirmed",lastUpdateDateTime="2026-11-17T08:00:00Z") for r in old]
    a=parse_month({"operationalData":old},DAY,DAY,NOW)
    b=parse_month({"operationalData":old+latest},DAY,DAY,NOW)
    assert "publication_provisional" in combine([a],DAY,DAY).rows.iloc[0].source_flag
    assert "publication_confirmed" in combine([a,b],DAY,DAY).rows.iloc[0].source_flag
    tied=dict(latest[0],flowStatus="Provisional")
    c=parse_month({"operationalData":latest+[tied]},DAY,DAY,NOW)
    assert "publication_mixed" in combine([c],DAY,DAY).rows.iloc[0].source_flag
    assert "publication_mixed" in combine([b,c],DAY,DAY).rows.iloc[0].source_flag
    assert inspect(combine([c],DAY,DAY),NOW).usable.iloc[0].demand_gwh==3


def test_tied_edition_conflict_is_order_independent_and_cannot_be_erased():
    from itertools import permutations
    import pandas as pd
    rows=[dict(record(p),flowStatus="Confirmed",lastUpdateDateTime="2026-11-17T08:00:00Z") for p in POINTS]
    # Include another complete day so conflicting target cells remain observable.
    other=[record(p,DAY-timedelta(days=1)) for p in POINTS]
    a=parse_month({"operationalData":rows+other},DAY-timedelta(days=1),DAY,NOW)
    b=parse_month({"operationalData":[dict(rows[0],value=2_000_000),*rows[1:],*other]},DAY-timedelta(days=1),DAY,NOW)
    for order in permutations((a,b,a)):
        r=combine(list(order),DAY-timedelta(days=1),DAY).rows.iloc[-1]
        assert "versioni_in_conflitto" in r.source_flag
        assert pd.isna(r.demand_gwh) or r.demand_gwh==""

@pytest.mark.parametrize("stamp,verified",[(None,False),("2026-11-16T08:00:00Z",False),
    ("2026-11-17T08:00:00Z",True),("2026-11-19T08:00:00Z",False)])
def test_srg_confirmed_requires_postclose_constituent_revision(stamp,verified):
    from gasops_app.entsog_publication import srg_chronology_verified
    rows=[dict(record(p),flowStatus="Confirmed",lastUpdateDateTime=stamp) for p in POINTS]
    m=parse_month({"operationalData":rows,"meta":{"count":3,"total":3,"offset":0}},DAY,DAY,NOW)
    flags=combine([m],DAY,DAY).rows.iloc[0].source_flag
    assert "publication_confirmed" in flags
    assert srg_chronology_verified(flags)==verified


@pytest.mark.parametrize("meta,duplicate,flag",[
    ({},False,"metadati_mancanti"),
    ({"count":3},False,"metadati_mancanti"),
    ({"count":4,"total":4},True,"record_duplicati"),
])
def test_srg_complete_values_do_not_certify_unverified_metadata(meta,duplicate,flag):
    from gasops_app.entsog_publication import srg_chronology_verified
    rows=[dict(record(p),flowStatus="Confirmed",lastUpdateDateTime="2026-11-17T08:00:00Z") for p in POINTS]
    if duplicate:rows.append(dict(rows[0]))
    result=parse_month({"operationalData":rows,"meta":meta},DAY,DAY,NOW)
    r=combine([result],DAY,DAY).rows.iloc[0]
    assert result.valid_slots==3 and result.metadata_warning
    assert r.demand_gwh==3 and flag in r.source_flag
    assert not srg_chronology_verified(r.source_flag)


@pytest.mark.parametrize("meta",[{"count":True,"total":3},{"count":3,"total":3.5},{"count":3,"total":3,"limit":3}])
def test_srg_rejects_invalid_or_saturated_metadata(meta):
    rows=[record(p) for p in POINTS]
    with pytest.raises(ValueError):
        parse_month({"operationalData":rows,"meta":meta},DAY,DAY,NOW)
