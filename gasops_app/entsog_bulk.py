"""Bounded multi-point acquisition using the map's validated observations."""
from datetime import date, timedelta
from hashlib import sha256
import json
from time import monotonic

from .entsog import URL, READ_TIMEOUT
from .italian_network import verified_bindings
from .italian_network_sources import Snapshot, integer, parse_observations, INDICATORS
from .freshness import timestamp
from .gas_calendar import closed_gas_day,briefing_gas_day
from .public_data import retrieve, SourceSchemaError, SourceUnavailable, acquisition_diagnostic_fields, refresh_diagnostic_fields

PREFIX="entsog-bulk-flow-v1:"
INDICATOR_PREFIX="entsog-bulk-indicators-v1:"
TTL=timedelta(hours=12)
MAX_BYTES=1_000_000


def groups(network):
    bindings=tuple(sorted(verified_bindings(network),key=lambda b:b.point_direction))
    return tuple(bindings[i:i+8] for i in range(0,len(bindings),8))


def prefix(bindings,*,detailed=False):
    keys=",".join(b.point_direction for b in bindings)
    return (INDICATOR_PREFIX if detailed else PREFIX)+sha256(keys.encode()).hexdigest()[:16]+":"


def attempt_key(bindings,day,window_days=14,*,detailed=False):
    start=prefix(bindings,detailed=detailed)
    return start+(f"{day}:{day}" if not detailed and window_days==1 else str(day))


def attempt_due(item,now):
    from .event_recovery import retry_delay
    at=timestamp(item.get("at"))
    return at is None or at>now or now-at>=retry_delay(item)


def recent_days_due(network,saved,now):
    """Independent daily retries cannot be starved by an older wide-window 503."""
    from .event_recovery import provider_paused
    if network is None or provider_paused(saved,"entsog",now):return ()
    attempts=saved.get("bulk_flow_attempts",{})
    return tuple(day for day in dict.fromkeys((briefing_gas_day(now),closed_gas_day(now))) if any(
        attempt_due(attempts.get(attempt_key(group,day,1),{}),now) for group in groups(network)))


def parse(text,bindings,first,last,acquired,*,cached=False,failed=False,detailed=False):
    indicators=INDICATORS if detailed else ("Physical Flow",)
    payload=json.loads(text)
    if not isinstance(payload,dict):raise SourceSchemaError("Risposta massiva non valida",code="schema_invalid_shape")
    rows=payload.get("operationalData",payload.get("operationaldatas"))
    meta=payload.get("meta")
    if not isinstance(rows,list) or not isinstance(meta,dict) or not 0<len(rows)<=500:
        raise SourceSchemaError("Pagina massiva non valida",code="schema_invalid_shape")
    if integer(meta.get("count"))!=len(rows) or integer(meta.get("offset"))!=0 or integer(meta.get("total"))<len(rows):
        raise SourceSchemaError("Conteggio massivo incoerente",code="pagination_invalid")
    grouped={b.point_direction:[] for b in bindings}
    for row in rows:
        if not isinstance(row,dict):raise SourceSchemaError("Record massivo non valido",code="schema_invalid_shape")
        key="".join(str(row.get(k,"")) for k in ("operatorKey","pointKey","directionKey"))
        if key not in grouped or row.get("indicator") not in indicators:
            raise SourceSchemaError("Perimetro massivo inatteso",code="scope_invalid")
        grouped[key].append(row)
    expected={first+timedelta(days=i) for i in range((last-first).days+1)}
    snapshots=[]
    numeric=0
    manifest=({"offset":0,"acquired_at":acquired.isoformat(),"sha256":sha256(text.encode()).hexdigest(),
               "count":len(rows),"total":integer(meta["total"]),"count_verified":True,
               "scope":"multi_point_indicators" if detailed else "multi_point_physical_flow"},)
    for b in bindings:
        records=parse_observations(grouped[b.point_direction],b,first,last,acquired)
        days={r.gas_day for r in records}
        if not detailed and (len(records)!=len(days) or not days<=expected or
            any(r.quality_status!="valid" or r.value is None or not r.value.is_finite() or r.value<0 for r in records)):
            raise SourceSchemaError("Celle numeriche massicce non valide",code="scope_invalid")
        if not records:continue
        numeric+=len({(r.indicator,r.gas_day if not detailed else None) for r in records
                      if r.quality_status in ("valid","capacity_interval") and r.value is not None
                      and r.value.is_finite() and r.value>=0})
        reasons=["pagination_unverified"] if detailed else ["bulk_flow_only","pagination_unverified"]
        if any(r.quality_status=="unaligned" for r in records):reasons.append("unaligned_record")
        if any(r.quality_status=="conflict" for r in records):reasons.append("conflicting_record")
        snapshots.append(Snapshot(b.point_direction,records,first,last,acquired,cached,failed,True,
            partial_reasons=tuple(reasons),page_manifest=manifest,
            acquisition_mode="bulk_indicators_documentary" if detailed else "bulk_flow_documentary"))
    incomplete=numeric<len(bindings)*len(expected)*len(indicators)
    # Salvage genuine omissions only from an entirely received page. Do not
    # infer omissions from a truncated page or discard conflicting revisions.
    if not snapshots or (not detailed and (not numeric or (incomplete and integer(meta["total"])!=len(rows)))):
        raise SourceSchemaError("Copertura numerica massiva incompleta",code="scope_incomplete")
    if incomplete and not detailed:
        from dataclasses import replace
        snapshots=[replace(s,partial_reasons=(*s.partial_reasons,"bulk_scope_incomplete")) for s in snapshots]
    return {"snapshots":tuple(snapshots),"cached":cached,"failed":failed,"acquired":acquired,
            "partial":incomplete}


