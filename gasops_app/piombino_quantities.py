"""Documentary firm interruption indicators, not an event list or outage proof."""
from datetime import timedelta
import json

from .entsog import URL,SOURCE,READ_TIMEOUT
from .entsog_network import _amount,query_params
from .event_recovery import PIOMBINO,provider_paused,retry_delay,throttle,scoped_attempt
from .freshness import timestamp as stamp
from .gas_calendar import closed_gas_day,gas_day_bounds
from .italian_network import verified_bindings
from .italian_network_sources import integer,timestamp
from .public_data import retrieve,SourceSchemaError,SourceUnavailable,acquisition_diagnostic_fields,refresh_diagnostic_fields,network_allowed
from .unit_period import convert_prefix

INDICATORS=("Firm Interruption Planned - Interrupted","Firm Interruption Unplanned - Interrupted")
# Exact aliases observed in CI #809, not fuzzy indicator matching.
ALIASES={INDICATORS[0]:INDICATORS[0],INDICATORS[1]:INDICATORS[1],
         "Planned interruption of firm capacity":INDICATORS[0],
         "Unplanned interruption of firm capacity":INDICATORS[1]}
PREFIX="entsog-piombino-quantities-v1:"
TTL=timedelta(hours=12)


def binding_for(network):
    return next((b for b in verified_bindings(network) if b.point_direction==PIOMBINO),None)


def parse(text,binding,day,acquired,*,cached=False,failed=False):
    data=json.loads(text)
    if not isinstance(data,dict):raise SourceSchemaError("Risposta capacità non valida")
    rows=data.get("operationalData",data.get("operationaldatas"))
    meta=data.get("meta")
    if not isinstance(rows,list) or not isinstance(meta,dict) or not 0<len(rows)<=20:
        raise SourceSchemaError("Risposta capacità non valida")
    if integer(meta.get("count"))!=len(rows) or integer(meta.get("offset"))!=0 or integer(meta.get("total"))<len(rows):
        raise SourceSchemaError("Conteggio capacità incoerente")
    start,stop=gas_day_bounds(day)
    versions={}
    for row in rows:
        if not isinstance(row,dict):raise SourceSchemaError("Record capacità non valido")
        identity="".join(str(row.get(k,"")) for k in ("operatorKey","pointKey","directionKey"))
        provider_indicator=row.get("indicator")
        indicator=ALIASES.get(provider_indicator) if isinstance(provider_indicator,str) else None
        if identity!=PIOMBINO or identity!=binding.point_direction or indicator not in INDICATORS:
            raise SourceSchemaError("Identità o indicatore capacità inatteso")
        if str(row.get("unit","")).lower()!="kwh/d" or str(row.get("periodType","")).lower()!="day":
            raise SourceSchemaError("Unità o granularità capacità inattesa")
        a,z=timestamp(row.get("periodFrom")),timestamp(row.get("periodTo"))
        if a>=z or a>=stop or z<=start:raise SourceSchemaError("Periodo capacità estraneo al giorno gas")
        amount=_amount(row)
        if amount is not None and amount<0:raise SourceSchemaError("Capacità negativa")
        published=timestamp(row["lastUpdateDateTime"]) if row.get("lastUpdateDateTime") else None
        if published is not None and published>acquired:raise SourceSchemaError("Pubblicazione successiva all'acquisizione")
        item={"indicator":indicator,"provider_indicator":provider_indicator,"value_gwh_d":str(convert_prefix(amount,"kWh/d","GWh/d")) if amount is not None else None,
              "period_from":a.isoformat(),"period_to":z.isoformat(),"published_at":published.isoformat() if published else None,
              "source_id":str(row.get("id") or "")[:400],"publication_status":str(row.get("flowStatus") or "Non indicato")[:80],
              "exact_gas_day":a==start and z==stop}
        key=(indicator,a,z)
        if item not in versions.setdefault(key,[]):versions[key].append(item)
    records=[]
    for key,items in sorted(versions.items()):
        # Conflicting same-interval values are not silently summed or promoted.
        if len({r["value_gwh_d"] for r in items})>1:
            records.append({**items[-1],"value_gwh_d":None,"state":"conflict","versions":items})
        else:
            item=max(items,key=lambda r:r["published_at"] or "")
            records.append({**item,"state":"numeric" if item["value_gwh_d"] is not None else "unavailable"})
    return {"gas_day":str(day),"point_direction":PIOMBINO,"source_url":SOURCE,
            "acquired":acquired,"cached":cached,"failed":failed,"records":records,
            "received":len(rows),"reported_total":integer(meta["total"]),
            "pagination_verified":integer(meta["total"])==len(rows) and sum(len(v) for v in versions.values())==len(rows),
            "numeric_records":sum(r["state"]=="numeric" for r in records),
            "unavailable_records":sum(r["state"]=="unavailable" for r in records),
            "event_coverage_certified":False,"outage_certified":False}


