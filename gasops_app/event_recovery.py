"""Bounded event recovery using the existing loaders and acquisition journal."""
from datetime import timedelta
import sqlite3
from time import monotonic,sleep

from .data import ROME
from .gas_calendar import closed_gas_day,gas_day_bounds
from .freshness import timestamp
from .italian_network import verified_bindings
from .italian_network_events import load_interruptions, interruption_record_issue
from .operational_sources import load_iip
from .public_data import SourceUnavailable,acquisition_diagnostic_fields,refresh_diagnostic_fields
from .models import utc_now

MAX_POINTS=4
PIOMBINO="IT-TSO-0001LNG-00069entry"
HISTORY_DAYS=90
HISTORY_EDITIONS=14
RETRY=timedelta(minutes=15)
MANUAL=timedelta(minutes=1)
PROVIDER_PAUSE=timedelta(minutes=30)
FAILURES=(SourceUnavailable,ValueError,OSError,sqlite3.Error,TypeError,KeyError)


def provider_retry_at(saved,family):
    explicit=timestamp(saved.get("provider_retry_at",{}).get(family))
    at=timestamp(saved.get("provider_throttle",{}).get(family))
    return explicit or (at+PROVIDER_PAUSE if at is not None else None)


def provider_paused(saved,family,now):
    attempted=timestamp(saved.get("provider_throttle",{}).get(family))
    until=provider_retry_at(saved,family)
    return attempted is not None and until is not None and attempted<=now<until


def throttle(store,saved,family,now,fields):
    """Persist the provider embargo without blocking the other lanes."""
    delay=fields.get("retry_after_seconds")
    if fields.get("reason_code")!="rate_limit" and delay is None:return False
    minimum=timedelta(seconds=1) if family=="entsog" and fields.get("http_status")==503 and delay is not None else PROVIDER_PAUSE
    until=max(now+max(minimum,timedelta(seconds=delay or 0)),provider_retry_at(saved,family) or now)
    at=now.isoformat()
    saved.setdefault("provider_throttle",{})[family]=at
    saved.setdefault("provider_retry_at",{})[family]=until.isoformat()
    from .operational_acquisition import checkpoint
    evidence={"at":at,"reason_code":fields.get("reason_code"),
              "http_status":fields.get("http_status"),"retry_after_seconds":delay}
    saved.setdefault("provider_throttle_evidence",{})[family]=evidence
    checkpoint(store,at,provider_throttle={family:at},provider_retry_at={family:until.isoformat()},
               provider_throttle_evidence={family:evidence})
    return True


def retry_delay(item,*,force=False,ttl=timedelta(hours=12)):
    if item.get("outcome") in ("complete","cached_complete"):
        return MANUAL if force else ttl
    code=item.get("reason_code")
    if item.get("http_status") in (400,401,403,404,405,410,422) or code=="access_denied":
        return timedelta(hours=6)
    if code=="rate_limit":return PROVIDER_PAUSE
    if isinstance(code,str) and code.startswith(("schema_","pagination_","period_","scope_")):
        return timedelta(hours=1)
    streak=item.get("failure_streak",1)
    streak=streak if type(streak) is int and 1<=streak<=8 else 1
    if code in ("timeout","connection") or item.get("http_status") in (500,502,503,504):
        return min(timedelta(hours=2),RETRY*2**(streak-1))
    return RETRY


def _attempt(saved,key,day):
    item=saved.get("event_history",{}).get(str(day),{}).get(key)
    return item if item is not None else saved.get("event_attempts",{}).get(key,{})


POINT_REASONS={
    "complete":"Copia completa e recente",
    "missing":"Nessuna copia valida per il giorno gas",
    "refresh_failed":"Ultimo aggiornamento non riuscito",
    "stale":"Copia oltre la soglia di freschezza",
    "partial":"Risposta parziale o in conflitto",
    "quantity_missing":"Quantità di interruzione non disponibile",
    "record_invalid":"Identità, periodo o quantità del record non verificati",
    "record_chronology":"Cronologia del record non verificata",
    "copy_conflict":"Copie contemporanee in conflitto",
}


