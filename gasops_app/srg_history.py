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
CACHE_REPAIR_RETRY=timedelta(minutes=15)
MAX_TRANSIENT_FAILURES=2
TRANSIENT_PROBE_PAUSE=5.
# Only explicitly scoped data failures permit advancing to a different month.
MONTH_LOCAL_FAILURES=frozenset(("no_observation","pagination_incomplete","conflicting_records"))


def plan(store,saved,now):
    if provider_paused(saved,"entsog",now):return ()
    previous=timestamp(saved.get("srg_history_last_batch"))
    if previous is not None and previous<=now<previous+INTERVAL:return ()
    last=closed_gas_day(now)
    fresh=[]
    retries=[]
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
            # A journal success is not a cache entry. If the cache lost
            # coverage, repair it sooner than the ordinary successful TTL.
            if item.get("outcome") in ("complete","cached_complete"):
                delay=CACHE_REPAIR_RETRY
            if now-at<delay:continue
        if item.get("outcome")=="failed":
            retries.append((at if at is not None and at<=now else None,first,end))
        else:
            fresh.append((first,end))
    # Do not let a repeatedly failing recent month monopolize the front of
    # every batch. Keep one slot for an eligible retry when possible, using
    # oldest-attempt-first ordering to avoid indefinitely deferring a gap.
    retries.sort(key=lambda r:(r[0] is not None,r[0] or now,-r[1].toordinal()))
    retry_work=[(first,end) for _,first,end in retries]
    fresh_limit=BATCH-1 if retry_work else BATCH
    selected=fresh[:fresh_limit]
    selected+=retry_work[:BATCH-len(selected)]
    return tuple(selected)


def _transient_month_failure(row):
    """Only observed timeout / gateway failure types permit a bounded probe.

    This is not a classification as month-local: the upstream may be down.
    Retry-After and rate-limit handling always precede this decision.
    """
    return ((row["reason_code"]=="timeout" and row["http_status"] is None)
            or (row["reason_code"]=="http_error" and row["http_status"]==502))


def recover(store,work,*,clock=utc_now,pause=sleep):
    from .operational_acquisition import checkpoint,journal
    if not work:return
    now=clock()
    saved=journal(store)
    if provider_paused(saved,"entsog",now):return
    work=tuple(work)[:BATCH]
    batch={"state":"running","started_at":now.isoformat(),"planned":len(work),"attempted":0,
           "planned_months":[str(first) for first,_ in work],
           "complete":0,"partial":0,"failed":0,"transient_failures":0,"stop_reason":"interrupted"}
    checkpoint(store,now.isoformat(),replace={"srg_history_last_batch":now.isoformat(),"srg_history_batch":batch})
    try:
        batch["stop_reason"]=_recover_batch(store,work,batch,clock=clock,pause=pause)
    finally:
        end=clock()
        checkpoint(store,end.isoformat(),replace={"srg_history_batch":{**batch,"state":"finished","finished_at":end.isoformat()}})


def _recover_batch(store,work,batch,*,clock,pause):
    from .operational_acquisition import checkpoint,journal
    for first,end in work:
        now=clock()
        saved=journal(store)
        if provider_paused(saved,"entsog",now):return "provider_pause"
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
        batch[row["outcome"]]+=1
        transient=row["outcome"]=="failed" and _transient_month_failure(row)
        if transient:batch["transient_failures"]+=1
        checkpoint(store,at.isoformat(),replace={"srg_history_attempts":attempts,"srg_history_batch":dict(batch)},tally=("entsog",row["outcome"]=="failed"))
        if throttle(store,saved,"entsog",at,row):return "provider_pause"
        if row["outcome"]=="failed":
            if transient:
                # A single different-month probe may distinguish a local
                # expensive query from an upstream failure. Never immediately
                # retry the same month or exceed the original six-call budget.
                if batch["transient_failures"]>=MAX_TRANSIENT_FAILURES:
                    return "transient_failure_budget"
                if batch["attempted"]<batch["planned"]:pause(TRANSIENT_PROBE_PAUSE)
                continue
            # Connection, auth, ambiguous schema and other HTTP failures
            # still stop immediately. Explicit month-local gaps may continue.
            if row["reason_code"] not in MONTH_LOCAL_FAILURES or row["http_status"] not in (None,200):
                return "request_failure"
        pause(.5)
    return "planned_months_attempted"
