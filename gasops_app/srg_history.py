"""Bounded recovery of older SRG monthly observations in the existing ENTSOG lane."""
from datetime import date,timedelta
from calendar import monthrange
from math import isfinite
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


def _retry_at(item,now):
    at=timestamp(item.get("at"))
    if at is None or at>now:return None
    delay=max(PARTIAL_RETRY,retry_delay(item)) if item.get("outcome")=="partial" else retry_delay(item)
    if item.get("outcome") in ("complete","cached_complete"):delay=CACHE_REPAIR_RETRY
    return at+delay


def _due(item,now):
    retry=_retry_at(item,now)
    return retry is None or now>=retry


def _repair_window(first,end):
    return first.day!=1 or end.day!=monthrange(end.year,end.month)[1]


def _slice_id(first,end):
    return f"{first}:{end}"


def _missing_days(month,copies,first,end):
    """Use the same revision/conflict rules as the forecast, not a sum of cells."""
    months=([month] if month is not None else [])+[m for _,_,m in copies]
    days={first+timedelta(days=i) for i in range((end-first).days+1)}
    if not months:return days
    try:bundle=entsog.combine(months,first,end)
    except SourceUnavailable:return days
    observed=set()
    for row in bundle.rows.itertuples(index=False):
        # Bundle's CSV round-trip uses keep_default_na=False: missing
        # totals may be empty strings rather than None or NaN.
        flags=str(row.source_flag).split()
        if "aggregati_incompleti" in flags or "versioni_in_conflitto" in flags:
            continue
        try:
            total=float(row.demand_gwh)
        except (ValueError,TypeError,OverflowError):
            continue
        if isfinite(total) and total>=0:
            observed.add(date.fromisoformat(str(row.period)[:10]))
    return days-observed


def _readiness_gaps(observed):
    """Prioritize the remaining annual gate, without changing its thresholds.

    Activate only after a recent seasonal cycle is already represented;
    the initial cold backfill keeps its normal recent-first/fair ordering.
    These are coverage indicators, never fabricated demand observations.
    """
    if not observed:return None
    import pandas as pd
    from .operational_demand_forecast import _annual_evidence,_annual_ready,ANNUAL_MIN_DAYS
    last=max(observed)
    first=max(min(observed),last-timedelta(days=ANNUAL_MIN_DAYS-1))
    coverage=pd.Series(1.,index=pd.to_datetime(sorted(observed))).reindex(pd.date_range(first,last))
    if len(coverage)<ANNUAL_MIN_DAYS or not _annual_ready(coverage,historical=True):return None
    evidence=_annual_evidence(coverage)
    return None if evidence['ready'] else evidence


