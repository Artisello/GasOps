"""Conservative acquisition diagnostics; never promote the operational balance.

A successful numeric observation is not necessarily a confirmed publication.
This module is used by the existing bounded acquisition planner only.
"""
from datetime import timedelta

from .entsog import FIELDS
from .entsog_publication import classify
from .gas_calendar import gas_day_bounds
from .freshness import timestamp


def _chronology(day,acquired,published):
    acquired,published=timestamp(acquired),timestamp(published)
    if acquired is None or published is None:return False
    closed=gas_day_bounds(day)[1]
    return closed<=published<=acquired


def sector_state(result,day):
    keys=[(day,field) for field in FIELDS]
    if any(result.values.get(k) is None for k in keys):return "missing"
    if result.failed:return "refresh_failed"
    if getattr(result,"metadata_warning",False):return "revision_scope_unverified"
    states={result.publications.get(k,"missing") for k in keys}
    if states=={"provisional"} or states=={"confirmed","provisional"}:return "provisional"
    if states!={"confirmed"}:return "publication_unverified"
    if not all(_chronology(day,result.retrieved_at,result.revisions.get(k)) for k in keys):
        return "chronology_unverified"
    return "confirmed"


def point_state(result,day):
    rows=[r for r in result.records if r.gas_day==day and r.indicator=="Physical Flow"]
    if not rows or all(r.value is None for r in rows):return "missing"
    if result.failed:return "refresh_failed"
    if len(rows)!=1 or result.partial:return "revision_scope_unverified"
    row=rows[0]
    if row.quality_status!="valid" or row.value is None:return "record_unverified"
    state=classify(row.indicator,row.publication_status)
    if state=="provisional":return "provisional"
    if state!="confirmed":return "publication_unverified"
    if not _chronology(day,row.retrieved_at,timestamp(row.observed_at)):
        return "chronology_unverified"
    return "confirmed"


# The live provider returned identical pages with changing totals and still
# provisional flows after two weeks. Do not accelerate known publication or
# revision blockers. Legacy review states keep their previous behavior until
# refreshed; chronology issues may benefit from one new publication.
# Normal 12-hour polling and provider cooldowns still apply.
CONFIRMATION_RETRY=timedelta(hours=3)
MAX_EXTRA_TASKS=4
REVIEW_STATES=frozenset(("review","chronology_unverified"))


def priority_keys(saved,now,closed,cutoff):
    """Choose at most four distinct keys for the most recently closed day.

    Older unresolved days follow ordinary tail refresh; legacy journals do
    not magically imply confirmation. Fair ordering by oldest attempt.
    """
    day=closed.isoformat()
    eligible=[]
    for key,states in saved.get("publication_attempts",{}).items():
        if states.get(day) not in REVIEW_STATES:continue
        attempt=saved.get("attempts",{}).get(key,{}).get(day)
        if not attempt or len(attempt)<3 or not attempt[1] or not attempt[2]:continue
        at=timestamp(attempt[0])
        if at is not None and CONFIRMATION_RETRY<=now-at<cutoff:
            eligible.append((at,key))
    return frozenset(key for _,key in sorted(eligible)[:MAX_EXTRA_TASKS])
