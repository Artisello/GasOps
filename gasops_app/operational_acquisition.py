"""Background acquisition of national gas-day evidence using the existing SQLite cache."""
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import date, timedelta
from functools import partial
from itertools import groupby
import json
import logging
import sqlite3
from threading import Event, Lock, Thread
from time import monotonic, sleep
from uuid import uuid4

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
# Cover the 14-day dashboard even when the briefing uses D-1 of the last closed day.
NETWORK_PRIORITY_DAYS = 15
TTL = {"srg": timedelta(hours=12), "agsi": timedelta(hours=24),
       "alsi": timedelta(hours=24), "network": timedelta(hours=12)}
NAMES = {"srg": "Prelievi SRG", "agsi": "GIE · AGSI+", "alsi": "GIE · ALSI", "network": "ENTSOG · rete"}
FAILURES = (ValueError, SourceUnavailable, OSError, sqlite3.Error)
JOURNAL = "operational-acquisition-v1"
RETRY = timedelta(minutes=15)
MANUAL_LIMIT = timedelta(minutes=1)
AGSI_RECOVERY_DAYS = 7
AGSI_RECOVERY_REQUESTS = 2
GIE_VISIBLE_GAP_RETRY=timedelta(hours=6)
GIE_HISTORICAL_GAP_RETRY=timedelta(hours=24)
AGSI_TRANSIENT = frozenset(("timeout","connection"))
_CHECKPOINT_LOCK = Lock()
_OWNER = uuid4().hex
LOG = logging.getLogger(__name__)
BACKGROUND_INTERVAL = 60
_BACKGROUND_LOCK = Lock()
_BACKGROUND = {}


def journal(store):
    saved = store.cached(JOURNAL)
    return json.loads(saved[1]) if saved else {}


def checkpoint(store, at, *, replace=None, tally=None, **sections):
    """Merge disjoint lanes atomically within this Streamlit process."""
    with _CHECKPOINT_LOCK:
        saved=journal(store)
        saved.update(replace or {})
        for name,values in sections.items():
            saved.setdefault(name,{}).update(values)
        if tally is not None:
            lane,failed=tally
            entry=saved.get("cycle",{}).get(lane,{})
            if entry.get("state")=="running" and saved.get("cycle_owner")==_OWNER:
                entry["attempted"]=entry.get("attempted",0)+1
                entry["failed"]=entry.get("failed",0)+int(failed)
        # A concurrent lane may have reached the journal with a later clock.
        stamp=max(at,saved.get("checkpoint_at",""))
        saved["checkpoint_at"]=stamp
        store.cache(JOURNAL,stamp,json.dumps(saved,separators=(",",":")))


def acquisition_progress(saved,now):
    lanes={}
    for name,entry in saved.get("cycle",{}).items():
        queued=timestamp(entry.get("queued_at"))
        if queued is None or queued>now:continue
        lanes[name]=item=dict(entry)
        start,end=timestamp(entry.get("started_at")),timestamp(entry.get("finished_at"))
        if end and end>now:
            item["state"]="running"
            item.pop("finished_at",None)
            item.pop("duration_seconds",None)
            for field in ("stop_reason","unattempted","provider_retry_at","provider_throttle_evidence"):
                item.pop(field,None)
        if start and start>now:
            item["state"]="queued"
            item.pop("started_at",None)
        if saved.get("cycle_owner")!=_OWNER and item["state"] in ("queued","running"):
            lanes[name]["state"]="interrupted"
    return {"in_progress":any(item["state"] in ("queued","running") for item in lanes.values()),
            "lanes":lanes}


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
    # Honor a legacy timeout for either national inventory source.
    old=saved.get("connections",{}).get(source,{})
    if old.get("failed") and old.get("reason_code") in AGSI_TRANSIENT:
        return {"active":True,"window_days":AGSI_RECOVERY_DAYS}
    return {}