def load_group(store,bindings,first,last,now,*,refresh=False,detailed=False):
    if not 1<=len(bindings)<=8 or not 0<=(last-first).days<(1 if detailed else 14) or last>closed_gas_day(now):
        raise ValueError("Perimetro massivo non valido")
    key=prefix(bindings,detailed=detailed)+f"{first}:{last}"
    def validated(raw,at,**kw):
        result=parse(raw,bindings,first,last,at,detailed=detailed,**kw)
        if not kw.get("cached",False):
            previous=store.cached_bounded(key,max_bytes=MAX_BYTES)
            if previous:
                stamp=timestamp(previous[0])
                if stamp is not None and stamp<=at:
                    try:
                        old=parse(previous[1],bindings,first,last,stamp,cached=True,detailed=detailed)
                    except (ValueError,TypeError,KeyError):
                        old=None
                    if old is not None:
                        def cells(item):
                            return {(s.point_direction,r.indicator,r.period_from,r.period_to)
                                    for s in item["snapshots"] for r in s.records if r.value is not None}
                        def returned(item):
                            return {(s.point_direction,r.indicator,r.period_from,r.period_to)
                                    for s in item["snapshots"] for r in s.records}
                        if not cells(old)<=returned(result):
                            raise SourceSchemaError("Aggiornamento massivo omette celle già valide",code="scope_incomplete")
        return result
    result=retrieve(store,key=key,name="ENTSOG · flussi massivi",
        url=URL,params={"pointDirection":",".join(b.point_direction for b in bindings),"from":str(first),
        "to":str(last),"indicator":",".join(INDICATORS) if detailed else "Physical Flow",
        "periodType":"day","timeZone":"CET","limit":500,"offset":0},
        parse=validated,refresh=refresh,
        ttl=TTL,attempts=1,timeout=(5,READ_TIMEOUT),diagnostics=True,max_bytes=MAX_BYTES)
    if not result["cached"] and not result["failed"]:
        from .revision_history import retain
        for snapshot in result["snapshots"]:
            retain(store,snapshot)
    return result


def cached_snapshots(store,network,first,last,now,*,detailed=False):
    """Read at most two editions per group, with a separate 2 MB byte budget."""
    remaining=2*MAX_BYTES
    output=[]
    for group in groups(network):
        key_prefix=prefix(group,detailed=detailed)
        for key,at,size in store.cached_entries(key_prefix,window=(first,last),limit=2 if detailed else 3):
            stamp=timestamp(at)
            if stamp is None or stamp>now or size>min(remaining,MAX_BYTES):continue
            raw=store.cached_bounded(key,max_bytes=min(remaining,MAX_BYTES),fetched_at=at)
            if raw is None:continue
            remaining-=size
            try:
                a,z=map(date.fromisoformat,key[len(key_prefix):].split(":"))
                if not 0<=(z-a).days<(1 if detailed else 14) or z>closed_gas_day(now):continue
                output.extend(parse(raw[1],group,a,z,stamp,cached=True,detailed=detailed)["snapshots"])
            except (ValueError,TypeError,KeyError):continue
    return output


def indicators_due(network,saved,day,now):
    from .event_recovery import provider_paused,retry_delay
    if not closed_gas_day(now)-timedelta(days=89)<=day<=closed_gas_day(now):return False
    if provider_paused(saved,"entsog",now):return False
    for group in groups(network):
        item=saved.get("bulk_indicator_attempts",{}).get(prefix(group,detailed=True)+str(day),{})
        at=timestamp(item.get("at"))
        if at is None or at>now or now-at>=retry_delay(item):return True
    return False


