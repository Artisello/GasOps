"""Opt-in comparison of Piombino and Ravenna, not an outage certification."""
from datetime import timedelta
import json
from time import sleep

from .entsog import URL,_last_completed,READ_TIMEOUT
from .entsog_network import query_params
from .event_recovery import PIOMBINO,provider_paused,provider_retry_at,throttle
from .italian_network import verified_bindings
from .italian_network_events import INTERRUPTIONS_URL,parse_interruptions,interruption_record_issue
from .italian_network_sources import load_catalog,parse_point_page,complete_point_pages
from .models import utc_now
from .public_data import (retrieve,SourceUnavailable,SourceSchemaError,
                          acquisition_diagnostic_fields,refresh_diagnostic_fields,network_allowed)

CONTROL="IT-TSO-0001LNG-00082entry"
PREFIX="entsog-piombino-probe-v1:"
REPORT="piombino_probe_report_v1"
ATTEMPT="piombino_probe_attempt_v1"


def _identity(binding,catalog):
    if catalog is None:return False
    return sum(r.get("operatorKey")==binding.operator_id and r.get("pointKey")==binding.external_id
               and r.get("directionKey")==binding.direction and r.get("pointLabel")==binding.expected_label
               and r.get("hasData") is True and r.get("isInvalid") is False
               for r in catalog["rows"])==1 and binding.point_direction not in catalog.get("conflicts",())


def probe(store,network,day,*,now=None,pause=sleep,clock=utc_now):
    from .operational_acquisition import journal
    now=now or clock()
    if not _last_completed(now)-timedelta(days=89)<=day<=_last_completed(now):
        raise SourceSchemaError("Seleziona un giorno gas concluso negli ultimi 90 giorni.")
    bindings={b.point_direction:b for b in verified_bindings(network)}
    if not {PIOMBINO,CONTROL}<=bindings.keys():
        raise SourceSchemaError("Mapping Piombino/Ravenna non verificato.")
    saved=journal(store)
    report={"gas_day":str(day),"checked_at":now.isoformat(),"services":{},
            "outage_certified":False,"conclusion":"unverified"}
    blocked=not network_allowed() or provider_paused(saved,"entsog",now)
    def call(name,loader):
        nonlocal blocked
        row={"outcome":"deferred","http_status":None,"reason_code":"deferred"}
        report["services"][name]=row
        current=journal(store)
        if provider_paused(current,"entsog",max(now,clock())):
            blocked=True
            until=provider_retry_at(current,"entsog")
            row["next_retry_at"]=until.isoformat() if until else None
        if blocked:return None
        if len(report["services"])>1:pause(0.5)
        try:
            result=loader()
        except SourceUnavailable as error:
            row.update(acquisition_diagnostic_fields(error),outcome="failed")
            embargo=throttle(store,saved,"entsog",clock(),row)
            blocked=embargo or row["http_status"] in (401,403,429)
            return None
        row.update(acquired_at=result["acquired"].isoformat(),cached=bool(result["cached"]),
                   reason_code=None,outcome="available",http_status=None if result["cached"] else 200)
        if result.get("failed"):
            row.update(refresh_diagnostic_fields(result),outcome="refresh_failed")
            embargo=throttle(store,saved,"entsog",clock(),row)
            blocked=embargo or row["http_status"] in (401,403,429)
        return result

    catalog=call("Catalogo",lambda:load_catalog(store,refresh=True))
    for point in (PIOMBINO,CONTROL):
        binding=bindings[point]
        report.setdefault("identity",{})[point]=_identity(binding,catalog)
    if not report["identity"][PIOMBINO] or catalog.get("failed") or catalog.get("cached"):
        report["conclusion"]="catalog_identity_unverified"
        return report
    binding=bindings[PIOMBINO]
    def physical():
        def parse(raw,at,**kwargs):
            payload=json.loads(raw)
            rows=payload.get("operationalData",payload.get("operationaldatas")) if isinstance(payload,dict) else None
            if not isinstance(rows,list) or any(not isinstance(r,dict) or r.get("indicator")!="Physical Flow" for r in rows):
                raise SourceSchemaError("Indicatore non richiesto",code="scope_mismatch")
            return parse_point_page(raw,binding,day,day,at,**kwargs)
        return retrieve(store,key=PREFIX+f"{day}:flow",name="ENTSOG Piombino Physical Flow",
            url=URL,params={**query_params(PIOMBINO,day,day),"indicator":"Physical Flow","limit":200,"offset":0},
            parse=parse,ttl=timedelta(hours=12),refresh=True,attempts=1,timeout=(5,READ_TIMEOUT),
            diagnostics=True,max_bytes=2_000_000)
    flow=call("Piombino · flusso fisico",physical)
    if flow is not None:
        report["services"]["Piombino · flusso fisico"].update(
            pagination_verified=complete_point_pages({0:flow}),
            valid_records=sum(o.gas_day==day and o.quality_status=="valid" and o.value is not None
                              for o in flow["records"]))
    def events(b):
        return retrieve(store,key=PREFIX+f"{day}:{b.point_direction}:events",
            name="ENTSOG · verifica interruzioni",url=INTERRUPTIONS_URL,
            params={"operatorKey":b.operator_id,"pointKey":b.external_id,"directionKey":b.direction,
                    "from":str(day),"to":str(day+timedelta(days=1)),"limit":200,"timeZone":"CET"},
            parse=lambda raw,at,**kw:parse_interruptions(raw,at,b,day,day,**kw),
            ttl=timedelta(hours=12),refresh=True,attempts=1,timeout=(5,READ_TIMEOUT),
            diagnostics=True,max_bytes=2_000_000)
    for name,point in (("Piombino · interruzioni",PIOMBINO),("Ravenna · interruzioni",CONTROL)):
        if not report["identity"][point]:continue
        item=call(name,lambda:events(bindings[point]))
        if item is not None:
            issues=[interruption_record_issue(r,bindings[point],item["acquired"],max(now,clock())) for r in item["records"]]
            report["services"][name].update(received_records=item["received_records"],
                reported_total=item["reported_total"],pagination_verified=item["partial"] is False,
                record_issues=sorted({issue for issue in issues if issue}),
                verified_records=sum(issue is None for issue in issues),
                positive_records=sum(r["value"] is not None and r["value"]>0 for r in item["records"]))
    rows=report["services"]
    target=rows.get("Piombino · interruzioni",{})
    control=rows.get("Ravenna · interruzioni",{})
    physical_row=rows.get("Piombino · flusso fisico",{})
    if target.get("http_status")==404 and control.get("outcome")=="available" and control.get("http_status")==200 and physical_row.get("outcome")=="available" and physical_row.get("http_status")==200:
        report["conclusion"]="point_or_endpoint_specific_404"
    elif target.get("outcome")=="available" and target.get("http_status")==200:
        report["conclusion"]="target_responded"
    elif target.get("http_status")==404 and control.get("http_status")==404:
        report["conclusion"]="shared_endpoint_404"
    return report
