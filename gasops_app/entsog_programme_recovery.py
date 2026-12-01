"""Documentary single-day programme queries, separate from combined flow editions."""
from datetime import timedelta
import json

from .entsog import URL, _last_completed, READ_TIMEOUT
from .freshness import timestamp
from .event_recovery import provider_paused, provider_retry_at, retry_delay, throttle
from .entsog_network import query_params
from .italian_network_sources import parse_point_page, pagination_evidence, complete_point_pages
from .models import utc_now
from .public_data import (retrieve, SourceUnavailable, SourceSchemaError,
                          acquisition_diagnostic_fields, refresh_diagnostic_fields, network_allowed)
from .unit_period import exact_gas_day

INDICATORS=("Nomination","Renomination")
CACHE_PREFIX="entsog-programme-recovery-v1:"
REPORT="entsog_programme_recovery_report_v1"
ATTEMPT="entsog_programme_recovery_attempt_v1"
ATTEMPT_PREFIX="entsog-programme-attempt-v1:"


def _previous(store,key,now):
    if store is None:return {}
    cached=store.cached_bounded(key,max_bytes=16_384)
    if cached is None:return {}
    try:
        item=json.loads(cached[1])
        at=timestamp(item.get("attempted_at"))
        return item if at is not None and at<=now else {}
    except (ValueError,TypeError,AttributeError):
        return {}


def _record(store,key,row,previous,at):
    """Persist only scoped, bounded metadata; observations stay in their own cache."""
    if store is None:return
    if row["cached"] and row["outcome"] not in ("refresh_failed","no_observation"):return
    code=row["reason_code"]
    same=previous.get("reason_code")==code and previous.get("http_status")==row["http_status"]
    streak=min(8,previous.get("failure_streak",0)+1) if same else 1
    item={k:row.get(k) for k in ("outcome","reason_code","http_status","acquired_at","value_gwh_d","pagination_verified","cached")}
    item.update(attempted_at=at.isoformat(),failure_streak=streak)
    if item["outcome"] in ("failed","refresh_failed","no_observation"):
        delay=timedelta(hours=12) if item["outcome"]=="no_observation" else retry_delay(item)
        item["next_retry_at"]=(at+delay).isoformat()
        row["next_retry_at"]=item["next_retry_at"]
    store.cache(key,at.isoformat(),json.dumps(item,separators=(",",":")))


