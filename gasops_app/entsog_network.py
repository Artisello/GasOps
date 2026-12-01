"""Daily transport data for one explicit ENTSOG operator-point-direction."""
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from .unit_period import convert_prefix
from decimal import Decimal, InvalidOperation
import json
import re

from .entsog import URL, SOURCE, gas_timestamp, _start, _last_completed, READ_TIMEOUT
from .public_data import retrieve, SourceSchemaError, SourceUnavailable, acquisition_diagnostic_fields
from .models import utc_now

MANUAL = "https://transparency.entsog.eu/api/archiveDirectories/8/api-manual/ENTSOG_TP_API_UserManual_v3.0.pdf"
TERMS = "https://transparency.entsog.eu/pdf/Terms_and_Conditions_of_Use.pdf"
CATALOG = "https://transparency.entsog.eu/api/v1/operatorpointdirections.csv"
PRESET_REFERENCE = "https://energy-desk-two.vercel.app/data?commodity=natgas"
# Candidate mapping from third-party catalogue; live identity must be checked.
PRESETS = {"Mazara del Vallo (SRG, ingresso)": "IT-TSO-0001ITP-00093entry",
           "Melendugno (SRG, ingresso)": "IT-TSO-0001ITP-00008entry"}
PRODUCTION_POINT="IT-TSO-0001PRD-00154entry"
PRODUCTION_LABEL="Produzione immessa SRG · aggregato ENTSOG (da verificare)"
INDICATORS = ("Physical Flow", "Nomination", "Renomination", "Allocation",
              "Firm Technical", "Firm Booked", "Firm Available")
NAMES = dict(zip(INDICATORS, ("Flusso fisico", "Nomina", "Rinomina", "Allocazione",
                            "Capacità tecnica firm", "Capacità prenotata firm",
                            "Capacità disponibile firm"), strict=True))
LIMIT = 500
SCALE = Decimal("1000000")


@dataclass(frozen=True)
class NetworkResult:
    point: str
    labels: tuple
    first: date
    last: date
    rows: tuple
    acquired: datetime
    cached: bool
    failed: bool
    metadata_warning: bool
    diagnostic: tuple[str, ...] = ()

    @property
    def credit(self):
        return f"ENTSOG TP Transport Data {self.acquired.astimezone(timezone.utc):%d-%m-%Y} {SOURCE}"


def check_point(point):
    if not isinstance(point,str) or not re.fullmatch(r"[A-Z]{2}-TSO-\d{4}(?:ITP|LNG|UGS|PRD)-\d{5}(?:entry|exit)",point):
        raise SourceSchemaError("Usa una chiave operatore-punto-direzione dal catalogo ENTSOG.")
    return point


def query_params(point, first, last):
    check_point(point)
    if not isinstance(first,date) or not isinstance(last,date) or not 0 <= (last-first).days < 31:
        raise SourceSchemaError("Seleziona da 1 a 31 giorni gas.")
    return {"pointDirection":point,"from":first.isoformat(),"to":last.isoformat(),
            "indicator":",".join(INDICATORS),"periodType":"day","timeZone":"CET","limit":LIMIT}


def _meta_int(meta, field, default=None):
    value=meta.get(field,default)
    if value is None:
        return None
    if isinstance(value,bool) or not re.fullmatch(r"\d{1,10}",str(value)):
        raise SourceSchemaError("Metadati ENTSOG non validi.")
    return int(value)


def _amount(item):
    flag=str(item.get("isNA",False)).lower()
    if flag not in ("true","false","1","0","none",""):
        raise SourceSchemaError("Flag N/A ENTSOG non riconosciuto.")
    value=item.get("value")
    if flag in ("true","1") or value is None or value=="":
        return None
    if isinstance(value,bool):
        raise SourceSchemaError("Valore ENTSOG non valido.")
    try:
        amount=Decimal(str(value))
    except InvalidOperation as exc:
        raise SourceSchemaError("Valore ENTSOG non numerico.") from exc
    if not amount.is_finite() or abs(amount)>Decimal("1e15"):
        raise SourceSchemaError("Valore ENTSOG fuori limite.")
    # Preserve signs; negative rates are visible but not used in utilization ratios.
    return amount


