from datetime import datetime,timedelta,timezone
from types import SimpleNamespace
import pytest

from gasops_app.entsog import FIELDS
from gasops_app.entsog_confirmation import sector_state,point_state,priority_keys
from gasops_app.gas_calendar import closed_gas_day,gas_day_bounds
from gasops_app.operational_acquisition import plan,TTL
from gasops_app.italian_network import load_network_assets,verified_bindings

NOW=datetime(2026,11,30,12,tzinfo=timezone.utc)
DAY=closed_gas_day(NOW)
CLOSED=gas_day_bounds(DAY)[1]

def sector():
    return SimpleNamespace(values={(DAY,f):1 for f in FIELDS},
        publications={(DAY,f):"confirmed" for f in FIELDS},
        revisions={(DAY,f):CLOSED+timedelta(minutes=1) for f in FIELDS},
        failed=False,retrieved_at=NOW)

@pytest.mark.parametrize("defect,status",[
    ("none","confirmed"),("provisional","provisional"),("missing","missing"),
    ("metadata","revision_scope_unverified"),("unknown","publication_unverified"),
    ("future","chronology_unverified"),("unpublished","chronology_unverified"),
    ("failed","refresh_failed")])
def test_srg_numeric_coverage_is_not_confirmation(defect,status):
    r=sector();key=DAY,FIELDS[0]
    if defect=="provisional":r.publications[key]="provisional"
    elif defect=="missing":r.values[key]=None
    elif defect=="metadata":r.metadata_warning=True
    elif defect=="unknown":r.publications[key]="unknown"
    elif defect=="future":r.revisions[key]=NOW+timedelta(seconds=1)
    elif defect=="unpublished":r.revisions.pop(key)
    elif defect=="failed":r.failed=True
    assert sector_state(r,DAY)==status

@pytest.mark.parametrize("defect,status",[
    ("none","confirmed"),("partial","revision_scope_unverified"),("provisional","provisional"),
    ("unknown","publication_unverified"),("invalid","record_unverified"),
    ("before_close","chronology_unverified"),("missing_timestamp","chronology_unverified")])
def test_point_publication_and_response_completeness(defect,status):
    row=SimpleNamespace(gas_day=DAY,indicator="Physical Flow",value=1,
        quality_status="valid",publication_status="Confirmed",retrieved_at=NOW,
        observed_at=(CLOSED+timedelta(minutes=1)).isoformat())
    r=SimpleNamespace(records=[row],failed=False,partial=False)
    if defect=="partial":r.partial=True
    elif defect=="provisional":row.publication_status="Provisional"
    elif defect=="unknown":row.publication_status="Non indicato"
    elif defect=="invalid":row.quality_status="unaligned"
    elif defect=="before_close":row.observed_at=(CLOSED-timedelta(seconds=1)).isoformat()
    elif defect=="missing_timestamp":row.observed_at=None
    assert point_state(r,DAY)==status

def test_extra_confirmation_work_is_bounded_and_stops_after_confirmation():
    network=load_network_assets()
    keys=["srg",*(b.point_direction for b in verified_bindings(network))]
    older=NOW-timedelta(hours=4)
    saved={"attempts":{k:{str(DAY-timedelta(days=i)):[older.isoformat(),True,True]
                for i in range(90)} for k in keys},
           "publication_attempts":{k:{str(DAY):"review"} for k in keys}}
    work=plan(network,saved,NOW,sources=("srg","network"))
    assert len(work)==4 and all(a==b==DAY and refresh for _,_,_,a,b,refresh in work)
    for _,key,*_ in work:saved["publication_attempts"][key][str(DAY)]="confirmed"
    later=plan(network,saved,NOW,sources=("srg","network"))
    assert len(later)==4 and {w[1] for w in later}.isdisjoint({w[1] for w in work})
    assert not plan(network,saved,NOW-timedelta(hours=2),sources=("srg","network"))
    assert not plan(network,saved,NOW,first=DAY,last=DAY,sources=("srg","network"))

def test_legacy_or_failed_attempt_not_accelerated():
    saved={"attempts":{"srg":{str(DAY):[(NOW-timedelta(hours=4)).isoformat(),False,True]}},
           "publication_attempts":{"srg":{str(DAY):"review"}}}
    assert not priority_keys(saved,NOW,DAY,TTL["srg"])
    saved.pop("publication_attempts")
    assert not priority_keys(saved,NOW,DAY,TTL["srg"])


@pytest.mark.parametrize("state",["provisional","revision_scope_unverified","publication_unverified","record_unverified"])
def test_known_blockers_follow_normal_refresh_not_extra_confirmation(state):
    network=load_network_assets()
    at=NOW-timedelta(hours=4)
    saved={"attempts":{"srg":{str(DAY-timedelta(days=i)):[at.isoformat(),True,True] for i in range(90)}},
           "publication_attempts":{"srg":{str(DAY):state}}}
    assert not priority_keys(saved,NOW,DAY,TTL["srg"])
    assert not plan(network,saved,NOW,sources=("srg",))
    assert plan(network,saved,at+TTL["srg"],sources=("srg",))
    assert plan(network,saved,NOW,first=DAY,last=DAY,force=True,sources=("srg",))
    # Missing observations still receive ordinary recovery priority.
    saved["attempts"]["srg"][str(DAY)]=[at.isoformat(),True,False]
    assert plan(network,saved,NOW,sources=("srg",))


def test_due_coverage_gap_takes_priority_over_optional_confirmation():
    network=load_network_assets()
    keys=["srg",*(b.point_direction for b in verified_bindings(network))]
    at=(NOW-timedelta(hours=4)).isoformat()
    saved={"attempts":{k:{str(DAY-timedelta(days=i)):[at,True,True] for i in range(90)} for k in keys},
           "publication_attempts":{k:{str(DAY):"review"} for k in keys}}
    gap_key=keys[-1]
    gap_day=DAY-timedelta(days=1)
    saved["attempts"][gap_key][str(gap_day)]=[at,True,False]
    work=plan(network,saved,NOW,sources=("srg","network"))
    assert len(work)==1 and work[0][1]==gap_key and work[0][3:5]==(gap_day,gap_day)
    saved["attempts"][gap_key][str(gap_day)]=[at,True,True]
    assert len(plan(network,saved,NOW,sources=("srg","network")))==4