def plan(store,saved,now,*,diagnostics=None):
    """Optionally explain the same read-only plan; no additional provider calls."""
    waiting=[]
    if diagnostics is not None:
        diagnostics.update(state="no_missing_closed_months",next_eligible_at=None,windows=[])
    if provider_paused(saved,"entsog",now):
        from .event_recovery import provider_retry_at
        if diagnostics is not None:
            diagnostics.update(state="provider_pause",next_eligible_at=provider_retry_at(saved,"entsog").isoformat())
        return ()
    previous=timestamp(saved.get("srg_history_last_batch"))
    if previous is not None and previous<=now<previous+INTERVAL:
        if diagnostics is not None:
            diagnostics.update(state="batch_cooldown",next_eligible_at=(previous+INTERVAL).isoformat())
        return ()
    last=closed_gas_day(now)
    cutoff=last-timedelta(days=729)
    history_first=last-timedelta(days=entsog.FORECAST_DAYS-1)
    fresh={0:[],1:[]}
    retries={0:[],1:[]}
    slice_attempts=saved.get("srg_history_slice_attempts",{})
    recent=entsog.cached_ranges(store,last-timedelta(days=89),last,now,stratified=True)
    observed=set()
    for first,end in entsog.month_windows(last,entsog.FORECAST_MONTHS):
        # The 37-month scan is only a ceiling; never query months wholly
        # outside the exact daily horizon used by the forecast.
        if end<history_first:break
        closed_month=end.day==monthrange(end.year,end.month)[1]
        cached=entsog.cached_month(store,first,end,now)
        expected=((end-first).days+1)*len(entsog.FIELDS)
        item=saved.get("srg_history_attempts",{}).get(str(first),{})
        copies=entsog.cached_history_slices(store,first,end,now)
        overlapping=[copy for copy in recent if copy[0]<=end and copy[1]>=first]
        if cached is not None and cached.valid_slots==expected and not copies and not overlapping:
            observed.update(first+timedelta(days=i) for i in range((end-first).days+1))
            continue
        missing={day for day in _missing_days(cached,[*copies,*overlapping],first,end) if day>=history_first}
        observed.update(first+timedelta(days=i) for i in range((end-first).days+1)
                        if first+timedelta(days=i) not in missing)
        if not closed_month:continue  # current month is maintained by ordinary recovery
        if not missing:continue
        tier=0 if end>=cutoff else 1
        windows=tuple(entsog.history_slices(first,end))
        repair=(bool(copies) or any(_slice_id(a,b) in slice_attempts for a,b in windows)
                or item.get("outcome")=="failed" and (_transient_month_failure(item)
                    or item.get("http_status") in (503,504)))
        if repair:
            # A shorter request can replace an unavailable month after
            # the explicit embargo. Within a slice, keep ordinary backoff.
            first_retry=_retry_at(item,now)
            delay=item.get("retry_after_seconds")
            if first_retry is not None and item.get("http_status")==503 and type(delay) is int and delay>=0:
                first_retry=timestamp(item["at"])+timedelta(seconds=max(1,delay))
            due=[]
            for a,b in windows:
                if not any(a<=d<=b for d in missing):continue
                old=slice_attempts.get(_slice_id(a,b),{})
                retry=max(first_retry or now,_retry_at(old,now) or now)
                if retry<=now:
                    at=timestamp(old.get("at"))
                    due.append((at is not None,at or now,a,b))
                else:waiting.append(retry)
            if due:
                _,_,a,b=min(due)
                at=timestamp(item.get("at"))
                retries[tier].append((at or now,first,a,b))
        elif _due(item,now):
            if item.get("outcome")=="failed":
                retries[tier].append((timestamp(item.get("at")) or now,first,first,end))
            else:fresh[tier].append((first,end))
        else:
            waiting.append(_retry_at(item,now))
    # Recent biennial gaps precede older archive repair. Keep the existing
    # fair retry slot inside each priority tier, with one repair per month.
    readiness=_readiness_gaps(observed)
    deficits={m['month']:m['missing_days'] for m in readiness['months']} if readiness else {}
    def gain(window):
        if not readiness:return 0
        a,b=window
        left,right=date.fromisoformat(readiness['first']),date.fromisoformat(readiness['last'])
        return min(deficits.get(a.month,0),sum(
            left<=a+timedelta(days=i)<=right and a+timedelta(days=i) not in observed
            for i in range((b-a).days+1)))
    selected=[]
    for tier in (0,1):
        remaining=BATCH-len(selected)
        if remaining<=0:break
        retry_work=[(a,b) for _,_,a,b in sorted(retries[tier])]
        # A failed noncritical month must not repeatedly precede January/
        # February/etc. when those gaps alone block the existing annual gate.
        critical=sorted((w for w in [*fresh[tier],*retry_work] if gain(w)),key=lambda w:-gain(w))
        selected+=critical[:remaining]
        remaining=BATCH-len(selected)
        if remaining<=0:break
        retry_work=[w for w in retry_work if w not in critical]
        fresh_work=[w for w in fresh[tier] if w not in critical][:remaining-1 if retry_work else remaining]
        retry_work=retry_work[:remaining-len(fresh_work)]
        # Keep the same selected windows and tier priorities, but execute the
        # reserved retry immediately after the first fresh probe. A two-error
        # transient stop otherwise repeatedly prevents the last slot running.
        selected+=fresh_work[:1]+retry_work[:1]+fresh_work[1:]+retry_work[1:]
    if diagnostics is not None:
        if readiness:diagnostics['readiness_priority']=readiness
        diagnostics.update(state="eligible" if selected else "retry_backoff" if waiting else "no_missing_closed_months",
            next_eligible_at=now.isoformat() if selected else min(waiting).isoformat() if waiting else None,
            windows=[{"first":str(a),"last":str(b),"mode":"slice" if _repair_window(a,b) else "month"} for a,b in selected])
    return tuple(selected)


def _transient_month_failure(row):
    """Only observed timeout / gateway failure types permit a bounded probe.

    This is not a classification as month-local: the upstream may be down.
    Retry-After and rate-limit handling always precede this decision.
    """
    return ((row.get("reason_code")=="timeout" and row.get("http_status") is None)
            or (row.get("reason_code")=="http_error" and row.get("http_status")==502))


def recover(store,work,*,clock=utc_now,pause=sleep):
    from .operational_acquisition import checkpoint,journal
    if not work:return
    now=clock()
    saved=journal(store)
    if provider_paused(saved,"entsog",now):return
    work=tuple(work)[:BATCH]
    batch={"state":"running","started_at":now.isoformat(),"planned":len(work),"attempted":0,
           "planned_months":[str(first.replace(day=1)) for first,_ in work],
           "planned_windows":[{"first":str(first),"last":str(last),"mode":"slice" if _repair_window(first,last) else "month"} for first,last in work],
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
            loader=entsog.load_history_slice if _repair_window(first,end) else entsog.load_history_month
            month=loader(store,first,end,now=now,refresh=True)
            row.update(valid_cells=month.valid_slots,expected_cells=expected,
                       acquired=month.retrieved_at.isoformat(),
                       outcome="failed" if month.failed else "complete" if month.valid_slots==expected else "partial")
            if month.failed:row.update(refresh_diagnostic_fields(vars(month)))
        except (SourceUnavailable,ValueError,OSError) as exc:
            row.update(acquisition_diagnostic_fields(exc))
        at=clock()
        section="srg_history_slice_attempts" if _repair_window(first,end) else "srg_history_attempts"
        key=_slice_id(first,end) if _repair_window(first,end) else str(first)
        old=saved.get(section,{}).get(key,{})
        row.update(at=at.isoformat(),failure_streak=min(8,old.get("failure_streak",0)+1) if row["outcome"]=="failed" else 0)
        attempts=dict(saved.get(section,{}))
        attempts[key]=row
        bound=entsog.FORECAST_MONTHS*(5 if _repair_window(first,end) else 1)
        attempts=dict(sorted(attempts.items())[-bound:])
        batch["attempted"]+=1
        batch[row["outcome"]]+=1
        transient=row["outcome"]=="failed" and _transient_month_failure(row)
        if transient:batch["transient_failures"]+=1
        checkpoint(store,at.isoformat(),replace={section:attempts,"srg_history_batch":dict(batch)},tally=("entsog",row["outcome"]=="failed"))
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