def plan(network, saved, now, *, api_key=None, first=None, last=None, force=False, sources=tuple(TTL), excluded=()):
    """Prefer the newest gas days; refresh only the tail and unacquired dates."""
    closed = closed_gas_day(now)
    automatic = first is None and last is None
    last = min(last or closed, closed)
    first = first or last-timedelta(days=HISTORY_DAYS-1)
    if not 0 <= (last-first).days < HISTORY_DAYS:
        return ()
    cutoff = closed-timedelta(days=REVISION_DAYS-1)
    priority_cutoff=closed-timedelta(days=NETWORK_PRIORITY_DAYS-1)
    attempts = saved.get("attempts", {})
    work = []
    from .entsog_confirmation import priority_keys
    confirmation_keys=priority_keys(saved,now,closed,TTL["srg"]) if automatic and not force else frozenset()
    confirmation_only=[]
    coverage_pending=False
    from .event_recovery import provider_paused,retry_delay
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
            recovery_days={}
            inventory_gaps=[]
            for day in _days(first,last):
                if (key,day) in excluded:continue
                status = history.get(day.isoformat())
                at = timestamp(status[0]) if status else None
                if at is None:
                    needed.append(day)
                    if source in ("srg","network"):coverage_pending=True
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
                # A successful HTTP response may omit an old gas day or
                # return only N/A. Such dates must not age out of recovery
                # when they leave the seven-day revision tail.
                inventory_gap=automatic and not force and source in ("agsi","alsi") and ok and not observed and day<cutoff
                if inventory_gap:
                    delay=GIE_VISIBLE_GAP_RETRY if day>=priority_cutoff else GIE_HISTORICAL_GAP_RETRY
                request=saved.get("daily_request_failures",{}).get(key,{}).get(str(day),{})
                if request.get("at")!=status[0]:
                    request=saved.get("request_attempts",{}).get(key,{})
                if not ok and request.get("at")==status[0]:
                    delay=max(delay,retry_delay(request,force=force))
                if now-at<delay and source in ("srg","network") and day==closed and key in confirmation_keys:
                    confirmation_only.append((source,key,binding,day,day,True))
                if now-at>=delay:
                    needed.append(day)
                    if inventory_gap:inventory_gaps.append(day)
                    if source in ("srg","network") and (not ok or not observed):coverage_pending=True
                    if source in ("srg","network") and not ok and request.get("at")==status[0] and (request.get("reason_code") in ("timeout","connection") or request.get("http_status") in (502,503,504)):
                        previous_size=request.get("window_days")
                        if type(previous_size) is not int:
                            try:previous_size=(date.fromisoformat(request["last"])-date.fromisoformat(request["first"])).days+1
                            except (KeyError,ValueError,TypeError):previous_size=28
                        recovery_days[day]=7 if previous_size>7 else 1
            if source=="agsi" and not recovering:
                for day in agsi_days:
                    if day not in needed and (key,day) not in excluded:work.append((source,key,binding,day,day,True))
            if not needed:
                continue
            if automatic and source in ("srg","network"):
                # On a cold/partial cache, acquire the visible horizon first.
                # Existing observations outside the normal revision tail are
                # still not refreshed; only due days enter these windows.
                groups=([d for d in needed if d>=priority_cutoff],
                        [d for d in needed if d<priority_cutoff])
                if source=="srg":
                    recent=closed-timedelta(days=1)
                    groups=([d for d in needed if d>=recent],
                            [d for d in needed if priority_cutoff<=d<recent],groups[1])
            else:
                groups = (needed,)
            size = HISTORY_DAYS if source in ("agsi","alsi") else 28
            if recovering:
                size=1 if source_recovery.get("window_days")==1 else AGSI_RECOVERY_DAYS
            if recovering:
                # A due revision is not a missing observation. Reserve the
                # bounded recovery budget for gaps before revisiting valid days.
                def gap(day):
                    previous=history.get(str(day))
                    return not previous or not previous[1] or (len(previous)>=3 and not previous[2])
                gaps=[d for d in needed if gap(d)]
                # Do not let a newer revision execute ahead of an older gap
                # and defer the entire recovery lane on a transport failure.
                windows=sorted(_windows(gaps or needed,size),key=lambda w:w[1],reverse=True)[:AGSI_RECOVERY_REQUESTS]
            else:
                # A timed-out wide query is not retried at the same width.
                # Partition only due failed days, leaving ordinary windows and
                # other points unchanged; cap recovery windows per key/cycle.
                # Keep previously omitted dates separate from broad revision
                # windows. Oldest attempted dates win within each horizon,
                # so repeatedly empty replies cannot starve the other gaps.
                missing=set(inventory_gaps)
                windows=[(a,b) for group in groups for a,b in _windows([d for d in group if d not in recovery_days and d not in missing],
                    1 if automatic and source=="srg" and group and max(group)>=closed-timedelta(days=1) else size)]
                if missing:
                    selected=sorted(missing,key=lambda d:(d<priority_cutoff,timestamp(history[str(d)][0]),-d.toordinal()))[:AGSI_RECOVERY_REQUESTS]
                    windows.extend((d,d) for d in selected)
                if recovery_days:
                    recovery_windows=[(a,b) for width in (1,7)
                        for a,b in _windows([d for d in needed if recovery_days.get(d)==width],width)]
                    windows.extend(sorted(recovery_windows,key=lambda w:w[1],reverse=True)[:2])
            for a,b in windows:
                work.append((source,key,binding,a,b,force or any(d.isoformat() in history for d in _days(a,b))))
    # Spend the optional confirmation budget only when no due ENTSOG coverage gaps exist.
    if not coverage_pending:work.extend(confirmation_only)
    return tuple(sorted(work,key=lambda item:(-item[4].toordinal(),list(TTL).index(item[0]),item[3])))


