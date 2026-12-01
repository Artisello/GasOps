from datetime import date,datetime,timedelta,timezone
from decimal import Decimal as D
from dataclasses import replace
from types import SimpleNamespace
import json
import pytest
from gasops_app.gas_calendar import gas_day_bounds
from gasops_app.italian_network import Observation,load_network_assets,verified_bindings
from gasops_app.programmed_actual import compare
from gasops_app.system_status import build_status,StatusPolicy
from gasops_app.operational_snapshot import freeze,state_export

DAY=date(2026,11,27)
START,STOP=gas_day_bounds(DAY)
NOW=STOP+timedelta(hours=4)
ACQUIRED=NOW-timedelta(hours=1)

@pytest.fixture(scope="module")
def network():return load_network_assets()

def binding(network):
    ids={i.id for i in network.infrastructure if i.category=="entry"}
    return next(b for b in verified_bindings(network) if b.infrastructure_id in ids and b.direction=="entry")

def obs(b,indicator,value):
    stamp=STOP+timedelta(hours=1) if indicator=="Physical Flow" else START-timedelta(hours=1) if indicator=="Nomination" else START+timedelta(hours=3)
    return Observation(b.infrastructure_id,b.point_direction,indicator,D(str(value)),"GWh/d",START,STOP,DAY,
                       ACQUIRED,stamp.isoformat(),"ENTSOG TP Transport Data","https://transparency.entsog.eu/",
                       "fixture-"+indicator,"valid","Confirmed" if indicator=="Physical Flow" else "Non indicato")

def snapshot(b,rows,**kw):
    d=dict(point_direction=b.point_direction,records=tuple(rows),acquired=ACQUIRED,first=DAY,last=DAY,partial=False,failed=False)
    d.update(kw)
    return SimpleNamespace(**d)

def fixture(network):
    b=binding(network)
    return b,[obs(b,"Physical Flow",130),obs(b,"Nomination",100),obs(b,"Renomination",125)]

def select(result,b,basis="Nomination"):
    return next(r for r in result["rows"] if r["point_direction"]==b.point_direction and r["basis"]==basis)

def evaluate(network,b,rows,**kw):
    return compare(network,rows,[snapshot(b,rows)],DAY,NOW,**kw)

def test_separate_programs_and_signed_deviations(network):
    b,rows=fixture(network)
    result=evaluate(network,b,rows)
    n=select(result,b);r=select(result,b,"Renomination")
    assert n["state"]=="high" and D(n["delta_pct"])==30 and D(n["delta_gwh_d"])==30
    assert r["state"]=="normal" and D(r["delta_pct"])==4
    assert n["program_evidence"][0]["published"]==rows[1].observed_at
    assert result["commercial_imbalance"] is None
    assert sum(result["counts"]["Nomination"].values())==result["point_directions"]
    json.dumps(result,allow_nan=False)

@pytest.mark.parametrize("changes,reason",[
    ({"publication_status":"Provisional"},"flusso_non_confermato"),
    ({"quality_status":"conflict"},"dato_non_qualificato"),
    ({"gas_day":None},"periodo_o_unita_incompatibile"),
    ({"unit":"TWh"},"periodo_o_unita_incompatibile"),
    ({"observed_at":None},"cronologia_non_verificata"),
    ({"retrieved_at":NOW+timedelta(seconds=1)},"cronologia_non_verificata"),
])
def test_bad_actual_never_qualified(network,changes,reason):
    b,rows=fixture(network);rows[0]=replace(rows[0],**changes)
    r=select(evaluate(network,b,rows),b)
    assert r["state"]=="unknown" and r["reason"]==reason and r["delta_pct"] is None

def test_post_start_nomination_not_backdated_or_replaced(network):
    b,rows=fixture(network)
    rows[1]=replace(rows[1],observed_at=(START+timedelta(minutes=1)).isoformat())
    result=evaluate(network,b,rows)
    assert select(result,b)["reason"]=="programma_aggiornato_dopo_cutoff"
    assert select(result,b,"Renomination")["state"]=="normal"

def test_zero_program_keeps_absolute_gap_only(network):
    b,rows=fixture(network);rows[1]=replace(rows[1],value=D(0))
    r=select(evaluate(network,b,rows),b)
    assert r["state"]=="unknown" and r["reason"]=="programma_nullo"
    assert D(r["delta_gwh_d"])==130 and r["delta_pct"] is None

def test_missing_nomination_does_not_infer_from_other_point(network):
    b,rows=fixture(network)
    other=next(x for x in verified_bindings(network) if x.point_direction!=b.point_direction)
    rows[1]=obs(other,"Nomination",100)
    r=select(evaluate(network,b,rows),b)
    assert r["reason"]=="misura_mancante" and r["programmed"] is None

