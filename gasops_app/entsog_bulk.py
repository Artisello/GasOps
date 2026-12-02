"""Fast, documentary Physical Flow acquisition; never certifies revision scope.

Raw multi-point response is retained as a distinct edition. Individual loaders
remain authoritative for other indicators and qualification.
"""
from datetime import date, timedelta
from hashlib import sha256
import json
from time import monotonic

from .entsog import URL, READ_TIMEOUT
from .italian_network import verified_bindings
from .italian_network_sources import Snapshot, integer, parse_observations
from .freshness import timestamp
from .gas_calendar import closed_gas_day
from .public_data import retrieve, SourceSchemaError, SourceUnavailable, acquisition_diagnostic_fields, refresh_diagnostic_fields

PREFIX="entsog-bulk-flow-v1:"
TTL=timedelta(hours=12)
MAX_BYTES=1_000_000


def groups(network):
    bindings=tuple(sorted(verified_bindings(network),key=lambda b:b.point_direction))
    return tuple(bindings[i:i+8] for i in range(0,len(bindings),8))


def prefix(bindings):
    keys=",".join(b.point_direction for b in bindings)
    return PREFIX+sha256(keys.encode()).hexdigest()[:16]+":"


def parse(text,bindings,first,last,acquired,*,cached=False,failed=False):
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
        if key not in grouped or row.get("indicator")!="Physical Flow":
            raise SourceSchemaError("Perimetro massivo inatteso",code="scope_invalid")
        grouped[key].append(row)
    expected={first+timedelta(days=i) for i in range((last-first).days+1)}
    snapshots=[]
    numeric=0
    manifest=({"offset":0,"acquired_at":acquired.isoformat(),"sha256":sha256(text.encode()).hexdigest(),
               "count":len(rows),"total":integer(meta["total"]),"count_verified":True,
               "scope":"multi_point_physical_flow"},)
    for b in bindings:
        records=parse_observations(grouped[b.point_direction],b,first,last,acquired)
        days={r.gas_day for r in records}
        if (len(records)!=len(days) or not days<=expected or
            any(r.quality_status!="valid" or r.value is None or not r.value.is_finite() or r.value<0 for r in records)):
            raise SourceSchemaError("Celle numeriche massicce non valide",code="scope_invalid")
        if not records:continue
        numeric+=len(records)
        snapshots.append(Snapshot(b.point_direction,records,first,last,acquired,cached,failed,True,
            partial_reasons=("bulk_flow_only","pagination_unverified"),page_manifest=manifest,
            acquisition_mode="bulk_flow_documentary"))
    incomplete=numeric<len(bindings)*len(expected)
    # Salvage genuine omissions only from an entirely received page. Do not
    # infer omissions from a truncated page or discard conflicting revisions.
    if not numeric or (incomplete and integer(meta["total"])!=len(rows)):
        raise SourceSchemaError("Copertura numerica massiva incompleta",code="scope_incomplete")
    if incomplete:
        from dataclasses import replace
        snapshots=[replace(s,partial_reasons=(*s.partial_reasons,"bulk_scope_incomplete")) for s in snapshots]
    return {"snapshots":tuple(snapshots),"cached":cached,"failed":failed,"acquired":acquired,
            "partial":incomplete}


def load_group(store,bindings,first,last,now,*,refresh=False):
    if not 1<=len(bindings)<=8 or not 0<=(last-first).days<14 or last>closed_gas_day(now):
        raise ValueError("Perimetro massivo non valido")
    key=prefix(bindings)+f"{first}:{last}"
    def validated(raw,at,**kw):
        result=parse(raw,bindings,first,last,at,**kw)
        if not kw.get("cached",False):
            previous=store.cached_bounded(key,max_bytes=MAX_BYTES)
            if previous:
                stamp=timestamp(previous[0])
                if stamp is not None and stamp<=at:
                    try:
                        old=parse(previous[1],bindings,first,last,stamp,cached=True)
                    except (ValueError,TypeError,KeyError):
                        old=None
                    if old is not None:
                        def cells(item):
                            return {(s.point_direction,r.gas_day) for s in item["snapshots"] for r in s.records}
                        if not cells(old)<=cells(result):
                            raise SourceSchemaError("Aggiornamento massivo omette celle già valide",code="scope_incomplete")
        return result
    result=retrieve(store,key=key,name="ENTSOG · flussi massivi",
        url=URL,params={"pointDirection":",".join(b.point_direction for b in bindings),"from":str(first),
        "to":str(last),"indicator":"Physical Flow","periodType":"day","timeZone":"CET","limit":500,"offset":0},
        parse=validated,refresh=refresh,
        ttl=TTL,attempts=1,timeout=(5,READ_TIMEOUT),diagnostics=True,max_bytes=MAX_BYTES)
    if not result["cached"] and not result["failed"]:
        from .revision_history import retain
        for snapshot in result["snapshots"]:
            retain(store,snapshot)
    return result