def _verified(binding, catalog):
    return sum(r["operatorKey"]==binding.operator_id and r["pointKey"]==binding.external_id
        and r["directionKey"]==binding.direction and r["pointLabel"]==binding.expected_label
        and r["hasData"] is True and r["isInvalid"] is False for r in catalog["rows"]) == 1


def _map_detail(store, network, detail, catalog, api_key, now, family):
    identifier, direction, first, last = detail
    output = {}
    if family=="entsog":
        for binding in verified_bindings(network,identifier):
            if binding.direction == direction and _verified(binding,catalog):
                try:
                    output["interruptions"] = {binding.point_direction:load_interruptions(store,binding,first,last)}
                except FAILURES:
                    pass
    elif api_key:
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


def synchronize(store, network, work, now, *, api_key=None, clock=utc_now, pause=.4, detail=None, event_tasks=(), family_name=None, bulk_day=None, indicator_day=None, quantity_day=None, history_work=(), recent_days=None):
    """No Streamlit state in the worker. Source loaders own validation and data persistence."""
    saved = journal(store)
    from .event_recovery import execute,provider_paused,throttle
    attempts = saved.setdefault("attempts", {})
    publication_attempts=saved.setdefault("publication_attempts",{})
    from .entsog_confirmation import sector_state,point_state
    health = saved.setdefault("connections", {})
    catalog = None
    next_request = 0.
    throttled={family for family in ("entsog","gie") if provider_paused(saved,family,clock())}
    deferred_inventory=set()
    deferred_bulk=()
    if (bulk_day is not None or indicator_day is not None or recent_days) and "entsog" not in throttled:
        from .entsog_bulk import recover as bulk_recover
        catalog_started=monotonic()
        catalog_record={"last":str(recent_days[0] if recent_days else bulk_day or indicator_day),"outcome":"failed","verified_directions":0}
        try:
            catalog=load_catalog(store)
            catalog_record.update(cached=bool(catalog.get("cached")),
                verified_directions=sum(_verified(binding,catalog) and binding.point_direction not in catalog.get("conflicts",())
                                        for binding in verified_bindings(network)))
            if catalog.get("failed"):
                catalog_record.update(refresh_diagnostic_fields(catalog))
                if throttle(store,saved,"entsog",clock(),refresh_diagnostic_fields(catalog)):
                    throttled.add("entsog")
            else:
                catalog_record["outcome"]="received"
        except FAILURES as error:
            catalog_record.update(acquisition_diagnostic_fields(error))
            if throttle(store,saved,"entsog",clock(),acquisition_diagnostic_fields(error)):
                throttled.add("entsog")
            catalog=None
        at=clock()
        catalog_record.update(at=at.isoformat(),duration_seconds=round(monotonic()-catalog_started,3))
        checkpoint(store,at.isoformat(),replace={"bulk_flow_catalog":catalog_record})
        def run_bulk(targets):
            if catalog_record["outcome"]!="received":return
            for day,detailed,width,account in targets:
                if day is None or "entsog" in throttled:continue
                try:
                    options={"detailed":True} if detailed else {}
                    if width==1:options.update(window_days=1,account=account)
                    if bulk_recover(store,network,catalog,day,now,clock=clock,pause=sleep,**options):
                        throttled.add("entsog")
                except FAILURES as error:
                    if throttle(store,saved,"entsog",clock(),acquisition_diagnostic_fields(error)):
                        throttled.add("entsog")
        optional=((bulk_day,False,14,False),(indicator_day,True,14,False))
        if recent_days is not None:
            run_bulk(tuple((d,False,1,True) for d in recent_days))
            deferred_bulk=optional
        else:run_bulk(optional)
    latest=work[0][4] if work else None
    priority_cutoff=closed_gas_day(now)-timedelta(days=NETWORK_PRIORITY_DAYS-1)
    # After the visible-horizon work, give bounded SRG history recovery
    # a turn before older point-by-point jobs and notices. No parallel
    # provider traffic or extra batch beyond the existing plan.
    for (source,first,last), batch in groupby(work,lambda task:(task[0],task[3],task[4])):
        if history_work and last<priority_cutoff and "entsog" not in throttled:
            from .srg_history import recover as recover_history
            recover_history(store,history_work,clock=clock)
            history_work=()
            if provider_paused(journal(store),"entsog",clock()):throttled.add("entsog")
        # Complete due dashboard-horizon flow work before event/history work.
        # For an explicitly older scope retain the existing newest-first order.
        if event_tasks and last!=latest and (latest<priority_cutoff or last<priority_cutoff):
            throttled.update(execute(store,event_tasks,saved,api_key=api_key,clock=clock,
                                     verify=lambda b:_verified(b,network.sources["opd"]),pause=pause))
            event_tasks=()
        family = "entsog" if source in ("network","srg") else "gie"
        # A provider throttled by the event cycle is deferred, not falsely recorded as queried.
        if family in throttled or source in deferred_inventory:continue
        if source=="network" and catalog is None and family not in throttled:
            try:
                catalog = load_catalog(store)
                if catalog.get("failed") and throttle(store,saved,family,clock(),refresh_diagnostic_fields(catalog)):
                    throttled.add(family)
                    continue
            except FAILURES as error:
                catalog = network.sources["opd"]
                if throttle(store,saved,family,clock(),acquisition_diagnostic_fields(error)):
                    throttled.add(family)
                    continue
        batch=tuple(batch)
        good = count = empty_count = 0
        batch_failure = {"reason_code":None,"http_status":None}
        started = monotonic()
        partial = False
        for _,key,binding,_,_,refresh in batch:
            if family in throttled:break
            count += 1
            delay = next_request-monotonic()
            if delay>0:
                sleep(delay)
            next_request = monotonic()+pause
            observed = set()
            publication={}
            fields={"reason_code":None,"http_status":None}
            no_observation=cached=response_partial=False
            try:
                if binding is not None:
                    if not _verified(binding,catalog):
                        raise ValueError("Associazione ENTSOG non verificata")
                    result = load_point(store,binding,first,last,now=now,refresh=refresh)
                    ok = not result.failed
                    cached=result.cached
                    no_observation=result.no_observation
                    response_partial=result.partial
                    if not ok:
                        fields=refresh_diagnostic_fields({"refresh_reason_code":result.refresh_reason_code,
                            "refresh_http_status":result.refresh_http_status,"refresh_error":" ".join(result.warnings),
                            "refresh_retry_after_seconds":result.refresh_retry_after_seconds})
                    observed = set() if no_observation else {row.gas_day for row in result.records
                                if row.indicator=="Physical Flow" and row.value is not None}
                    publication={day.isoformat():"no_observation" if no_observation else point_state(result,day)
                                 for day in _days(first,last)}
                elif source=="srg":
                    result = load_range(store,first,last,now=now,refresh=refresh)
                    ok = not result.failed
                    cached=result.cached
                    if not ok:
                        fields=refresh_diagnostic_fields({"refresh_reason_code":result.refresh_reason_code,
                            "refresh_http_status":result.refresh_http_status,
                            "refresh_retry_after_seconds":result.refresh_retry_after_seconds})
                    observed = {day for day,_ in result.values if all(
                        result.values.get((day,field)) is not None
                        for field in FIELDS)}
                    publication={day.isoformat():sector_state(result,day) for day in _days(first,last)}
                else:
                    loader = load_agsi if source=="agsi" else load_alsi
                    result = loader(store,api_key,"IT",first=first,last=last,now=now,refresh=refresh)
                    ok = not result["failed"]
                    cached=bool(result.get("cached"))
                    no_observation = bool(result.get("no_observation"))
                    if not ok:
                        fields=refresh_diagnostic_fields(result)
                    columns = ("stock_twh","withdrawal_gwh_d","injection_gwh_d") if source=="agsi" else ("sendout_gwh_d",)
                    frame=result["frame"]
                    # A published stock alone does not complete the daily storage-flow acquisition.
                    valid=frame.reindex(columns=columns).notna().all(axis=1)
                    observed = set() if no_observation else set(frame.loc[valid,"gas_day"])
                    if source=="agsi":
                        from .agsi_revisions import record
                        record(saved,result,tuple(_days(first,last)),clock())
            except SourceNoObservation:
                ok = True
                no_observation = True
            except FAILURES as error:
                fields=acquisition_diagnostic_fields(error)
                ok = False
            good += ok
            empty_count += int(ok and no_observation)
            if not ok:
                # Preserve a failed request across subsequent successful points.
                batch_failure = dict(fields)
            response_partial |= ok and len(observed)<=(last-first).days
            partial |= response_partial
            finished=clock()
            at=finished.isoformat()
            reason_code=fields["reason_code"]
            if throttle(store,saved,family,finished,fields):
                throttled.add(family)
            saved_requests=saved.setdefault("request_attempts",{})
            previous=saved_requests.get(key,{})
            streak=min(8,previous.get("failure_streak",0)+1) if previous.get("reason_code")==reason_code else 1
            task={"first":str(first),"last":str(last),"at":at,"received":ok and (not cached or no_observation),
                  "observed_days":len(observed),"response_partial":response_partial,
                  "failure_streak":streak if not ok else 0,**fields,
                  "outcome":"failed" if not ok else "no_observation" if no_observation else "cached" if cached else
                            "partial" if response_partial else "acquired"}
            if task["last"]>=previous.get("last",""):saved_requests[key]=task
            # The latest-window summary cannot represent a failure in an older
            # window. Retain bounded, exact-day retry evidence independently.
            daily_failures=saved.setdefault("daily_request_failures",{}).setdefault(key,{})
            for day in _days(first,last):
                day_key=str(day)
                if ok:
                    daily_failures.pop(day_key,None)
                    continue
                old=daily_failures.get(day_key,{})
                same=(old.get("reason_code")==reason_code and old.get("http_status")==fields["http_status"])
                daily_failures[day_key]={"at":at,"outcome":"failed","window_days":(last-first).days+1,**fields,
                    "failure_streak":min(8,old.get("failure_streak",0)+1) if same else 1}
            if len(daily_failures)>180:
                daily_failures=dict(sorted(daily_failures.items(),key=lambda item:(item[1]["at"],item[0]))[-180:])
                saved["daily_request_failures"][key]=daily_failures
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
            if last.isoformat()>=health.get(source,{}).get("last",""):
                health[source] = {"first":str(first),"last":str(last),"at":at,"valid":good,"expected":len(batch),
                                  "attempted":count,"failed":good<count,"partial":partial or count<len(batch),**batch_failure}
                if source in ("srg","network"):
                    from collections import Counter
                    health[source]["publication_counts"]=dict(Counter(
                        publication_attempts.get(k,{}).get(str(day),"unverified")
                        for k in (["srg"] if source=="srg" else [b.point_direction for b in verified_bindings(network)])
                        for day in _days(first,last)))
                all_empty = count==len(batch) and empty_count==count
                health[source].update(no_observation=all_empty,duration_seconds=round(monotonic()-started,2),
                    outcome="failed" if good<count else "no_observation" if all_empty else
                            "partial" if health[source]["partial"] else "acquired")
            extra={k:saved[k] for k in ("agsi_recovery","agsi_flow_revisions","agsi_revision_targets")
                   if source=="agsi" and k in saved}
            if source=="alsi" and "alsi_recovery" in saved:extra["alsi_recovery"]=saved["alsi_recovery"]
            checkpoint(store,at,replace=extra,attempts={key:attempts[key]},request_attempts={key:saved_requests[key]},
                       daily_request_failures={key:daily_failures},
                       publication_attempts={key:publication_attempts[key]} if key in publication_attempts else {},
                       connections={source:health[source]},tally=(family,not ok))
    if deferred_bulk and "entsog" not in throttled:run_bulk(deferred_bulk)
    if history_work and "entsog" not in throttled:
        from .srg_history import recover as recover_history
        recover_history(store,history_work,clock=clock)
        if provider_paused(journal(store),"entsog",clock()):throttled.add("entsog")
    if event_tasks:
        throttled.update(execute(store,event_tasks,journal(store),api_key=api_key,clock=clock,
                                 verify=lambda b:_verified(b,network.sources["opd"]),pause=pause))
    if quantity_day is not None and "entsog" not in throttled:
        from .piombino_quantities import recover
        try:
            if recover(store,network,quantity_day,clock(),clock=clock):
                throttled.add("entsog")
            attempt=journal(store).get("piombino_quantity_attempts",{}).get(str(quantity_day),{})
            if attempt.get("at") and attempt["at"]>=now.isoformat():
                checkpoint(store,clock().isoformat(),tally=("entsog",attempt.get("outcome")=="failed"))
        except FAILURES:
            pass
    if detail and family_name not in throttled:
        return _map_detail(store,network,detail,catalog or network.sources["opd"],api_key,now,family_name)


