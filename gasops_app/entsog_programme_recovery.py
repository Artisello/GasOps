"""Documentary single-day programme queries, separate from combined flow editions."""
from datetime import timedelta
import json

from .entsog import URL, _last_completed
from .entsog_network import query_params
from .italian_network_sources import parse_point_page, pagination_evidence, complete_point_pages
from .models import utc_now
from .public_data import (retrieve, SourceUnavailable, SourceSchemaError, NoObservation,
                          acquisition_diagnostic_fields, refresh_diagnostic_fields, network_allowed)
from .unit_period import exact_gas_day

INDICATORS=("Nomination","Renomination")
CACHE_PREFIX="entsog-programme-recovery-v1:"
REPORT="entsog_programme_recovery_report_v1"
ATTEMPT="entsog_programme_recovery_attempt_v1"


def recover(store,binding,day,*,now=None,refresh=False):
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
    blocked=not network_allowed()
    for indicator in INDICATORS:
        row={"outcome":"deferred","http_status":None,"reason_code":"deferred",
             "value_gwh_d":None,"acquired_at":None,"pagination_verified":False,
             "cached":False,"revisions":[]}
        report["services"][indicator]=row
        if blocked:continue
        def parser(raw,at,**kwargs):
            payload=json.loads(raw)
            if not isinstance(payload,dict):
                raise SourceSchemaError("Risposta ENTSOG non valida",code="schema_invalid_shape")
            records=payload.get("operationalData",payload.get("operationaldatas"))
            if not isinstance(records,list) or any(not isinstance(x,dict) or x.get("indicator")!=indicator for x in records):
                raise SourceSchemaError("Indicatore ENTSOG inatteso",code="scope_mismatch")
            return parse_point_page(raw,binding,day,day,at,**kwargs)
        try:
            page=retrieve(store,key=f"{CACHE_PREFIX}{point}:{day}:{indicator}",
                          name="ENTSOG · "+indicator,url=URL,
                          params={**params,"indicator":indicator,"offset":0,"limit":200},
                          parse=parser,ttl=timedelta(hours=12),refresh=refresh,
                          attempts=1,timeout=(5,20),diagnostics=True,max_bytes=2_000_000)
        except SourceUnavailable as error:
            fields=acquisition_diagnostic_fields(error)
            code,status=fields["reason_code"],fields["http_status"]
            row.update(fields,outcome="no_observation" if code=="no_observation" else "deferred" if code=="deferred" else "failed")
            blocked=status in (401,403,429) or "retry_after_seconds" in fields
            continue
        evidence=pagination_evidence({0:page})
        row.update(acquired_at=page["acquired"].isoformat(),cached=bool(page["cached"]),
                   pagination=evidence,pagination_verified=complete_point_pages({0:page}),
                   outcome="partial",reason_code=None)
        if page.get("failed"):
            fields=refresh_diagnostic_fields(page)
            row.update(fields,outcome="refresh_failed")
            blocked=fields["http_status"] in (401,403,429) or "retry_after_seconds" in fields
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
    return report