def point_diagnostics(network,saved,day,now,copies,*,ttl=timedelta(hours=12)):
    """Read-only classification of exact-day evidence, not national coverage."""
    start,stop=gas_day_bounds(day)
    rows=[]
    for b in sorted(verified_bindings(network),key=lambda b:b.point_direction):
        point=b.point_direction
        key="interruptions:"+point
        attempt=scoped_attempt(saved,key,day,now)
        item=copies.get(point)
        at=timestamp(item.get("acquired")) if item else None
        if at is None or at>now or not item["first"]<=day<=item["last"]:
            item=None;at=None
        unknown=0;invalid=0;reasons=[];eligible=[]
        if item is None:
            reasons.append("missing")
            if attempt and attempt["outcome"]=="failed":reasons.append("refresh_failed")
        else:
            if item.get("failed") or failed_after(saved,key,day,at,now):
                reasons.append("refresh_failed")
            if now-at>ttl:reasons.append("stale")
            if item.get("partial") is not False:reasons.append("partial")
            if item.get("copy_conflict"):reasons.append("copy_conflict")
            for r in item["records"]:
                a,z=timestamp(r.get("period_from")),timestamp(r.get("period_to"))
                if a is not None and z is not None and a<z and (a>=stop or z<=start):
                    continue
                issue=interruption_record_issue(r,b,at,now)
                if issue:
                    if issue=="quantity_missing":unknown+=1
                    else:invalid+=1
                    if issue not in reasons:reasons.append(issue)
                else:eligible.append(r)
            if item.get("copy_conflict"):eligible=[]
        state=("missing" if item is None else "stale" if any(r in reasons for r in ("refresh_failed","stale"))
               else "partial" if reasons else "complete")
        retry=timestamp(attempt["next_retry_at"]) if attempt else None
        if attempt and attempt["outcome"] in ("complete","cached_complete") and state!="complete":
            # A journal success is not a cache entry. Allow repair after the
            # normal partial-response interval, not a full successful TTL.
            retry=timestamp(attempt["at"])+RETRY
        if provider_paused(saved,"entsog",now):
            pause_until=provider_retry_at(saved,"entsog")
            retry=max(retry,pause_until) if retry else pause_until
        rows.append({"point_direction":point,"label":b.expected_label,"direction":b.direction,
                     "state":state,"reasons":reasons,"diagnosis":" · ".join(POINT_REASONS[r] for r in reasons) or POINT_REASONS["complete"],
                     "acquired":at.isoformat() if at else None,"unknown_quantities":unknown,
                     "invalid_records":invalid,"qualified_positive_records":sum(r["value"]>0 for r in eligible),
                     "response_evidence":("unverified" if state!="complete" else
                         "positive_records" if any(r["value"]>0 for r in eligible) else "no_positive_records_returned"),
                     "attempt":attempt,"attempt_status":attempt["outcome"] if attempt else "not_recorded",
                     "next_retry_at":retry.isoformat() if retry else None})
    return rows


def plan(network,saved,now,*,api_key=None,force=False,day=None,copies=None,include_current_iip=False,max_points=MAX_POINTS):
    """Recover one selected closed day; never crawl historical ranges."""
    if network is None:return ()
    closed=closed_gas_day(now)
    day=day or closed
    if not closed-timedelta(days=HISTORY_DAYS-1)<=day<=closed:return ()
    today=now.astimezone(ROME).date()
    def due(key,period,ttl):
        old=_attempt(saved,key,period)
        at=timestamp(old.get("at"))
        if old.get("period")!=str(period) or at is None or at>now:return True
        wait=retry_delay(old,force=force,ttl=ttl)
        return now-at>=wait
    tasks=[]
    # The current active IIP query remains a separate prospective edition.
    # An automatic overview fallback must not stop retaining current editions.
    if (day==closed or include_current_iip) and api_key and not provider_paused(saved,"gie",now) and due("iip",today,timedelta(hours=2)):
        tasks.append(("iip",None,today))
    diagnostics={r["point_direction"]:r for r in point_diagnostics(network,saved,day,now,copies)} if copies is not None else {}
    def point_due(b):
        row=diagnostics.get(b.point_direction)
        if row is None:return due("interruptions:"+b.point_direction,day,timedelta(hours=12))
        if row["state"]=="complete":
            return force and due("interruptions:"+b.point_direction,day,timedelta(hours=12)) and now-timestamp(row["acquired"])>=MANUAL
        retry=timestamp(row["next_retry_at"])
        return retry is None or now>=retry
    points=[] if provider_paused(saved,"entsog",now) else [b for b in verified_bindings(network) if point_due(b)]
    def priority(b):
        old=_attempt(saved,"interruptions:"+b.point_direction,day)
        at=timestamp(old.get("at")) if old.get("period")==str(day) else None
        row=diagnostics.get(b.point_direction)
        rank={"missing":0,"partial":1,"stale":2,"complete":3}.get(row["state"],0) if row else 0
        return (rank,at is not None,at or now,b.point_direction)
    tasks.extend(("interruptions:"+b.point_direction,b,day) for b in sorted(points,key=priority)[:max_points])
    return tuple(tasks)