def test_partial_or_failed_window_blocks_pair(network):
    b,rows=fixture(network)
    r=select(compare(network,rows,[snapshot(b,rows,partial=True)],DAY,NOW),b)
    assert r["reason"]=="copia_parziale" and r["delta_gwh_d"] is None
    r=select(evaluate(network,b,rows,failures={b.point_direction}),b)
    assert r["reason"]=="aggiornamento_fallito"

def test_distinct_edition_not_silently_selected(network):
    b,rows=fixture(network)
    rows.append(replace(rows[1],value=D(110)))
    assert select(evaluate(network,b,rows),b)["reason"]=="edizione_ambigua"

def test_integration_frozen_status_and_archive_exclusion(network):
    b,rows=fixture(network);p=StatusPolicy()
    status=build_status(network,[snapshot(b,rows)],{},NOW,gas_day=DAY,policy=p)
    assert select(status.programmed_actual,b)["state"]=="high"
    data=json.loads(state_export(freeze(status,NOW,"live_cache",p)))
    assert select(data["programmed_actual"],b)["delta_pct"]=="30"
    assert freeze(status,NOW,"bundled_archive",p).programmed_actual=={}


def test_preliminary_provisional_partial_and_late_program_keep_strict_unknown(network):
    b,rows=fixture(network)
    rows[0]=replace(rows[0],value=D("328.910777"),publication_status="Provisional")
    rows[1]=replace(rows[1],value=D("282.737446"),observed_at=(START+timedelta(hours=1)).isoformat())
    rows[2]=replace(rows[2],value=D("329.248446"))
    data=compare(network,rows,[snapshot(b,rows,partial=True)],DAY,NOW)
    n=select(data,b);r=select(data,b,"Renomination")
    assert n["state"]==r["state"]=="unknown"
    assert n["delta_pct"] is r["delta_pct"] is None
    assert data["counts"]["Nomination"]["high"]==0
    assert data["preliminary_counts"]=={"Nomination":1,"Renomination":1}
    assert set(n["preliminary"]["flags"])=={"copia_parziale","flusso_provvisorio","programma_aggiornato_dopo_cutoff"}
    assert D(n["preliminary"]["delta_pct"]).quantize(D(".01"))==D("16.33")
    assert D(r["preliminary"]["delta_pct"]).quantize(D(".01"))==D("-.10")
    assert "state" not in n["preliminary"]
    json.dumps(data,allow_nan=False)


@pytest.mark.parametrize("changes",[
    {"publication_status":"Unknown"},{"publication_status":"Confirmed | Provisional"},
    {"quality_status":"conflict"},{"observed_at":None},{"observed_at":NOW.isoformat()},
    {"retrieved_at":NOW-timedelta(hours=13)},{"gas_day":None},{"unit":"TWh"},
    {"observed_at":(STOP-timedelta(minutes=1)).isoformat()},
])
def test_preliminary_rejects_bad_actual(network,changes):
    b,rows=fixture(network)
    rows[0]=replace(rows[0],**changes)
    r=select(compare(network,rows,[snapshot(b,rows,partial=True)],DAY,NOW),b)
    assert r["state"]=="unknown" and not r["preliminary"]["available"]


def test_preliminary_no_stitching_across_copies_or_failed_refresh(network):
    b,rows=fixture(network)
    rows[0]=replace(rows[0],publication_status="Provisional")
    copies=[snapshot(b,rows[1:],acquired=ACQUIRED-timedelta(hours=1)),snapshot(b,rows[:1],partial=True)]
    r=select(compare(network,rows,copies,DAY,NOW),b)
    assert not r["preliminary"]["available"]
    r=select(compare(network,rows,[snapshot(b,rows,partial=True)],DAY,NOW,failures={b.point_direction}),b)
    assert not r["preliminary"]["available"]


def test_preliminary_conflicting_tied_copies_not_selected(network):
    b,rows=fixture(network)
    rows[0]=replace(rows[0],publication_status="Provisional")
    altered=[replace(rows[0],value=D(150)),*rows[1:]]
    r=select(compare(network,rows,[snapshot(b,rows,partial=True),snapshot(b,altered,partial=True)],DAY,NOW),b)
    assert r["preliminary"]["reason"]=="edizione_ambigua"


def test_preliminary_zero_program_and_qualified_lane_not_duplicated(network):
    b,rows=fixture(network)
    assert select(evaluate(network,b,rows),b)["preliminary"] is None
    rows[0]=replace(rows[0],publication_status="Provisional")
    rows[1]=replace(rows[1],value=D(0))
    r=select(evaluate(network,b,rows),b)["preliminary"]
    assert r["available"] and r["delta_pct"] is None and D(r["delta_gwh_d"])==130