def failures(saved, day):
    """An older failed historical request must not mark today's data stale."""
    return {key for key,history in saved.get("attempts",{}).items()
            if day.isoformat() in history and not history[day.isoformat()][1]}


_LOCK = Lock()
_EXECUTOR = ThreadPoolExecutor(max_workers=4,thread_name_prefix="gasops-sources")
_RUNNING = {}


def _run_lane(store, name, entry, run):
    from .event_recovery import provider_paused,provider_retry_at
    at=utc_now()
    checkpoint(store,at.isoformat(),cycle={name:{**entry,"state":"running","started_at":at.isoformat()}})
    state="failed"
    outcome={"stop_reason":"worker_exception"}
    try:
        result=run()
        saved=journal(store)
        entry=saved["cycle"][name]
        outcome={}
        if name in ("entsog","gie"):
            checked=utc_now()
            remaining=max(0,entry["planned"]-entry.get("attempted",0))
            outcome["unattempted"]=remaining
            if provider_paused(saved,name,checked):
                state="deferred"
                retry=provider_retry_at(saved,name)
                outcome.update(stop_reason="provider_pause",
                               provider_retry_at=retry.isoformat() if retry else None)
                evidence=saved.get("provider_throttle_evidence",{}).get(name,{})
                if evidence.get("at")==saved.get("provider_throttle",{}).get(name):
                    outcome["provider_throttle_evidence"]=evidence
            elif remaining:
                state="deferred"
                # Planned units and tallies are not a count of HTTP calls.
                # Without an explicit pause we cannot infer the exact cause.
                outcome["stop_reason"]="planned_work_not_accounted"
            else:
                state="failed" if entry.get("failed") else "completed"
                outcome["stop_reason"]="planned_work_accounted"
        else:
            state="completed"
        return result
    finally:
        end=utc_now()
        # Preserve the latest tallies even when the worker raised.
        entry=journal(store).get("cycle",{}).get(name,entry)
        checkpoint(store,end.isoformat(),cycle={name:{**entry,**outcome,"state":state,"started_at":at.isoformat(),
            "finished_at":end.isoformat(),"duration_seconds":round((end-at).total_seconds(),2)}})