def parse_network(payload, point, first, last, acquired, *, cached=False, failed=False, requested=INDICATORS):
    query_params(point,first,last)
    if not isinstance(payload,dict):
        raise SourceSchemaError("Risposta ENTSOG non valida.")
    items=payload.get("operationalData",payload.get("operationaldatas"))
    if not isinstance(items,list) or not items:
        raise SourceSchemaError("Nessun record ENTSOG restituito.")
    if len(items)>=LIMIT:
        raise SourceSchemaError("Limite record raggiunto: riduci il periodo.")
    meta=payload.get("meta") or {}
    if not isinstance(meta,dict):
        raise SourceSchemaError("Metadati ENTSOG non validi.")
    count,total,offset,limit=(_meta_int(meta,k,d) for k,d in
                             (("count",None),("total",None),("offset",0),("limit",LIMIT)))
    if offset!=0 or (count is not None and count!=len(items)) or (total is not None and total<len(items)) or (limit is not None and limit<=len(items)):
        raise SourceSchemaError("Conteggi o pagina ENTSOG incoerenti.")
    warning=count is None or total is None or total!=len(items)
    groups={}
    labels=set()
    required={"operatorKey","pointKey","directionKey","indicator","periodType","unit","periodFrom","periodTo"}
    for item in items:
        if not isinstance(item,dict) or not required<=item.keys():
            raise SourceSchemaError("Campi ENTSOG obbligatori assenti.")
        identity="".join(str(item[k]) for k in ("operatorKey","pointKey","directionKey"))
        if identity.lower()!=point.lower() or item["indicator"] not in requested or str(item["periodType"]).lower()!="day":
            raise SourceSchemaError("Punto, indicatore o granularità inattesi.")
        if str(item["unit"]).strip().lower()!="kwh/d":
            raise SourceSchemaError("Unità imprevista: atteso kWh/d.")
        day,start,naive=gas_timestamp(item["periodFrom"])
        end_day,end,end_naive=gas_timestamp(item["periodTo"])
        if end_day!=day+timedelta(days=1) or end!=_start(end_day) or start!=_start(day):
            raise SourceSchemaError("Intervallo non allineato al giorno gas.")
        if not first<=day<=last:
            continue
        label=(str(item.get("operatorLabel") or "")[:100],str(item.get("pointLabel") or "")[:100])
        if any(label):
            labels.add(label)
        key=(day,item["indicator"])
        group=groups.setdefault(key,{"values":set(),"status":set(),"naive":False,"last_updates":set(),"revisions":[]})
        amount=_amount(item)
        group["values"].add(amount)
        status=str(item.get("flowStatus") or "non indicato")[:80]
        group["status"].add(status)
        group["naive"]|=naive or end_naive
        stamp=item.get("lastUpdateDateTime",item.get("lastUpdateDate"))
        if stamp:
            group["last_updates"].add(str(stamp)[:80])
        revision={"value":str(convert_prefix(amount,"kWh/d","GWh/d")) if amount is not None else None,"observed_at":str(stamp) if stamp else None,
            "source_id":str(item.get("id")) if item.get("id") else None,"publication_status":status,
            "quality_status":"valid" if amount is not None else "N/A",
            "source_period_from":item["periodFrom"],"source_period_to":item["periodTo"]}
        if revision not in group["revisions"]:group["revisions"].append(revision)
    records=[]
    for i in range((last-first).days+1):
        day=first+timedelta(days=i)
        for indicator in INDICATORS:
            group=groups.get((day,indicator))
            values=group["values"] if group else set()
            value=next(iter(values)) if len(values)==1 else None
            status="conflitto" if len(values)>1 else "assente" if group is None else "N/A" if value is None else "valido"
            records.append({"gas_day":day.isoformat(),"indicator":indicator,"value_kwh_d":value,
                            "value_gwh_d":convert_prefix(value,"kWh/d","GWh/d") if value is not None else None,
                            "quality":status,"flow_status":" | ".join(sorted(group["status"])) if group else "",
                            "source_updates":" | ".join(sorted(group["last_updates"])) if group else "",
                            "retrieved_at":acquired.isoformat(),
                            "source_ids":tuple(dict.fromkeys(r["source_id"] for r in group["revisions"] if r["source_id"])) if group else (),
                            "revisions":tuple(group["revisions"]) if group else (),
                            "timestamp_assumed":bool(group and group["naive"])})
    if not any(r["value_kwh_d"] is not None for r in records):
        raise SourceSchemaError("Nessuna osservazione numerica valida nel periodo.")
    return NetworkResult(point,tuple(sorted(labels)),first,last,tuple(records),acquired,cached,failed,warning)


