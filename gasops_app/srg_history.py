"""Bounded recovery of older SRG monthly observations in the existing ENTSOG lane."""
from datetime import timedelta
from calendar import monthrange
from time import sleep
from . import entsog
from .freshness import timestamp
from .gas_calendar import closed_gas_day
from .models import utc_now
from .public_data import SourceUnavailable,acquisition_diagnostic_fields,refresh_diagnostic_fields
from .event_recovery import provider_paused,throttle,retry_delay

BATCH=6
INTERVAL=timedelta(minutes=2)
PARTIAL_RETRY=timedelta(days=1)


def plan(store,saved,now):
    if provider_paused(saved,"entsog",now):return ()
    previous=timestamp(saved.get("srg_history_last_batch"))
    if previous is not None and previous<=now<previous+INTERVAL:return ()
    last=closed_gas_day(now)
    work=[]
    # Only closed civil months; current operational windows are maintained
    # by the normal scheduler. No new queries for other ENTSOG point types.
    for first,end in entsog.month_windows(last,entsog.FORECAST_MONTHS):
        if end.day!=monthrange(end.year,end.month)[1]:continue
        cached=entsog.cached_month(store,first,end,now)
        expected=(end-first).days*len(entsog.FIELDS)+len(entsog.FIELDS)
        if cached is not None and cached.valid_slots==expected:continue
        item=saved.get("srg_history_attempts",{}).get(str(first),{})
        at=timestamp(item.get("at"))
        if at is not None and at<=now:
            delay=max(PARTIAL_RETRY,retry_delay(item)) if item.get("outcome")=="partial" else retry_delay(item)
            # If a once-complete cache was evicted, permit a later recovery.
            if now-at<delay:continue
        work.append((first,end))
        if len(work)>=BATCH:break
    return tuple(work)


def recover(store,work,*,clock=utc_now,pause=sleep):
    from .operational_acquisition import checkpoint,journal
    if not work:return
    now=clock()
    saved=journal(store)
    if provider_paused(saved,"entsog",now):return
    work=tuple(work)[:BATCH]
    batch={"state":"running","started_at":now.isoformat(),"planned":len(work),"attempted":0}
    checkpoint(store,now.isoformat(),replace={"srg_history_last_batch":now.isoformat(),"srg_history_batch":batch})
    try:
        _recover_batch(store,work,batch,clock=clock,pause=pause)
    finally:
        end=clock()
        checkpoint(store,end.isoformat(),replace={"srg_history_batch":{**batch,"state":"finished","finished_at":end.isoformat()}})


def _recover_batch(store,work,batch,*,clock,pause):
    from .operational_acquisition import checkpoint,journal
    for first,end in work:
        now=clock()
        saved=journal(store)
        if provider_paused(saved,"entsog",now):break
        row={"first":str(first),"last":str(end),"outcome":"failed","reason_code":None,"http_status":None}
        expected=((end-first).days+1)*len(entsog.FIELDS)
        try:
            month=entsog.load_history_month(store,first,end,now=now,refresh=True)
            row.update(valid_cells=month.valid_slots,expected_cells=expected,
                       acquired=month.retrieved_at.isoformat(),
                       outcome="failed" if month.failed else "complete" if month.valid_slots==expected else "partial")
            if month.failed:row.update(refresh_diagnostic_fields(vars(month)))
        except (SourceUnavailable,ValueError,OSError) as exc:
            row.update(acquisition_diagnostic_fields(exc))
        at=clock()
        old=saved.get("srg_history_attempts",{}).get(str(first),{})
        row.update(at=at.isoformat(),failure_streak=min(8,old.get("failure_streak",0)+1) if row["outcome"]=="failed" else 0)
        attempts=dict(saved.get("srg_history_attempts",{}))
        attempts[str(first)]=row
        attempts=dict(sorted(attempts.items())[-entsog.FORECAST_MONTHS:])
        batch["attempted"]+=1
        checkpoint(store,at.isoformat(),replace={"srg_history_attempts":attempts,"srg_history_batch":dict(batch)},tally=("entsog",row["outcome"]=="failed"))
        if throttle(store,saved,"entsog",at,row):break
        if row["outcome"]=="failed":break
        pause(.5)