def execute(store,tasks,saved,*,api_key=None,clock=utc_now,verify=None,pause=.4):
    """Persist only scoped safe diagnostics; raw results remain in loader cache."""
    from .operational_acquisition import checkpoint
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
        covering=False
        try:
            if binding is not None and verify is not None and not verify(binding):
                raise ValueError("Associazione ENTSOG non verificata")
            old=_attempt(saved,key,day)
            recovery=old.get("period")==str(day) and old.get("outcome")=="failed" and old.get("reason_code")=="timeout"
            # A 404 is not a verified empty response. After the ordinary
            # six-hour cooldown, try one covering two-day window for Piombino.
            # Alternate exact and covering requests on subsequent failures.
            covering=(binding is not None and binding.point_direction==PIOMBINO
                      and old.get("period")==str(day) and old.get("outcome")=="failed"
                      and old.get("http_status")==404 and old.get("request_mode")!="covering"
                      and day>closed_gas_day(clock())-timedelta(days=HISTORY_DAYS-1))
            result=(load_iip(store,api_key,now=clock(),refresh=True) if binding is None else
                    load_interruptions(store,binding,day-timedelta(days=1) if covering else day,day,
                                       refresh=True,recovery=recovery))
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
                    start,stop=gas_day_bounds(day)
                    relevant=[r for r in records if r.get("period_from") is None or r.get("period_to") is None
                              or r["period_from"]<stop and r["period_to"]>start]
                    complete=complete and all(r.get("value") is not None for r in relevant)
                    # Exact and covering windows require the same record-level evidence.
                    complete=complete and all(not interruption_record_issue(r,binding,result["acquired"],clock()) for r in relevant)
                outcome=("cached_complete" if result.get("cached") else "complete") if complete else "partial"
        except FAILURES as error:
            fields=acquisition_diagnostic_fields(error)
        finished=clock()
        at=finished.isoformat()
        if throttle(store,saved,family,finished,fields):
            throttled.add(family)
        old=_attempt(saved,key,day)
        previous=old.get("failure_streak",0)
        previous=previous if type(previous) is int and 0<=previous<=8 else 0
        streak=min(8,previous+1) if outcome=="failed" and old.get("period")==str(day) and old.get("outcome")=="failed" and old.get("reason_code")==fields["reason_code"] and old.get("http_status")==fields["http_status"] else int(outcome=="failed")
        record={"period":str(day),"at":at,"outcome":outcome,"acquired":acquired,"received_records":count,"failure_streak":streak,"request_mode":"covering" if covering else "exact",**fields}
        if binding is None:
            attempts[key]=record
        else:
            history=saved.setdefault("event_history",{})
            # Preserve the legacy current-day record when moving to another day.
            prior=attempts.get(key,{})
            if prior.get("period"):
                history.setdefault(prior["period"],{}).setdefault(key,prior)
            history.setdefault(str(day),{})[key]=record
            if day==closed_gas_day(clock()):
                attempts[key]=record
            # Bound retention by most recently attempted editions, not date alone.
            ranked=sorted(history,key=lambda d:max(v.get("at","") for v in history[d].values()))
            for expired in ranked[:-HISTORY_EDITIONS]:
                history.pop(expired,None)
        checkpoint(store,at,replace={"event_history":history} if binding is not None else {},
                   event_attempts={key:attempts[key]} if key in attempts else {},tally=(family,outcome=="failed"))
    return throttled


def scoped_attempt(saved,key,period,now):
    item=_attempt(saved,key,period)
    at=timestamp(item.get("at"))
    if item.get("period")!=str(period) or at is None or at>now:return None
    from .public_data import DIAGNOSTIC_CODES,safe_http_status
    code=item.get("reason_code")
    outcome=item.get("outcome")
    family="entsog" if key.startswith("interruptions:") else "gie"
    next_at=at+retry_delay(item,ttl=timedelta(hours=12 if family=="entsog" else 2))
    if provider_paused(saved,family,now):
        next_at=max(next_at,provider_retry_at(saved,family))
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
    bindings={f"italian-map-interruptions-v1:{b.point_direction}:{day}:{day}":(b,day) for b in verified_bindings(network)}
    for b in verified_bindings(network):
        if b.point_direction==PIOMBINO:
            first=day-timedelta(days=1)
            bindings[f"italian-map-interruptions-v1:{b.point_direction}:{first}:{day}"]=(b,first)
    try:
        cached=store.cached_exact_batch(bindings,max_bytes=4_000_000,per_entry=2_000_000)
    except FAILURES:return []
    for key,(binding,first) in bindings.items():
        try:
            raw=cached.get(key)
            if not raw:continue
            at=timestamp(raw[0])
            if at is None or at>now:continue
            results.append(parse_interruptions(raw[1],at,binding,first,day,cached=True))
        except FAILURES:continue
    return results