def load_network(store,point,first,last,*,now=None):
    now=now or utc_now()
    params=query_params(point,first,last)
    if last>_last_completed(now):
        raise SourceSchemaError("Seleziona solo giorni gas conclusi.")
    def get(indicators, suffix=""):
        def parser(text,when,**kwargs):
            return parse_network(json.loads(text),point,first,last,when,requested=indicators,**kwargs)
        return retrieve(store,key=f"entsog-network-v1:{point}:{first}:{last}{suffix}",name="ENTSOG Network",
                        url=URL,parse=parser,ttl=timedelta(hours=12),
                        params={**params,"indicator":",".join(indicators)},
                        attempts=1,timeout=(5,READ_TIMEOUT),diagnostics=True,max_bytes=2_000_000)
    try:
        return get(INDICATORS)
    except SourceUnavailable as primary:
        # A failed multi-indicator query must not prevent retrieving published
        # flows. At most two narrower retries; do not retry provider throttling.
        fields=acquisition_diagnostic_fields(primary)
        if fields["http_status"] in (401,403,429) or fields["reason_code"] in ("access_denied","rate_limit") or "retry_after_seconds" in fields:
            raise
        valid=[]
        diagnostics=["Richiesta complessiva: "+str(primary)]
        for indicators,suffix,label in ((INDICATORS[:4],":flows","Flussi e programmi"),
                                        (INDICATORS[4:],":capacity","Capacità firm")):
            try:
                valid.append((indicators,get(indicators,suffix)))
            except SourceUnavailable as error:
                diagnostics.append(label+": "+str(error))
                fields=acquisition_diagnostic_fields(error)
                if fields["http_status"] in (401,403,429) or fields["reason_code"] in ("access_denied","rate_limit") or "retry_after_seconds" in fields:
                    break
        if not valid:
            raise SourceUnavailable(" · ".join(diagnostics)) from None
        # Every result has the same fully validated point and period; merge
        # disjoint indicators. Keep missing cells from the original grid.
        return combine_results(valid,diagnostic=diagnostics)


def combine_results(parts, *, diagnostic=()):
    """Same-point disjoint indicator responses, including already cached parts."""
    reference=parts[0][1]
    if any((r.point,r.first,r.last)!=(reference.point,reference.first,reference.last) for _,r in parts):
        raise ValueError("Estrazioni ENTSOG non confrontabili")
    mapped={(row["gas_day"],row["indicator"]):row for indicators,result in sorted(parts,key=lambda p:p[1].acquired)
            for row in result.rows if row["indicator"] in indicators}
    return replace(reference,rows=tuple(mapped.get((row["gas_day"],row["indicator"]),row) for row in reference.rows),
        labels=tuple(sorted({label for _,result in parts for label in result.labels})),
        acquired=min(result.acquired for _,result in parts),cached=any(result.cached for _,result in parts),
        failed=any(result.failed for _,result in parts),metadata_warning=True,diagnostic=tuple(diagnostic))


