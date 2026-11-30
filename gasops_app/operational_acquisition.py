"""Background acquisition of national gas-day evidence using the existing SQLite cache."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from itertools import groupby
import json
import sqlite3
from threading import Lock
from time import monotonic, sleep

from .entsog import FIELDS, load_range
from .freshness import timestamp
from .gas_calendar import closed_gas_day
from .italian_network import verified_bindings
from .italian_network_sources import load_catalog, load_facility, load_point
from .models import utc_now
from .italian_network_events import load_interruptions
from .operational_sources import load_agsi, load_alsi, load_iip
from .public_data import SourceUnavailable, SourceNoObservation, network_allowed, acquisition_error_code, acquisition_diagnostic_fields, refresh_diagnostic_fields

HISTORY_DAYS = 90
REVISION_DAYS = 7
TTL = {"srg": timedelta(hours=12), "agsi": timedelta(hours=24),
       "alsi": timedelta(hours=24), "network": timedelta(hours=12)}
NAMES = {"srg": "Prelievi SRG", "agsi": "GIE · AGSI+", "alsi": "GIE · ALSI", "network": "ENTSOG · rete"}
FAILURES = (ValueError, SourceUnavailable, OSError, sqlite3.Error)
JOURNAL = "operational-acquisition-v1"
RETRY = timedelta(minutes=15)
MANUAL_LIMIT = timedelta(minutes=1)
AGSI_RECOVERY_DAYS = 7
AGSI_RECOVERY_REQUESTS = 2
AGSI_TRANSIENT = frozenset(("timeout","connection"))


def journal(store):
    saved = store.cached(JOURNAL)
    return json.loads(saved[1]) if saved else {}


def _days(first, last):
    return (first + timedelta(days=i) for i in range((last-first).days+1))


def _windows(requested, size):
    for _, group in groupby(enumerate(requested), lambda pair: pair[1].toordinal()-pair[0]):
        days = [day for _, day in group]
        for stop in range(len(days), 0, -size):
            yield days[max(0,stop-size)], days[stop-1]


def _inventory_recovery(saved,source):
    if source not in ("agsi","alsi"):return {}
    recovery=saved.get(source+"_recovery")
    if recovery is not None:return recovery
    # Honor an ALSI timeout already recorded before this release.
    old=saved.get("connections",{}).get("alsi",{})
    if source=="alsi" and old.get("failed") and old.get("reason_code") in AGSI_TRANSIENT:
        return {"active":True,"window_days":AGSI_RECOVERY_DAYS}
    return {}


def plan(network, saved, now, *, api_key=None, first=None, last=None, force=False, sources=tuple(TTL)):
    """Prefer the newest gas days; refresh only the tail and unacquired dates."""
    closed = closed_gas_day(now)
    automatic = first is None and last is None
    last = min(last or closed, closed)
    first = first or last-timedelta(days=HISTORY_DAYS-1)
    if not 0 <= (last-first).days < HISTORY_DAYS:
        return ()
    cutoff = closed-timedelta(days=REVISION_DAYS-1)
    attempts = saved.get("attempts", {})
    work = []
    from .entsog_confirmation import priority_keys
    confirmation_keys=priority_keys(saved,now,closed,TTL["srg"]) if automatic and not force else frozenset()
    from .event_recovery import provider_paused
    from .agsi_revisions import due as agsi_due,TARGETED
    agsi_days=agsi_due(saved,now,max(first,cutoff),last) if automatic and not force else ()
    for source in sources:
        if provider_paused(saved,"entsog" if source in ("srg","network") else "gie",now):continue
        if source in ("agsi","alsi") and not api_key:
            continue
        targets = {b.point_direction:b for b in verified_bindings(network)} if source=="network" else {source:None}
        for key, binding in targets.items():
            history = attempts.get(key,{})
            source_recovery=_inventory_recovery(saved,source)
            recovering=source_recovery.get("active") is True
            needed = []
            for day in _days(first,last):
                status = history.get(day.isoformat())
                at = timestamp(status[0]) if status else None
                if at is None:
                    needed.append(day)
                    continue
                ok = status[1]
                observed = len(status)<3 or status[2]
                if automatic and not force and source in ("agsi", "alsi") and day == closed and ok and not observed and at <= now:
                    from .publication_refresh import gie_publication_check
                    if now < gie_publication_check(day):
                        continue
                editions=saved.get("agsi_flow_revisions",{}).get(str(day),[]) if source=="agsi" else []
                revision_review=bool(editions and editions[-1]["consistency"] in TARGETED)
                targeted=automatic and not force and revision_review and ok and not recovering and day>=cutoff
                # Retain normal 24-hour revision refresh; only the additional
                # arithmetic-discrepancy retry is limited to exact-day tasks.
                delay = (MANUAL_LIMIT if force else
                         TTL[source] if targeted else
                         RETRY if (not ok or not observed) and (not automatic or day>=cutoff or recovering and not ok) else
                         TTL[source] if day>=cutoff else timedelta(days=1) if not ok else timedelta.max)
                if now-at>=delay or (source in ("srg","network") and day==closed and key in confirmation_keys):
                    needed.append(day)
            if source=="agsi" and not recovering:
                for day in agsi_days:
                    if day not in needed:work.append((source,key,binding,day,day,True))
            if not needed:
                continue
            if automatic and source in ("srg","network"):
                groups = ([d for d in needed if d>=cutoff],[d for d in needed if d<cutoff])
            else:
                groups = (needed,)
            size = HISTORY_DAYS if source in ("agsi","alsi") else 28
            if recovering:
                size=1 if source_recovery.get("window_days")==1 else AGSI_RECOVERY_DAYS
            windows=[(a,b) for group in groups for a,b in _windows(group,size)]
            if recovering:
                windows=sorted(windows,key=lambda w:w[1],reverse=True)[:AGSI_RECOVERY_REQUESTS]
            for a,b in windows:
                work.append((source,key,binding,a,b,force or any(d.isoformat() in history for d in _days(a,b))))
    return tuple(sorted(work,key=lambda item:(-item[4].toordinal(),list(TTL).index(item[0]),item[3])))


def _verified(binding, catalog):
    return sum(r["operatorKey"]==binding.operator_id and r["pointKey"]==binding.external_id
        and r["directionKey"]==binding.direction and r["pointLabel"]==binding.expected_label
        and r["hasData"] is True and r["isInvalid"] is False for r in catalog["rows"]) == 1


def _map_detail(store, network, detail, catalog, api_key, now):
    identifier, direction, first, last = detail
    output = {}
    for binding in verified_bindings(network,identifier):
        if binding.direction == direction and _verified(binding,catalog):
            try:
                output["interruptions"] = {binding.point_direction:load_interruptions(store,binding,first,last,refresh=True)}
            except FAILURES:
                pass
    if api_key:
        facilities = {}
        for binding in network.bindings_for(identifier):
            if binding.provider in ("AGSI+","ALSI") and binding.mapping_confidence=="confirmed":
                try:
                    facilities[(binding.provider,binding.external_id)] = load_facility(store,api_key,binding,first,last,refresh=True)
                except FAILURES:
                    continue
        if facilities:
            output["facilities"] = facilities
        try:
            output["gie_iip"] = {"result":load_iip(store,api_key,now=now),"attempted":now}
        except FAILURES:
            pass
    return output


def inventory_error_code(reason):
    return acquisition_error_code(reason)


def synchronize(store, network, work, now, *, api_key=None, clock=utc_now, pause=.4, detail=None, event_tasks=(), monthly_work=(), monthly_force=False, secondary_work=()):
    """No Streamlit state in the worker. Source loaders own validation and data persistence."""
    if monthly_work:
        from .monthly_recovery import recover
        recover(store,monthly_work,force=monthly_force,clock=clock)
    if secondary_work:
        from .secondary_recovery import recover as secondary_recover
        secondary_recover(store,secondary_work,force=monthly_force,clock=clock)
    saved = journal(store)
    from .event_recovery import provider_paused
    event_throttled={family for family in ("entsog","gie") if provider_paused(saved,family,clock())}
    if event_tasks:
        from .event_recovery import execute
        # Same verified catalogue as the regular network acquisition; no new lookup.
        event_throttled|=execute(store,event_tasks,saved,api_key=api_key,clock=clock,verify=lambda b:_verified(b,network.sources["opd"]),pause=pause)
    attempts = saved.setdefault("attempts", {})
    publication_attempts=saved.setdefault("publication_attempts",{})
    from .entsog_confirmation import sector_state,point_state
    health = saved.setdefault("connections", {})
    catalog = None
    next_request = 0.
    throttled = set(event_throttled)
    deferred_inventory=set()
    for (source,first,last), batch in groupby(work,lambda task:(task[0],task[3],task[4])):
        family = "entsog" if source in ("network","srg") else "gie"
        # A provider throttled by the event cycle is deferred, not falsely recorded as queried.
        if family in throttled or source in deferred_inventory:continue
        if source=="network" and catalog is None and family not in throttled:
            try:
                catalog = load_catalog(store)
                if catalog.get("failed") and refresh_diagnostic_fields(catalog)["reason_code"]=="rate_limit":
                    raise SourceUnavailable("Limite richieste",code="rate_limit",http_status=429)
            except FAILURES as error:
                catalog = network.sources["opd"]
                if acquisition_error_code(error)=="rate_limit":
                    throttled.add(family)
                    at=clock().isoformat()
                    saved.setdefault("provider_throttle",{})[family]=at
                    store.cache(JOURNAL,at,json.dumps(saved,separators=(",",":")))
                    continue
        good = count = 0
        started = monotonic()
        partial = False
        reason_code = None
        http_status = None
        no_observation = False
        for _,key,binding,_,_,refresh in batch:
            if family in throttled:break
            count += 1
            delay = next_request-monotonic()
            if delay>0:
                sleep(delay)
            next_request = monotonic()+pause
            observed = set()
            publication={}
            try:
                if binding is not None:
                    if not _verified(binding,catalog):
                        raise ValueError("Associazione ENTSOG non verificata")
                    result = load_point(store,binding,first,last,now=now,refresh=refresh)
                    ok = not result.failed
                    partial |= result.partial
                    if not ok:
                        reason_code=result.refresh_reason_code or acquisition_error_code(" ".join(result.warnings))
                        http_status=result.refresh_http_status
                        if reason_code=="rate_limit":throttled.add(family)
                    observed = {row.gas_day for row in result.records
                                if row.indicator=="Physical Flow" and row.value is not None}
                    publication={day.isoformat():point_state(result,day) for day in _days(first,last)}
                elif source=="srg":
                    result = load_range(store,first,last,now=now,refresh=refresh)
                    ok = not result.failed
                    if not ok:
                        reason_code=result.refresh_reason_code or "unknown"
                        http_status=result.refresh_http_status
                        if reason_code=="rate_limit":throttled.add(family)
                    observed = {day for day,_ in result.values if all(
                        result.values.get((day,field)) is not None
                        for field in FIELDS)}
                    publication={day.isoformat():sector_state(result,day) for day in _days(first,last)}
                else:
                    loader = load_agsi if source=="agsi" else load_alsi
                    result = loader(store,api_key,"IT",first=first,last=last,now=now,refresh=refresh)
                    ok = not result["failed"]
                    no_observation = bool(result.get("no_observation"))
                    if not ok:
                        detail_fields=refresh_diagnostic_fields(result)
                        reason_code,http_status=detail_fields["reason_code"],detail_fields["http_status"]
                    if reason_code=="rate_limit":
                        throttled.add(family)
                    columns = ("stock_twh","withdrawal_gwh_d","injection_gwh_d") if source=="agsi" else ("sendout_gwh_d",)
                    frame=result["frame"]
                    # A published stock alone does not complete the daily storage-flow acquisition.
                    valid=frame.reindex(columns=columns).notna().all(axis=1)
                    if source=="agsi" and "flow_review" in frame:
                        valid &= ~frame["flow_review"].fillna(True)
                    observed = set() if no_observation else set(frame.loc[valid,"gas_day"])
                    if source=="agsi":
                        from .agsi_revisions import record
                        record(saved,result,tuple(_days(first,last)),clock())
            except SourceNoObservation:
                ok = True
                no_observation = True
            except FAILURES as error:
                detail_fields=acquisition_diagnostic_fields(error)
                reason_code,http_status=detail_fields["reason_code"],detail_fields["http_status"]
                ok = False
                if reason_code=="rate_limit":
                    throttled.add(family)
            good += ok
            partial |= ok and not all(day in observed for day in _days(first,last))
            at = clock().isoformat()
            if family in throttled:saved.setdefault("provider_throttle",{})[family]=at
            if source in ("srg","network"):
                states=publication_attempts.setdefault(key,{})
                states.update(publication if ok else {day.isoformat():"refresh_failed" for day in _days(first,last)})
                if len(states)>180:
                    publication_attempts[key]=dict(sorted(states.items())[-180:])
            prior = attempts.setdefault(key,{})
            prior.update((day.isoformat(),(at,ok,day in observed)) for day in _days(first,last))
            if len(prior)>180:
                attempts[key] = dict(sorted(prior.items(),key=lambda item:(item[1][0],item[0]))[-180:])
            if source in ("agsi","alsi"):
                recovery_key=source+"_recovery"
                recovery=_inventory_recovery(saved,source)
                if not ok and reason_code in AGSI_TRANSIENT:
                    # Do not retry the same large request or exhaust the worker.
                    # Smaller windows are eligible on the next normal retry cycle.
                    size=1 if recovery.get("active") and (last-first).days<AGSI_RECOVERY_DAYS else AGSI_RECOVERY_DAYS
                    saved[recovery_key]={"active":True,"window_days":size,"at":at,
                                            "reason_code":reason_code,"first":str(first),"last":str(last)}
                    deferred_inventory.add(source)
                elif recovery.get("active") and not ok:
                    # Credential, quota and schema errors are not repaired by splitting.
                    deferred_inventory.add(source)
                elif recovery.get("active") and ok:
                    horizon=closed_gas_day(now)-timedelta(days=HISTORY_DAYS-1)
                    unresolved=sum(d>=str(horizon) and not v[1] for d,v in prior.items())
                    saved[recovery_key]={**recovery,"active":bool(unresolved),
                                            "unresolved_failed_days":unresolved,"last_success":at}
        if not count:continue
        if last.isoformat()>=health.get(source,{}).get("last",""):
            health[source] = {"first":str(first),"last":str(last),"at":at,"valid":good,"expected":count,"failed":good<count,"partial":partial}
            if source in ("srg","network"):
                from collections import Counter
                health[source]["publication_counts"]=dict(Counter(
                    publication_attempts.get(k,{}).get(str(day),"unverified")
                    for k in (["srg"] if source=="srg" else [b.point_direction for b in verified_bindings(network)])
                    for day in _days(first,last)))
            health[source].update(reason_code=reason_code,http_status=http_status,no_observation=no_observation,
                duration_seconds=round(monotonic()-started,2),
                outcome="failed" if good<count else "no_observation" if no_observation else "partial" if partial else "acquired")
        store.cache(JOURNAL,at,json.dumps(saved,separators=(",",":")))
    if detail and not throttled:
        return _map_detail(store,network,detail,catalog or network.sources["opd"],api_key,now)


def failures(saved, day):
    """An older failed historical request must not mark today's data stale."""
    return {key for key,history in saved.get("attempts",{}).items()
            if day.isoformat() in history and not history[day.isoformat()][1]}