def recover(store,binding,day,*,now=None,refresh=False,clock=utc_now):
    """At most two single-indicator requests; no retrospective edition synthesis."""
    now=now or utc_now()
    if getattr(binding,"mapping_confidence",None)!="confirmed":
        raise SourceSchemaError("Associazione ENTSOG non verificata.")
    if day>_last_completed(now):
        raise SourceSchemaError("Seleziona un giorno gas concluso.")
    point=binding.point_direction
    params=query_params(point,day,day)
    report={"point_direction":point,"gas_day":str(day),"checked_at":now.isoformat(),
            "scope":"Singole pubblicazioni ENTSOG, non edizione comune con flusso fisico",
            "source_url":URL,"qualified_comparison":False,"services":{}}
    from .operational_acquisition import journal
    saved=journal(store) if store is not None else {}
    blocked=not network_allowed() or provider_paused(saved,"entsog",now)
    for indicator in INDICATORS:
        row={"outcome":"deferred","http_status":None,"reason_code":"deferred",
             "value_gwh_d":None,"acquired_at":None,"pagination_verified":False,
             "cached":False,"revisions":[]}
        report["services"][indicator]=row
        if store is not None:
            saved=journal(store)
            if provider_paused(saved,"entsog",max(now,clock())):
                blocked=True
                until=provider_retry_at(saved,"entsog")
                row["next_retry_at"]=until.isoformat() if until else None
        if blocked:continue
        attempt_key=f"{ATTEMPT_PREFIX}{point}:{day}:{indicator}"
        previous=_previous(store,attempt_key,now)
        until=timestamp(previous.get("next_retry_at"))
        if until is not None and now<until:
            row.update(previous_outcome=previous.get("outcome"),
                       previous_reason_code=previous.get("reason_code"),
                       last_http_status=previous.get("http_status"),
                       previous_value_gwh_d=previous.get("value_gwh_d"),
                       previous_acquired_at=previous.get("acquired_at"),
                       next_retry_at=until.isoformat())
            continue
        def parser(raw,at,**kwargs):
            payload=json.loads(raw)
            if not isinstance(payload,dict):
                raise SourceSchemaError("Risposta ENTSOG non valida",code="schema_invalid_shape")
            if payload=={"message":"No result found"}:
                raise SourceSchemaError("Nessun record restituito dal provider; copertura non verificata",code="provider_error")
            records=payload.get("operationalData",payload.get("operationaldatas"))
            if not isinstance(records,list) or any(not isinstance(x,dict) or x.get("indicator")!=indicator for x in records):
                raise SourceSchemaError("Indicatore ENTSOG inatteso",code="scope_mismatch")
            return parse_point_page(raw,binding,day,day,at,**kwargs)
        try:
            page=retrieve(store,key=f"{CACHE_PREFIX}{point}:{day}:{indicator}",
                          name="ENTSOG · "+indicator,url=URL,
                          params={**params,"indicator":indicator,"offset":0,"limit":200},
                          parse=parser,ttl=timedelta(hours=12),refresh=refresh,
                          attempts=1,timeout=(5,READ_TIMEOUT),diagnostics=True,max_bytes=2_000_000)
        except SourceUnavailable as error:
            fields=acquisition_diagnostic_fields(error)
            code,status=fields["reason_code"],fields["http_status"]
            row.update(fields,outcome="no_observation" if code=="no_observation" else "deferred" if code=="deferred" else "failed")
            if store is not None:
                at=clock()
                _record(store,attempt_key,row,previous,at)
                embargo=throttle(store,saved,"entsog",at,fields)
            else:embargo=False
            blocked=embargo or status in (401,403,429) or code in ("rate_limit","access_denied") or "retry_after_seconds" in fields
            continue
        evidence=pagination_evidence({0:page})
        row.update(acquired_at=page["acquired"].isoformat(),cached=bool(page["cached"]),
                   pagination=evidence,pagination_verified=complete_point_pages({0:page}),
                   outcome="partial",reason_code=None)
        if page.get("failed"):
            fields=refresh_diagnostic_fields(page)
            row.update(fields,outcome="refresh_failed")
            embargo=throttle(store,saved,"entsog",clock(),fields) if store is not None else False
            blocked=embargo or fields["http_status"] in (401,403,429) or fields["reason_code"] in ("rate_limit","access_denied") or "retry_after_seconds" in fields
        elif page.get("no_observation"):
            row.update(outcome="no_observation",reason_code="no_observation")
        else:
            row["http_status"]=None if page["cached"] else 200
        records=page["records"]
        candidates=[o for o in records if o.indicator==indicator and o.gas_day==day
                    and exact_gas_day(day,o.period_from,o.period_to)]
        row["revisions"]=[dict(r) for o in records for r in o.revisions]
        if len(candidates)==1 and len(records)==1:
            o=candidates[0]
            row["published_at"]=o.observed_at
            row["quality"]=o.quality_status
            if o.quality_status=="valid" and o.value is not None and o.value>=0:
                row["value_gwh_d"]=str(o.value)
                if row["outcome"]=="partial":
                    row["outcome"]="available" if row["pagination_verified"] else "partial"
            elif row["reason_code"] is None:
                row["reason_code"]="conflicting_records" if o.quality_status=="conflict" else "no_observation" if o.value is None else "validation_or_unavailable"
        elif row["reason_code"] is None:
            row["reason_code"]="period_mismatch" if records else "no_observation"
        _record(store,attempt_key,row,previous,clock())
    return report