def recover(store,network,catalog,day,now,*,clock,pause,elapsed=monotonic,detailed=False,window_days=14,account=False):
    """Two scoped requests at most for the current 16 directions; no normal journal promotion."""
    from .operational_acquisition import journal,checkpoint,_verified
    from .event_recovery import provider_paused,throttle
    saved=journal(store)
    if provider_paused(saved,"entsog",clock()):return True
    if window_days not in (1,14):raise ValueError("Finestra di recupero non valida")
    first=day if detailed else day-timedelta(days=window_days-1)
    section="bulk_indicator_attempts" if detailed else "bulk_flow_attempts"
    for group in groups(network):
        if provider_paused(journal(store),"entsog",clock()):return True
        if not all(_verified(b,catalog) and b.point_direction not in catalog.get("conflicts",()) for b in group):continue
        key=attempt_key(group,day,window_days,detailed=detailed)
        previous=saved.get(section,{}).get(key,{})
        if not attempt_due(previous,clock()):continue
        fields={"reason_code":None,"http_status":None}
        started=elapsed()
        numeric=0; reused=None; acquired=None; partial=False
        try:
            result=load_group(store,group,first,day,now,refresh=previous.get("outcome") in ("partial","failed"),
                              detailed=detailed)
            failed=result["failed"]
            reused=bool(result["cached"])
            acquired=result["acquired"].isoformat()
            numeric=sum(len(s.records) for s in result["snapshots"])
            if detailed:
                numeric=len({(s.point_direction,r.indicator) for s in result["snapshots"] for r in s.records
                             if r.value is not None and r.quality_status in ("valid","capacity_interval")})
            partial=bool(result.get("partial"))
            if failed:fields=refresh_diagnostic_fields(result)
            elif partial:fields["reason_code"]="scope_incomplete"
        except (SourceUnavailable,ValueError,OSError) as exc:
            fields=acquisition_diagnostic_fields(exc)
            failed=True
        at=clock()
        count=previous.get("failure_streak",0)
        streak=min(8,count+1) if previous.get("reason_code")==fields["reason_code"] else 1
        item={"at":at.isoformat(),"first":str(first),"last":str(day),"outcome":"failed" if failed else "partial" if partial else "complete",
              "failure_streak":streak if failed else 0,"duration_seconds":round(max(0,elapsed()-started),3),
              "expected_cells":len(group)*len(INDICATORS) if detailed else len(group)*window_days,
              "numeric_cells":numeric,"cache_reused":reused,
              "acquired_at":acquired,**fields}
        attempts={**saved.get(section,{}),key:item}
        attempts=dict(sorted(attempts.items(),key=lambda entry:entry[1]["at"])[-60:])
        saved[section]=attempts
        checkpoint(store,at.isoformat(),replace={section:attempts},tally=("entsog",failed) if detailed or account else None)
        if throttle(store,saved,"entsog",at,fields):return True
        if fields["http_status"] in (401,403,503):return True
        pause(0.5)
    return False


def diagnostics(network,saved,day,now,*,detailed=False,window_days=14):
    """Report scoped attempts without treating journal success as cache coverage."""
    attempts=saved.get("bulk_indicator_attempts" if detailed else "bulk_flow_attempts",{})
    first=day if detailed else day-timedelta(days=window_days-1)
    rows=[]
    for group in groups(network):
        item=attempts.get(attempt_key(group,day,window_days,detailed=detailed))
        at=timestamp(item.get("at")) if item else None
        row={"directions":[b.point_direction for b in group],
             "expected_cells":len(group)*len(INDICATORS) if detailed else len(group)*window_days,
             "outcome":"not_recorded"}
        if at is not None and at<=now and item.get("first")==str(first) and item.get("last")==str(day):
            row.update({k:item[k] for k in ("at","outcome","duration_seconds","numeric_cells","cache_reused",
                        "acquired_at","reason_code","http_status") if k in item})
        rows.append(row)
    catalog=saved.get("bulk_flow_catalog",{})
    at=timestamp(catalog.get("at"))
    catalog_view={k:catalog[k] for k in ("at","outcome","duration_seconds","cached","verified_directions",
                 "reason_code","http_status") if k in catalog} if at is not None and at<=now and catalog.get("last")==str(day) else {"outcome":"not_recorded"}
    return {"first":str(first),"last":str(day),"catalog":catalog_view,"groups":rows,
            "qualification_changed":False,
            "limitation":"Latest scoped attempts; timings include loader/cache work, not UI rendering or provider-only latency."}
