"""Bounded event recovery using the existing loaders and acquisition journal."""
from datetime import timedelta
import json
import sqlite3
from time import monotonic,sleep

from .data import ROME
from .gas_calendar import closed_gas_day
from .freshness import timestamp
from .italian_network import verified_bindings
from .italian_network_events import load_interruptions
from .operational_sources import load_iip
from .public_data import SourceUnavailable,acquisition_diagnostic_fields,refresh_diagnostic_fields
from .models import utc_now

MAX_POINTS=4
RETRY=timedelta(minutes=15)
MANUAL=timedelta(minutes=1)
PROVIDER_PAUSE=timedelta(minutes=30)
FAILURES=(SourceUnavailable,ValueError,OSError,sqlite3.Error,TypeError,KeyError)


def provider_paused(saved,family,now):
    at=timestamp(saved.get("provider_throttle",{}).get(family))
    return at is not None and timedelta(0)<=now-at<PROVIDER_PAUSE


def retry_delay(item,*,force=False,ttl=timedelta(hours=12)):
    if item.get("outcome") in ("complete","cached_complete"):
        return MANUAL if force else ttl
    code=item.get("reason_code")
    if item.get("http_status") in (400,401,403,404,405,410,422) or code=="access_denied":
        return timedelta(hours=6)
    if code=="rate_limit":return PROVIDER_PAUSE
    streak=item.get("failure_streak",1)
    streak=streak if type(streak) is int and 1<=streak<=8 else 1
    if code in ("timeout","connection") or item.get("http_status") in (500,502,503,504):
        return min(timedelta(hours=2),RETRY*2**(streak-1))
    return RETRY


def plan(network,saved,now,*,api_key=None,force=False):
    """No historical backfill; unqueried points precede retries."""
    if network is None:return ()
    day=closed_gas_day(now)
    today=now.astimezone(ROME).date()
    attempts=saved.get("event_attempts",{})
    def due(key,period,ttl):
        old=attempts.get(key,{})
        at=timestamp(old.get("at"))
        if old.get("period")!=str(period) or at is None or at>now:return True
        wait=retry_delay(old,force=force,ttl=ttl) if key.startswith("interruptions:") else MANUAL if force else ttl if old.get("outcome") in ("complete","cached_complete") else RETRY
        return now-at>=wait
    tasks=[]
    if api_key and not provider_paused(saved,"gie",now) and due("iip",today,timedelta(hours=2)):
        tasks.append(("iip",None,today))
    points=[] if provider_paused(saved,"entsog",now) else [b for b in verified_bindings(network) if due("interruptions:"+b.point_direction,day,timedelta(hours=12))]
    def priority(b):
        old=attempts.get("interruptions:"+b.point_direction,{})
        at=timestamp(old.get("at")) if old.get("period")==str(day) else None
        return (at is not None,at or now,b.point_direction)
    tasks.extend(("interruptions:"+b.point_direction,b,day) for b in sorted(points,key=priority)[:MAX_POINTS])
    return tuple(tasks)


def execute(store,tasks,saved,*,api_key=None,clock=utc_now,verify=None,pause=.4):
    """Persist only scoped safe diagnostics; raw results remain in loader cache."""
    from .operational_acquisition import JOURNAL
    attempts=saved.setdefault("event_attempts",{})
    throttled=set();next_request=0.
    for key,binding,day in tasks:
        family="gie" if binding is None else "entsog"
        if family in throttled or provider_paused(saved,family,clock()):continue
        delay=next_request-monotonic()
        if delay>0:sleep(delay)
        next_request=monotonic()+pause
        outcome="failed";fields={"reason_code":None,"http_status":None}
        count=None
        acquired=None
        try:
            if binding is not None and verify is not None and not verify(binding):
                raise ValueError("Associazione ENTSOG non verificata")
            old=attempts.get(key,{})
            recovery=old.get("period")==str(day) and old.get("outcome")=="failed" and old.get("reason_code")=="timeout"
            result=(load_iip(store,api_key,now=clock(),refresh=True) if binding is None else
                    load_interruptions(store,binding,day,day,refresh=True,recovery=recovery))
            acquired=result["acquired"].isoformat()
            if result.get("failed"):
                fields=refresh_diagnostic_fields(result)
            else:
                records=result["messages"] if binding is None else result["records"]
                count=len(records)
                complete=result.get("partial") is False
                if binding is None:
                    complete=complete and result.get("pagination_verified") is True and result.get("reported_total")==count
                else:
                    complete=complete and all(r.get("value") is not None for r in records)
                outcome=("cached_complete" if result.get("cached") else "complete") if complete else "partial"
        except FAILURES as error:
            fields=acquisition_diagnostic_fields(error)
        at=clock().isoformat()
        if fields["reason_code"]=="rate_limit":
            throttled.add(family)
            saved.setdefault("provider_throttle",{})[family]=at
        old=attempts.get(key,{})
        previous=old.get("failure_streak",0)
        previous=previous if type(previous) is int and 0<=previous<=8 else 0
        streak=min(8,previous+1) if outcome=="failed" and old.get("period")==str(day) and old.get("outcome")=="failed" and old.get("reason_code")==fields["reason_code"] and old.get("http_status")==fields["http_status"] else int(outcome=="failed")
        attempts[key]={"period":str(day),"at":at,"outcome":outcome,"acquired":acquired,"received_records":count,"failure_streak":streak,**fields}
        store.cache(JOURNAL,at,json.dumps(saved,separators=(",",":")))
    return throttled


def scoped_attempt(saved,key,period,now):
    item=saved.get("event_attempts",{}).get(key,{})
    at=timestamp(item.get("at"))
    if item.get("period")!=str(period) or at is None or at>now:return None
    from .public_data import DIAGNOSTIC_CODES,safe_http_status
    code=item.get("reason_code")
    outcome=item.get("outcome")
    next_at=at+retry_delay(item) if key.startswith("interruptions:") else None
    if next_at is not None and provider_paused(saved,"entsog",now):
        next_at=max(next_at,timestamp(saved["provider_throttle"]["entsog"])+PROVIDER_PAUSE)
    return {"at":at.isoformat(),"next_retry_at":next_at.isoformat() if next_at else None,"outcome":outcome if outcome in ("failed","partial","complete","cached_complete") else "unknown",
            "reason_code":code if isinstance(code,str) and code in DIAGNOSTIC_CODES else None,
            "http_status":safe_http_status(item.get("http_status"))}


def failed_after(saved,key,period,acquired,now):
    attempt=scoped_attempt(saved,key,period,now)
    return bool(attempt and attempt["outcome"]=="failed" and timestamp(attempt["at"])>=acquired)


def cached_interruptions(store,network,day,now):
    """Dedicated, small budget for exact-day event responses; not displaced by flow history."""
    from .italian_network_events import parse_interruptions
    if store is None:return []
    results=[]
    bindings={f"italian-map-interruptions-v1:{b.point_direction}:{day}:{day}":b for b in verified_bindings(network)}
    try:
        cached=store.cached_exact_batch(bindings,max_bytes=4_000_000,per_entry=2_000_000)
    except FAILURES:return []
    for key,binding in bindings.items():
        try:
            raw=cached.get(key)
            if not raw:continue
            at=timestamp(raw[0])
            if at is None or at>now:continue
            results.append(parse_interruptions(raw[1],at,binding,day,day,cached=True))
        except FAILURES:continue
    return results