_LOCK = Lock()
_EXECUTOR = ThreadPoolExecutor(max_workers=2,thread_name_prefix="gasops-sources")
_RUNNING = {}


def schedule(store, network, now, *, api_key=None, first=None, last=None, force=False, sources=tuple(TTL), detail=None, events=False,
             event_day=None, include_current_iip=False, monthly=False, secondary=False, weather=False):
    if not network_allowed():
        return None
    key = store.path.resolve()
    with _LOCK:
        running = _RUNNING.get(key)
        if running is not None and not running.done():
            return running
        saved=journal(store)
        from .event_recovery import plan as event_plan,cached_interruptions
        work = plan(network,saved,now,api_key=api_key,first=first,last=last,force=force,sources=sources)
        event_tasks=()
        if events and network is not None:
            target=event_day if event_day is not None else min(last or closed_gas_day(now),closed_gas_day(now))
            if closed_gas_day(now)-timedelta(days=HISTORY_DAYS-1)<=target<=closed_gas_day(now):
                copies={r["point_direction"]:r for r in cached_interruptions(store,network,target,now)}
                event_tasks=event_plan(network,saved,now,api_key=api_key,force=force,day=target,copies=copies,
                                       include_current_iip=include_current_iip)
        from .monthly_recovery import plan as monthly_plan
        monthly_work=monthly_plan(store,now,force=force) if monthly else ()
        from .secondary_recovery import plan as secondary_plan
        secondary_work=secondary_plan(store,now,weather=weather,force=force) if secondary else ()
        if not work and not event_tasks and not monthly_work and not secondary_work:
            _RUNNING.pop(key,None)
            return None
        extras={"monthly_work":monthly_work,"monthly_force":force} if monthly_work or secondary_work else {}
        if secondary_work:extras["secondary_work"]=secondary_work
        job = _EXECUTOR.submit(synchronize,store,network,work,now,api_key=api_key,detail=detail,event_tasks=event_tasks,**extras)
        _RUNNING[key] = job
        return job