def _submit_lanes(store, now, lanes, scope):
    queued={name:{"state":"queued","planned":size,"queued_at":now.isoformat()} for name,(size,_) in lanes.items()}
    checkpoint(store,now.isoformat(),replace={"cycle_owner":_OWNER,"cycle":queued,"cycle_scope":scope})
    jobs={name:_EXECUTOR.submit(_run_lane,store,name,queued[name],run) for name,(_,run) in lanes.items()}
    combined=Future()
    lock=Lock()

    def finished(_):
        with lock:
            if combined.done() or not all(job.done() for job in jobs.values()):return
            for job in jobs.values():
                if error:=job.exception():
                    combined.set_exception(error)
                    return
            results={}
            for name in ("entsog","gie"):
                if name in jobs:results.update(jobs[name].result() or {})
            combined.set_result(results or None)

    for job in jobs.values():job.add_done_callback(finished)
    return combined


def schedule(store, network, now, *, api_key=None, first=None, last=None, force=False, sources=tuple(TTL), detail=None, events=False,
             event_day=None, include_current_iip=False, monthly=False, secondary=False, weather=False,
             maintain_current=False, forecast_history=False, retry=None):
    if not network_allowed():
        return None
    key = store.path.resolve()
    with _LOCK:
        running = _RUNNING.get(key)
        if running is not None and not running.done():
            return running
        saved=journal(store)
        old_scope=saved.get("cycle_scope",{}) if interrupted(saved) else {}
        if first is None and last is None and old_scope.get("first") and old_scope.get("last"):
            first,last=date.fromisoformat(old_scope["first"]),date.fromisoformat(old_scope["last"])
            maintain_current=True
        from .event_recovery import plan as event_plan,cached_interruptions
        work = plan(network,saved,now,api_key=api_key,first=first,last=last,force=force,sources=sources)
        if maintain_current and (first is not None or last is not None):
            excluded={(key,day) for _,key,_,a,b,_ in work for day in _days(a,b)}
            routine=plan(network,saved,now,api_key=api_key,sources=sources,excluded=excluded)
            work=tuple(sorted((*work,*routine),key=lambda task:(-task[4].toordinal(),list(TTL).index(task[0]),task[3])))
        closed=closed_gas_day(now)
        event_tasks=[]
        days={}
        if events and network is not None:
            target=event_day if event_day is not None else min(last or closed,closed)
            prior_days=(date.fromisoformat(day) for day in old_scope.get("event_days",()))
            days=dict.fromkeys((*((closed,target) if maintain_current else (target,)),*prior_days))
            for day in days:
                if not closed-timedelta(days=HISTORY_DAYS-1)<=day<=closed:continue
                copies={r["point_direction"]:r for r in cached_interruptions(store,network,day,now)}
                tasks=event_plan(network,saved,now,api_key=api_key,force=force and day==target,
                    day=day,copies=copies,include_current_iip=include_current_iip,max_points=None)
                event_tasks.extend(task for task in tasks if task not in event_tasks)
        # Fast documentary acquisition is separate from full-indicator work.
        # Only bootstrap a recent window with due missing physical-flow days.
        bulk_target=min(event_day or last or closed,closed)
        if bulk_target<closed-timedelta(days=NETWORK_PRIORITY_DAYS-1):bulk_target=closed
        bulk_first=bulk_target-timedelta(days=13)
        history=saved.get("attempts",{})
        bulk_day=bulk_target if maintain_current and any(
            source=="network" and any(
                bulk_first<=d<=bulk_target and (
                    len(history.get(key,{}).get(str(d),()))<3 or
                    history[key][str(d)][1:]!=[True,True])
                for d in _days(a,b))
            for source,key,_,a,b,_ in work) else None
        from .entsog_bulk import indicators_due,recent_days_due
        recent_days=recent_days_due(network,saved,now) if maintain_current and "network" in sources else ()
        indicator_day=next((d for d in (event_day or min(last or closed,closed),closed)
                            if indicators_due(network,saved,d,now)),None) if maintain_current and network is not None and "network" in sources else None
        from .piombino_quantities import due as quantity_due
        quantity_day=next((d for d in (event_day or min(last or closed,closed),closed)
                           if quantity_due(saved,d,now)),None) if events and maintain_current and network is not None else None
        history_work=()
        history_diagnostics={} if retry is not None else None
        if forecast_history and maintain_current:
            from .srg_history import plan as history_plan
            history_work=history_plan(store,saved,now,diagnostics=history_diagnostics)
        lanes={}
        for name in ("entsog","gie"):
            requests=tuple(task for task in work if (task[0] in ("srg","network"))==(name=="entsog"))
            notices=tuple(task for task in event_tasks if (task[1] is not None)==(name=="entsog"))
            quantitative=quantity_day if name=="entsog" else None
            historical=history_work if name=="entsog" else ()
            indicators=indicator_day if name=="entsog" else None
            recent=recent_days if name=="entsog" else ()
            if requests or notices or quantitative is not None or historical or indicators is not None or recent or (detail and name=="gie" and api_key):
                from .entsog_bulk import groups,attempt_due,attempt_key
                size=len(requests)+len(notices)+int(quantitative is not None)+len(historical)
                if indicators is not None:size+=len(groups(network))
                size+=sum(attempt_due(saved.get("bulk_flow_attempts",{}).get(attempt_key(group,d,1),{}),now)
                          for d in recent for group in groups(network))
                lanes[name]=(size,partial(synchronize,store,network,requests,now,
                    api_key=api_key,detail=detail,event_tasks=notices,family_name=name,
                    **({"bulk_day":bulk_day} if name=="entsog" and bulk_day is not None else {}),
                    **({"recent_days":recent} if name=="entsog" and maintain_current else {}),
                    **({"indicator_day":indicators} if indicators is not None else {}),
                    **({"quantity_day":quantitative} if quantitative is not None else {}),
                    **({"history_work":historical} if historical else {})))
        if monthly:
            from . import monthly_recovery
            if tasks:=monthly_recovery.plan(store,now,force=force):
                lanes["monthly"]=(len(tasks),partial(monthly_recovery.recover,store,tasks,force=force))
        if secondary:
            from . import secondary_recovery
            if tasks:=secondary_recovery.plan(store,now,weather=weather,force=force):
                lanes["secondary"]=(len(tasks),partial(secondary_recovery.recover,store,tasks,force=force))
        if not lanes:
            _RUNNING.pop(key,None)
            if retry is not None:
                from .event_recovery import provider_paused,provider_retry_at
                deadlines=[timestamp((history_diagnostics or {}).get("next_eligible_at"))]
                if events or any(s in ("srg","network") for s in sources):
                    if provider_paused(saved,"entsog",now):deadlines.append(provider_retry_at(saved,"entsog"))
                if api_key and (events or any(s in ("agsi","alsi") for s in sources)):
                    if provider_paused(saved,"gie",now):deadlines.append(provider_retry_at(saved,"gie"))
                retry["at"]=min((at for at in deadlines if at is not None and at>now),default=None)
            return None
        scope={"first":str(first) if first else None,"last":str(last) if last else None,
               "event_days":[str(day) for day in days if closed-timedelta(days=HISTORY_DAYS-1)<=day<=closed]}
        job = _submit_lanes(store,now,lanes,scope)
        _RUNNING[key] = job
        return job