def as_snapshot(result, network):
    """Project the existing desk result into the map's Observation/Snapshot model.

    Older desk results retain publication strings but not original record IDs.
    Their official point key remains the source locator, never a geographic ID.
    """
    from .italian_network import Observation, verified_bindings
    from .italian_network_sources import Snapshot, timestamp
    check_point(result.point)
    binding=next((b for b in verified_bindings(network) if b.point_direction==result.point),None)
    records=[]
    for row in result.rows:
        day=date.fromisoformat(row["gas_day"])
        if row["indicator"] not in INDICATORS or not result.first<=day<=result.last:
            raise SourceSchemaError("Riga ENTSOG fuori estrazione")
        updates=tuple(filter(None,str(row.get("source_updates") or "").split(" | ")))
        published=timestamp(updates[0]).isoformat() if len(updates)==1 else None
        quality={"valido":"valid","conflitto":"conflict","assente":"missing","N/A":"N/A"}.get(row["quality"],"unaligned")
        if row.get("timestamp_assumed"):quality="unaligned"
        start,stop=_start(day),_start(day+timedelta(days=1))
        amount=row.get("value_gwh_d")
        value=Decimal(str(amount)) if amount is not None else None
        ids=row.get("source_ids",())
        records.append(Observation(binding.infrastructure_id if binding else "",result.point,row["indicator"],value,
            "GWh/d",start,stop,day,timestamp(row["retrieved_at"]) if row.get("retrieved_at") else result.acquired,published,"ENTSOG TP Transport Data",SOURCE,
            row.get("source_id") or (ids[0] if len(ids)==1 else result.point),quality,row.get("flow_status") or "Non indicato",
            tuple(row.get("revisions",())),source_period_from=start.isoformat(),source_period_to=stop.isoformat()))
    reasons=[]
    if result.metadata_warning:reasons.append("desk_metadata_unverified")
    if len(result.labels)!=1 or not all(result.labels[0]):reasons.append("desk_label_unverified")
    return Snapshot(result.point,tuple(records),result.first,result.last,result.acquired,
                    result.cached,result.failed,bool(reasons),tuple(result.diagnostic),partial_reasons=tuple(reasons))


def daily_metrics(result):
    """Reported same-point comparisons only; no participant imbalance/cross-point sum."""
    days={}
    for row in result.rows:
        days.setdefault(row["gas_day"],{})[row["indicator"]]=row["value_gwh_d"]
    output=[]
    for day,v in sorted(days.items()):
        flow,nom,ren,alloc,tech,booked,available=(v[ind] for ind in INDICATORS)
        def difference(a,b):
            return a-b if a is not None and b is not None else None
        def ratio(a,b):
            return Decimal(100)*a/b if a is not None and a>=0 and b is not None and b>0 else None
        output.append({"gas_day":day,**v,"flow_minus_nomination":difference(flow,nom),
                       "flow_minus_renomination":difference(flow,ren),
                       "allocation_minus_flow":difference(alloc,flow),
                       "technical_utilization_pct":ratio(flow,tech),
                       "booked_technical_pct":ratio(booked,tech)})
    return output


def export_csv(result):
    from .operational_sources import attributed_csv
    import pandas as pd
    fields=("point_direction","gas_day","indicator","value_kwh_d","value_gwh_d","quality",
            "flow_status","source_updates","timestamp_assumed","extracted_at","source","retrieved_at","source_ids","revisions")
    rows=[]
    for row in result.rows:
        rows.append({**{field:row.get(field) for field in fields},"point_direction":result.point,
            "extracted_at":result.acquired.isoformat(),"source":result.credit,
            "retrieved_at":row.get("retrieved_at") or result.acquired.isoformat(),
            "source_ids":json.dumps(row.get("source_ids",()),ensure_ascii=False),
            "revisions":json.dumps(row.get("revisions",()),ensure_ascii=False,default=str)})
    return attributed_csv({"frame":pd.DataFrame(rows,columns=fields)},per_row_source=True)


def load_programmes(store,point,first,last,*,now=None,refresh=False):
    """Bounded requests for published nomination/renomination only."""
    from .data import ROME
    now=now or utc_now()
    today=now.astimezone(ROME).date()
    if not today<=first<=last<=today+timedelta(days=2):
        raise SourceSchemaError("Programmi: da oggi a D+2.")
    params=query_params(point,first,last)
    params["indicator"]="Nomination,Renomination"
    def parser(text,when,**kwargs):
        payload=json.loads(text)
        if not isinstance(payload,dict):raise SourceSchemaError("Risposta non valida")
        rows=payload.get("operationalData",payload.get("operationaldatas"))
        if not isinstance(rows,list) or any(not isinstance(r,dict) or r.get("indicator") not in ("Nomination","Renomination") for r in rows):
            raise SourceSchemaError("Indicatore non richiesto")
        return parse_network(payload,point,first,last,when,**kwargs)
    return retrieve(store,key=f"entsog-programmes-v1:{point}:{first}:{last}",name="ENTSOG programmes",
                    url=URL,parse=parser,ttl=timedelta(hours=2),refresh=refresh,params=params,
                    attempts=1,timeout=(5,READ_TIMEOUT),diagnostics=True,max_bytes=2_000_000)