def cached_snapshots(store,network,first,last,now):
    """Read at most two editions per group, with a separate 2 MB byte budget."""
    remaining=2*MAX_BYTES
    output=[]
    for group in groups(network):
        key_prefix=prefix(group)
        for key,at,size in store.cached_entries(key_prefix,window=(first,last),limit=2):
            stamp=timestamp(at)
            if stamp is None or stamp>now or size>min(remaining,MAX_BYTES):continue
            raw=store.cached_bounded(key,max_bytes=min(remaining,MAX_BYTES),fetched_at=at)
            if raw is None:continue
            remaining-=size
            try:
                a,z=map(date.fromisoformat,key[len(key_prefix):].split(":"))
                if not 0<=(z-a).days<14 or z>closed_gas_day(now):continue
                output.extend(parse(raw[1],group,a,z,stamp,cached=True)["snapshots"])
            except (ValueError,TypeError,KeyError):continue
    return output


def recover(store,network,catalog,day,now,*,clock,pause,elapsed=monotonic):
    """Two scoped requests at most for the current 16 directions; no normal journal promotion."""
    from .operational_acquisition import journal,checkpoint,_verified
    from .event_recovery import provider_paused,retry_delay,throttle
    saved=journal(store)
    if provider_paused(saved,"entsog",clock()):return True
    first=day-timedelta(days=13)
    for group in groups(network):
        if provider_paused(journal(store),"entsog",clock()):return True
        if not all(_verified(b,catalog) and b.point_direction not in catalog.get("conflicts",()) for b in group):continue
        key=prefix(group)+str(day)
        previous=saved.get("bulk_flow_attempts",{}).get(key,{})
        at=timestamp(previous.get("at"))
        if at is not None and at<=clock() and clock()-at<retry_delay(previous):continue
        fields={"reason_code":None,"http_status":None}
        started=elapsed()
        numeric=0; reused=None; acquired=None; partial=False
        try:
            result=load_group(store,group,first,day,now,refresh=previous.get("outcome") in ("partial","failed"))
            failed=result["failed"]
            reused=bool(result["cached"])
            acquired=result["acquired"].isoformat()
            numeric=sum(len(s.records) for s in result["snapshots"])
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
              "expected_cells":len(group)*14,"numeric_cells":numeric,"cache_reused":reused,
              "acquired_at":acquired,**fields}
        attempts={**saved.get("bulk_flow_attempts",{}),key:item}
        attempts=dict(sorted(attempts.items(),key=lambda entry:entry[1]["at"])[-60:])
        saved["bulk_flow_attempts"]=attempts
        checkpoint(store,at.isoformat(),replace={"bulk_flow_attempts":attempts})
        if throttle(store,saved,"entsog",at,fields):return True
        if fields["http_status"] in (401,403,503):return True
        pause(0.5)
    return False


def diagnostics(network,saved,day,now):
    """Report scoped attempts without treating journal success as cache coverage."""
    attempts=saved.get("bulk_flow_attempts",{})
    rows=[]
    for group in groups(network):
        item=attempts.get(prefix(group)+str(day))
        at=timestamp(item.get("at")) if item else None
        row={"directions":[b.point_direction for b in group],"expected_cells":len(group)*14,
             "outcome":"not_recorded"}
        if at is not None and at<=now and item.get("first")==str(day-timedelta(days=13)) and item.get("last")==str(day):
            row.update({k:item[k] for k in ("at","outcome","duration_seconds","numeric_cells","cache_reused",
                        "acquired_at","reason_code","http_status") if k in item})
        rows.append(row)
    catalog=saved.get("bulk_flow_catalog",{})
    at=timestamp(catalog.get("at"))
    catalog_view={k:catalog[k] for k in ("at","outcome","duration_seconds","cached","verified_directions",
                 "reason_code","http_status") if k in catalog} if at is not None and at<=now and catalog.get("last")==str(day) else {"outcome":"not_recorded"}
    return {"first":str(day-timedelta(days=13)),"last":str(day),"catalog":catalog_view,"groups":rows,
            "qualification_changed":False,
            "limitation":"Latest scoped attempts; timings include loader/cache work, not UI rendering or provider-only latency."}