def interrupted(saved):
    return saved.get("cycle_owner")!=_OWNER and any(
        lane.get("state") in ("queued","running") for lane in saved.get("cycle",{}).values())


class _BackgroundRefresh:
    """One public-source coordinator per shared database in this process."""
    def __init__(self,store,api_key,weather,bootstrap=False):
        self.store=store
        self.options=(api_key,weather)
        self.bootstrap=bootstrap
        self.stop=Event()
        self.thread=Thread(target=self._run,name="gasops-public-cache",daemon=True)

    def _run(self):
        from .gas_calendar import briefing_gas_day
        from .italian_network import load_network_assets
        network=None
        while not self.stop.is_set():
            try:
                if network is None:network=load_network_assets()
                api_key,weather=self.options
                now=utc_now()
                if self.bootstrap:
                    from .entsog_shared_cache import sync
                    sync(self.store,network,now=now)
                job=schedule(self.store,network,now,api_key=api_key,
                    events=True,event_day=briefing_gas_day(now),include_current_iip=True,
                    monthly=True,secondary=True,weather=weather,
                    maintain_current=True,forecast_history=True)
                if job is not None:job.result()
            except Exception as error:
                LOG.warning("Shared source refresh interrupted (%s)",type(error).__name__)
            self.stop.wait(BACKGROUND_INTERVAL)


def background_active(store):
    path=getattr(store,"path",None)
    worker=_BACKGROUND.get(path.resolve()) if path is not None else None
    return worker is not None and worker.thread.is_alive()


def start_background(store,*,api_key=None,weather=False,bootstrap=False):
    """Start once, reuse existing jobs, and keep TTL/backoff in the shared journal."""
    if not network_allowed():return None
    key=store.path.resolve()
    with _BACKGROUND_LOCK:
        worker=_BACKGROUND.get(key)
        if worker is None or not worker.thread.is_alive():
            if bootstrap:
                from .entsog_shared_cache import bundled
                from .italian_network import load_network_assets
                bundled(store,load_network_assets(),utc_now())
            worker=_BackgroundRefresh(store,api_key,weather,bootstrap)
            _BACKGROUND[key]=worker
            worker.thread.start()
        else:
            worker.options=(api_key,weather)
            worker.bootstrap|=bootstrap
        return worker