def load(store,binding,day):
    return retrieve(store,key=PREFIX+str(day),name="ENTSOG · capacità interrotta Piombino",url=URL,
        params={**query_params(PIOMBINO,day,day),"indicator":",".join(INDICATORS),"limit":20,"offset":0},
        parse=lambda raw,at,**kw:parse(raw,binding,day,at,**kw),
        ttl=TTL,attempts=1,timeout=(5,READ_TIMEOUT),diagnostics=True,max_bytes=200_000)


def due(saved,day,now):
    if not closed_gas_day(now)-timedelta(days=89)<=day<=closed_gas_day(now):return False
    if provider_paused(saved,"entsog",now):return False
    event=scoped_attempt(saved,"interruptions:"+PIOMBINO,day,now)
    if not event or event["outcome"]!="failed" or event["http_status"]!=404:return False
    previous=saved.get("piombino_quantity_attempts",{}).get(str(day),{})
    at=stamp(previous.get("at"))
    return at is None or at>now or now-at>=retry_delay(previous,ttl=TTL)


def recover(store,network,day,now,*,clock):
    """One supplementary query only after a scoped 404; persist independent diagnostics."""
    from .operational_acquisition import journal,checkpoint
    from .piombino_probe import _identity
    from .italian_network_sources import load_catalog
    saved=journal(store)
    if not network_allowed() or not due(saved,day,now):return False
    binding=binding_for(network)
    if binding is None:return False
    fields={"reason_code":None,"http_status":None}
    failed=True
    try:
        catalog=load_catalog(store)
        if catalog.get("failed"):
            fields=refresh_diagnostic_fields(catalog)
        elif _identity(binding,catalog):
            if provider_paused(journal(store),"entsog",clock()):return True
            result=load(store,binding,day)
            failed=bool(result["failed"])
            if failed:fields=refresh_diagnostic_fields(result)
        else:
            fields["reason_code"]="scope_invalid"
    except (SourceUnavailable,ValueError,OSError) as exc:
        fields=acquisition_diagnostic_fields(exc)
    at=clock()
    old=saved.get("piombino_quantity_attempts",{}).get(str(day),{})
    streak=min(8,old.get("failure_streak",0)+1) if old.get("reason_code")==fields["reason_code"] else 1
    attempts={**saved.get("piombino_quantity_attempts",{}),str(day):{"at":at.isoformat(),
              "outcome":"failed" if failed else "complete","failure_streak":streak if failed else 0,**fields}}
    checkpoint(store,at.isoformat(),replace={"piombino_quantity_attempts":dict(sorted(attempts.items())[-90:])})
    return throttle(store,saved,"entsog",at,fields)


def cached_report(store,network,day,now):
    """Read-only; original quantities and acquisition never change event coverage."""
    from .operational_acquisition import journal
    binding=binding_for(network)
    if store is None or binding is None:return None
    raw=store.cached_bounded(PREFIX+str(day),max_bytes=200_000)
    if raw is None:return None
    at=stamp(raw[0])
    if at is None or at>now:return None
    try:report=parse(raw[1],binding,day,at,cached=True)
    except (ValueError,TypeError,KeyError):return None
    attempt=journal(store).get("piombino_quantity_attempts",{}).get(str(day),{})
    attempted=stamp(attempt.get("at"))
    report["failed"]=bool(attempted and at<=attempted<=now and attempt.get("outcome")=="failed")
    report["last_attempt"]=attempt if attempted and attempted<=now else None
    report["stale"]=now-at>TTL
    report["acquired"]=at.isoformat()
    return report