@pytest.mark.parametrize("reason,status",[("unaligned_record","unaligned"),("conflicting_record","conflict")])
def test_unrelated_capacity_defect_does_not_block_qualified_pair(network,reason,status):
    b,rows=fixture(network)
    rows.append(replace(obs(b,"Firm Technical",200),quality_status=status))
    result=compare(network,rows,[snapshot(b,rows,partial=True,partial_reasons=(reason,))],DAY,NOW)
    n=select(result,b)
    assert n["state"]=="high" and n["unrelated_local_defects"] and not n["indicator_scope_blockers"]
    assert n["preliminary"] is None


def test_nomination_defect_only_blocks_nomination(network):
    b,rows=fixture(network)
    rows[1]=replace(rows[1],quality_status="conflict")
    result=compare(network,rows,[snapshot(b,rows,partial=True,partial_reasons=("conflicting_record",))],DAY,NOW)
    assert select(result,b)["state"]=="unknown"
    assert select(result,b,"Renomination")["state"]=="normal"


@pytest.mark.parametrize("reasons",[(),("pagination_unverified",),("unaligned_record","pagination_unverified"),("conflicting_record",)])
def test_global_or_unexplained_partial_never_promoted(network,reasons):
    b,rows=fixture(network)
    rows.append(replace(obs(b,"Firm Technical",200),quality_status="unaligned"))
    n=select(compare(network,rows,[snapshot(b,rows,partial=True,partial_reasons=reasons)],DAY,NOW),b)
    assert n["state"]=="unknown" and n["indicator_scope_blockers"]


def test_provisional_flow_stays_preliminary_with_unrelated_defect(network):
    b,rows=fixture(network)
    rows[0]=replace(rows[0],publication_status="Provisional")
    rows.append(replace(obs(b,"Firm Technical",200),quality_status="unaligned"))
    n=select(compare(network,rows,[snapshot(b,rows,partial=True,partial_reasons=("unaligned_record",))],DAY,NOW),b)
    assert n["state"]=="unknown" and n["reason"]=="flusso_non_confermato"
    assert n["preliminary"]["available"]


def test_tied_copy_hole_blocks_strict_pair(network):
    b,rows=fixture(network)
    n=select(compare(network,rows,[snapshot(b,rows),snapshot(b,rows[1:])],DAY,NOW),b)
    assert n["state"]=="unknown" and n["reason"]=="edizione_ambigua"


def bulk_copy(b,flow,**kw):
    d=dict(acquired=ACQUIRED+timedelta(minutes=10),partial=True,
           partial_reasons=("bulk_flow_only","pagination_unverified"),
           acquisition_mode="bulk_flow_documentary")
    d.update(kw)
    return snapshot(b,[replace(flow,retrieved_at=d["acquired"])],**d)


@pytest.mark.parametrize("publication",["Provisional","Confirmed"])
def test_newer_bulk_does_not_hide_coherent_original_pair(network,publication):
    b,rows=fixture(network)
    rows[0]=replace(rows[0],publication_status=publication)
    bulk=bulk_copy(b,rows[0])
    result=compare(network,bulk.records+tuple(rows[1:]),[snapshot(b,rows,partial=True),bulk],DAY,NOW)
    n=select(result,b)
    assert n["state"]=="unknown" and n["delta_gwh_d"] is None
    p=n["preliminary"]
    assert p["available"] and D(p["delta_gwh_d"])==30 and D(p["delta_pct"])==30
    assert "copia_massiva_coerente" in p["flags"]
    assert p["copy_acquired_at"]==ACQUIRED.isoformat()
    assert p["bulk_checked_at"]==bulk.acquired.isoformat()
    assert {e["acquired"] for e in p["evidence"]}=={ACQUIRED.isoformat()}


@pytest.mark.parametrize("changes",[{"value":D(140)},{"publication_status":"Provisional"},
    {"observed_at":(STOP+timedelta(hours=2)).isoformat()},{"quality_status":"conflict"}])
def test_changed_bulk_cannot_resurrect_old_pair(network,changes):
    b,rows=fixture(network)
    bulk=bulk_copy(b,replace(rows[0],**changes))
    n=select(compare(network,bulk.records+tuple(rows[1:]),[snapshot(b,rows),bulk],DAY,NOW),b)
    assert n["state"]=="unknown" and not n["preliminary"]["available"]


def test_newer_detailed_hole_is_not_resurrected_by_bulk(network):
    b,rows=fixture(network)
    copies=[snapshot(b,rows),snapshot(b,rows[:1],acquired=ACQUIRED+timedelta(minutes=5),partial=True),
            bulk_copy(b,rows[0])]
    n=select(compare(network,rows,copies,DAY,NOW),b)
    assert n["state"]=="unknown" and not n["preliminary"]["available"]


def test_coherent_bulk_does_not_override_failed_refresh(network):
    b,rows=fixture(network)
    n=select(compare(network,rows,[snapshot(b,rows),bulk_copy(b,rows[0])],DAY,NOW,failures={b.point_direction}),b)
    assert not n["preliminary"]["available"]
