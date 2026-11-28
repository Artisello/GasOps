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
FAILURES=(SourceUnavailable,ValueError,OSError,sqlite3.Error,TypeError,KeyError)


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
        wait=MANUAL if force else ttl if old.get("outcome") in ("complete","cached_complete") else RETRY
        return now-at>=wait
    tasks=[]
    if api_key and due("iip",today,timedelta(hours=2)):
        tasks.append(("iip",None,today))
    points=[b for b in verified_bindings(network) if due("interruptions:"+b.point_direction,day,timedelta(hours=12))]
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
        if family in throttled:continue
        delay=next_request-monotonic()
        if delay>0:sleep(delay)
        next_request=monotonic()+pause
        outcome="failed";fields={"reason_code":None,"http_status":None}
        count=None
        acquired=None
        try:
            if binding is not None and verify is not None and not verify(binding):
                raise ValueError("Associazione ENTSOG non verificata")
            result=(load_iip(store,api_key,now=clock(),refresh=True) if binding is None else
                    load_interruptions(store,binding,day,day,refresh=True))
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
        if fields["reason_code"]=="rate_limit":throttled.add(family)
        at=clock().isoformat()
        attempts[key]={"period":str(day),"at":at,"outcome":outcome,"acquired":acquired,"received_records":count,**fields}
        store.cache(JOURNAL,at,json.dumps(saved,separators=(",",":")))
    return throttled


def scoped_attempt(saved,key,period,now):
    item=saved.get("event_attempts",{}).get(key,{})
    at=timestamp(item.get("at"))
    if item.get("period")!=str(period) or at is None or at>now:return None
    from .public_data import DIAGNOSTIC_CODES,safe_http_status
    code=item.get("reason_code")
    outcome=item.get("outcome")
    return {"at":at.isoformat(),"outcome":outcome if outcome in ("failed","partial","complete","cached_complete") else "unknown",
            "reason_code":code if isinstance(code,str) and code in DIAGNOSTIC_CODES else None,
            "http_status":safe_http_status(item.get("http_status"))}


def failed_after(saved,key,period,acquired,now):
    attempt=scoped_attempt(saved,key,period,now)
    return bool(attempt and attempt["outcome"]=="failed" and timestamp(attempt["at"])>=acquired)


def cached_interruptions(store,network,day,now):
    """Dedicated, small budget for exact-day event responses; not displaced by flow history."""
    from .italian_network_events import parse_interruptions
    if store is None:return []
    results=[];budget=0
    for binding in verified_bindings(network):
        key=f"italian-map-interruptions-v1:{binding.point_direction}:{day}:{day}"
        try:
            meta=store.cached_entries(key,limit=1)
            if not meta or meta[0][0]!=key:continue
            _,_,size=meta[0]
            if size>2_000_000 or budget+size>4_000_000:continue
            raw=store.cached(key)
            if not raw:continue
            at=timestamp(raw[0])
            if at is None or at>now:continue
            budget+=size
            results.append(parse_interruptions(raw[1],at,binding,day,day,cached=True))
        except FAILURES:continue
    return results