def production_catalog_match(catalog):
    """Exact identity from the retained official OPD extract, not national coverage."""
    matches=[r for r in catalog.get("rows",()) if
             "".join(str(r.get(k,"")) for k in ("operatorKey","pointKey","directionKey"))==PRODUCTION_POINT]
    return (len(matches)==1 and matches[0].get("pointLabel")=="IT - Indigenous Production"
            and matches[0].get("tSOCountry")=="IT"
            and matches[0].get("pointType")=="Aggregated production point - TP"
            and matches[0].get("hasData") is True and matches[0].get("isInvalid") is False
            and PRODUCTION_POINT not in catalog.get("conflicts",()))


def load_production_candidate(store,catalog,first,last,*,now=None):
    """One explicit, bounded Physical Flow request, separate from the national balance."""
    now=now or utc_now()
    if not production_catalog_match(catalog):
        raise SourceSchemaError("Identità aggregato produzione non verificata nel catalogo conservato.")
    if not 0<=(last-first).days<14 or last>_last_completed(now):
        raise SourceSchemaError("Produzione: seleziona da 1 a 14 giorni gas conclusi.")
    from .italian_network_sources import parse_point_page,complete_point_pages
    from types import SimpleNamespace
    from .entsog_publication import classify
    binding=SimpleNamespace(point_direction=PRODUCTION_POINT,infrastructure_id="")
    params={**query_params(PRODUCTION_POINT,first,last),"indicator":"Physical Flow","limit":200,"offset":0}
    def parser(text,when,*,cached=False,failed=False):
        result=parse_point_page(text,binding,first,last,when,cached=cached,failed=failed)
        if any(o.indicator!="Physical Flow" for o in result["records"]):
            raise SourceSchemaError("Indicatore produzione inatteso.")
        return result
    page=retrieve(store,key=f"entsog-production-candidate-v1:{first}:{last}",name="ENTSOG produzione SRG",
                  url=URL,parse=parser,params=params,ttl=timedelta(hours=12),attempts=1,
                  timeout=(5,READ_TIMEOUT),diagnostics=True,max_bytes=2_000_000)
    at=page["acquired"]
    if at.utcoffset() is None or at>now:
        # now is the request start in the app; the real response can have a
        # later acquisition timestamp. Check against the actual completion clock.
        if at.utcoffset() is None or at>utc_now():
            raise SourceSchemaError("Acquisizione produzione futura o senza offset.")
    rows=[]
    for i in range((last-first).days+1):
        day=first+timedelta(days=i)
        start,stop=_start(day),_start(day+timedelta(days=1))
        candidates=[o for o in page["records"] if o.period_from<stop and o.period_to>start]
        value=None;reason="missing_or_conflicting";status=None;published=None;source_id=None
        if len(candidates)==1:
            o=candidates[0]
            status=classify(o.indicator,o.publication_status)
            published=o.observed_at;source_id=o.source_id
            try:
                from .italian_network_sources import timestamp
                t=timestamp(published)
            except (ValueError,TypeError,AttributeError,SourceSchemaError):t=None
            if (o.gas_day==day and (o.period_from,o.period_to)==(start,stop)
                and o.quality_status=="valid" and o.value is not None and o.value>=0
                and t is not None and stop<=t<=o.retrieved_at and status in ("confirmed","provisional")):
                value=str(o.value);reason="candidate_only"
        rows.append({"gas_day":str(day),"value_gwh_d":value,"publication_class":status,
                     "published_at":published,"source_id":source_id,"reason":reason})
    return {"point":PRODUCTION_POINT,"scope":"Aggregato ENTSOG SRG, copertura nazionale non verificata",
            "source_url":SOURCE,"first":str(first),"last":str(last),"acquired":at.isoformat(),
            "cached":bool(page["cached"]),"failed":bool(page["failed"]),
            "pagination_verified":complete_point_pages({0:page}),
            "payload_sha256":page["payload_sha256"],"national_qualified":False,
            "rows":rows,"valid":sum(r["value_gwh_d"] is not None for r in rows),"expected":len(rows),
            "reason_code":page.get("refresh_reason_code"),"http_status":page.get("refresh_http_status")}
