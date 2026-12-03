"""Terna market-session forecasts. No use of realised future electricity."""
from datetime import date,datetime,time,timedelta,timezone
from hashlib import sha256
import json,re
import pandas as pd
from .data import ROME
from .terna_power import CATALOG,PORTAL,get_token,_json_request,_timestamp,number,TernaHTTPError,TernaBatchError,service_diagnostic
from .public_data import SourceSchemaError,SourceUnavailable
from .models import utc_now
from .entsog import _start

STATE="terna_forward_v1"
ATTEMPT="terna_forward_attempt_v1"
LOAD="https://api.terna.it/market/v1.0/input/forecast-load"
WIND="https://api.terna.it/generation/v2.0/wind-production-forecast"
DOCS={"load":CATALOG+"/market/Load_Forecast","wind":CATALOG+"/generation/Wind_Production_Forecast"}
SESSION="MSD1"
ZONES={
    "nord":"NORD","north":"NORD","centronord":"CNOR","centrenorth":"CNOR","cnor":"CNOR",
    "centrosud":"CSUD","centresouth":"CSUD","csud":"CSUD","sud":"SUD","south":"SUD",
    "calabria":"CALA","cala":"CALA","sicilia":"SICI","sicily":"SICI","sici":"SICI",
    "sardegna":"SARD","sardinia":"SARD","sard":"SARD"}
REQUIRED=set(ZONES.values())
MAX_BATCHES=400
MAX_BYTES=4_000_000


def stamp_local(value):
    if not isinstance(value,str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:00",value):
        raise SourceSchemaError("Timestamp di previsione non valido")
    dt=datetime.fromisoformat(value)
    # Wind has no offset in the documented contract: reject ambiguous and missing local times.
    a,b=dt.replace(tzinfo=ROME,fold=0),dt.replace(tzinfo=ROME,fold=1)
    if a.utcoffset()!=b.utcoffset() or a.astimezone(timezone.utc).astimezone(ROME).replace(tzinfo=None)!=dt:
        raise SourceSchemaError("Ora locale ambigua o inesistente")
    return a.astimezone(timezone.utc)


# Diagnostic vocabulary only, not a schema alias or authorization to use a value.
# Do not export arbitrary keys: provider objects could include identifiers.
_SHAPE_WORDS=set("""wind forecast forecasts forecasting prevision previsione previsioni prediction
production generation power energy quantity value amount volume load consumption mw mwh gw gwh kw kwh
reference publication published issue issued date time datetime timestamp offset tz timezone
session type zone area code name id bidding market delivery target start end period
day hour minute interval resolution cadence step duration version revision update updated
creation created actual expected estimated estimate net gross total average mean
eolic eolico eolica potenza produzione prevista previsto data italian italy
unit units measurement measure uom utc local status""".split())


def _schema_label(key):
    if not isinstance(key,str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,47}",key):
        return False
    # Handle snake_case and camelCase, including MW/MWh acronyms.
    split=re.sub(r"([a-z0-9])([A-Z])",r"\1_\2",key)
    return all(word.lower() in _SHAPE_WORDS for word in split.split("_"))


def _wind_shape(records):
    """Bounded structural metadata, never record values or arbitrary keys."""
    fields={}
    redacted=0
    truncated=False
    zones={z:0 for z in sorted(REQUIRED)}
    zones.update(national_label=0,unmapped=0,missing=0)
    for row in records:
        if not isinstance(row,dict):continue
        # A provider field name is only exposed if composed of approved words.
        for key,value in row.items():
            if not _schema_label(key):
                redacted+=1
                continue
            if key not in fields:
                if len(fields)>=32:
                    truncated=True
                    continue
                fields[key]={"present":0,"types":{}}
            typ=("null" if value is None else "boolean" if isinstance(value,bool)
                 else "number" if isinstance(value,(int,float)) else "string" if isinstance(value,str)
                 else "array" if isinstance(value,list) else "object" if isinstance(value,dict) else "other")
            counter=fields[key]
            counter["present"]+=1
            counter["types"][typ]=counter["types"].get(typ,0)+1
        zone=row.get("zone")
        if not isinstance(zone,str) or not zone.strip():
            zones["missing"]+=1
        else:
            normalized=re.sub(r"[^a-z]","",zone.lower())
            known=ZONES.get(normalized)
            if known:zones[known]+=1
            elif normalized in ("it","italia","italy","national","nazionale","total","totale"):
                zones["national_label"]+=1
            else:zones["unmapped"]+=1
    return {"fields":fields,"redacted_field_occurrences":redacted,
            "field_limit_reached":truncated,"zone_label_counts":zones}


def parse(payload,kind,first,last,acquired,*,evidence=None,civil_preview=None,wind_reference=None):
    """Strict MSD1 parser with bounded, value-free evidence from the same pass."""
    ev={} if evidence is None else evidence
    ev.update(schema="unverified",received=0,rejected_by_reason={},days=[])
    reasons=ev["rejected_by_reason"]
    def reject(reason):
        reasons[reason]=reasons.get(reason,0)+1
    if kind not in DOCS or not isinstance(payload,dict) or not isinstance(payload.get("result"),dict):
        ev["schema"]="invalid_envelope"
        raise SourceSchemaError("Risposta Terna non riconosciuta",code="schema_invalid_shape")
    if payload["result"].get("status")!="Completed":
        ev["schema"]="not_completed"
        raise SourceSchemaError("Risposta Terna non completata",code="invalid_status")
    required=("reference_date","date_tz","session_type","zone","load_MW") + (
        ("offset",) if kind=="load" else ("prevision_date","publication_date"))
    raw=payload.get("forecast_load")
    schema="documented_array"
    if not isinstance(raw,list):
        ev["schema"]="missing_or_invalid_array"
        others=[v for k,v in payload.items() if k!="forecast_load" and isinstance(v,list)]
        ev["other_array_count"]=len(others)
        # Wind's authenticated endpoint may use a different envelope key.
        # Only the single alternative array with the entire documented
        # record contract is eligible. No guessing a numeric field or unit.
        if kind=="wind" and len(others)==1 and "forecast_load" not in payload:
            candidate=others[0]
            if 0<len(candidate)<=24000:
                ev["alternate_array_records"]=len(candidate)
                known=(*required,"offset","wind_MW","production_MW","forecast_wind_MW")
                ev["alternate_known_field_counts"]={k:sum(isinstance(r,dict) and k in r for r in candidate) for k in known}
                ev["alternate_schema_shape"]=_wind_shape(candidate)
                from . import terna_wind_native as native
                if native.matches(candidate):
                    ev["schema"]="native_forecast_unit_unverified"
                    ev["native_wind_diagnostic"]=native.inspect(candidate,first,last,acquired,ZONES,reference=wind_reference,civil_preview=civil_preview)
                    if civil_preview:
                        ev["native_wind_diagnostic"]["civil_preview_available"]=True
                    raise SourceSchemaError("Eolico: giorno gas ed emissione da verificare",code="no_observation")
                if all(isinstance(r,dict) and set(required)<=set(r) for r in candidate):
                    raw=candidate
                    schema="alternate_array_documented_records"
        if not isinstance(raw,list):
            raise SourceSchemaError("Array previsioni Terna non riconosciuto",code="schema_missing_field")
    ev["received"]=len(raw)
    if not raw:
        ev["schema"]="empty_array"
        ev["availability"]="no_rows_returned"
        raise SourceSchemaError("Nessuna previsione restituita per la richiesta",code="no_observation")
    if len(raw)>24000:
        ev["schema"]="array_too_large"
        raise SourceSchemaError("Previsioni Terna oltre limite")
    ev["schema"]=schema
    ev["missing_fields"]={k:0 for k in required}
    ev["minute_counts"]={str(i):0 for i in (0,15,30,45)}
    hourly={}
    civil={}
    civil_invalid=set()
    civil_times=set()
    seen_times=set()
    start,end=_start(first),_start(last+timedelta(days=1))
    invalid=set()
    for row in raw:
        if not isinstance(row,dict):
            reject("record_shape");continue
        missing=[k for k in required if k not in row or row[k] is None or row[k]==""]
        if missing:
            for k in missing:ev["missing_fields"][k]+=1
            # Still retain the timestamp cadence when only the value or
            # publication metadata is missing, never downgrade to hourly.
            if any(k in missing for k in ("reference_date","date_tz","session_type","zone","offset") if k in required):
                reject("missing_field");continue
        if row.get("date_tz")!="Europe/Rome":
            reject("timezone");continue
        if row.get("session_type")!=SESSION:
            reject("session");continue
        zone=ZONES.get(re.sub(r"[^a-z]","",str(row.get("zone","")).lower()))
        if not zone:
            reject("zone");continue
        try:
            if kind=="load":
                t=_timestamp({"date":row["reference_date"],"date_tz":row["date_tz"],
                              "date_offset":row["offset"]},15)
            else:
                t=stamp_local(row["reference_date"])
                if t.astimezone(ROME).minute%15:
                    reject("interval_alignment");continue
        except (ValueError,TypeError,OverflowError):
            reject("reference_timestamp");continue
        civil_day=t.astimezone(ROME).date()
        if first<=civil_day<=last+timedelta(days=1):civil_times.add(t)
        in_window=start<=t<end
        if in_window:
            seen_times.add(t)
            minute=str(t.astimezone(ROME).minute)
            ev["minute_counts"][minute]+=1
        else:
            reject("outside_window")
        if missing:
            reject("missing_field");continue
        if kind=="wind":
            try:
                issue=stamp_local(row["prevision_date"])
                pub=date.fromisoformat(row["publication_date"])
            except (ValueError,TypeError,OverflowError):
                reject("publication_timestamp");continue
            if issue>acquired or pub>acquired.astimezone(ROME).date() or issue>t:
                reject("future_issue_or_publication");continue
        try:
            value=number(row["load_MW"])
            if value is None:
                reject("missing_value");continue
        except (ValueError,TypeError,ArithmeticError):
            reject("invalid_value");continue
        key=(t,zone)
        civil_day=t.astimezone(ROME).date()
        if first<=civil_day<=last+timedelta(days=1):
            if key in civil and civil[key]!=value:civil_invalid.add(key)
            civil[key]=value
        if not in_window:continue
        if key in hourly and hourly[key]!=value:invalid.add(key)
        hourly[key]=value
    for key in invalid:hourly.pop(key,None)
    ev["conflicting_slots"]=len(invalid)
    ev["accepted_zone_slots"]=len(hourly)
    for key in civil_invalid:civil.pop(key,None)
    # Civil-day coverage is a separate diagnostic: never an operational row.
    ev["civil_days"]=[]
    # A subhour observation anywhere in the bounded response establishes
    # a minimum cadence for this edition. Never downgrade a sparse day.
    response_minutes=15 if any(t.astimezone(ROME).minute for t in civil_times|seen_times) else 60
    ev["response_minutes"]=response_minutes if civil_times or seen_times else None
    for i in range((last-first).days+2):
        d=first+timedelta(days=i)
        a=datetime.combine(d,time.min,ROME).astimezone(timezone.utc)
        b=datetime.combine(d+timedelta(days=1),time.min,ROME).astimezone(timezone.utc)
        minutes=response_minutes
        slots=pd.date_range(a,b,freq=f"{minutes}min",inclusive="left")
        counts={z:sum((t,z) in civil for t in slots) for z in sorted(REQUIRED)}
        complete=all(n==len(slots) for n in counts.values())
        ev["civil_days"].append({"day":str(d),"minutes":minutes,"expected_slots_per_zone":len(slots),
            "valid_slots_by_zone":counts,"complete":complete,
            "coverage_state":"complete" if complete else "not_returned" if not any(counts.values()) else "partial"})
        if civil_preview is not None and kind=="load" and first<=d<=last and complete:
            # Separate local preview, never a gas-day archive entry. Require
            # an unambiguous cadence and a clean response (except window rows).
            if not (set(reasons)-{"outside_window"}) and not civil_invalid:
                value=sum(civil[t,z] for t in slots for z in REQUIRED)*minutes/60000
                civil_preview.append({"civil_day":str(d),"load_gwh":float(value),
                    "slots_per_zone":len(slots),"minutes":minutes,"zones":len(REQUIRED)})
    out=[]
    for day in pd.date_range(first,last):
        d=day.date()
        a,b=_start(d),_start(d+timedelta(days=1))
        minutes=response_minutes
        slots=pd.date_range(a,b,freq=f"{minutes}min",inclusive="left")
        in_day={t for t,z in hourly if a<=t<b}
        by_zone={z:sum((t,z) in hourly for t in slots) for z in sorted(REQUIRED)}
        prefix=[t for t in slots if t.astimezone(ROME).date()==d]
        suffix=[t for t in slots if t.astimezone(ROME).date()!=d]
        coverage={"day":str(d),"minutes":minutes,"expected_slots_per_zone":len(slots),
                  "valid_slots_by_zone":by_zone,"complete":False,
                  "same_civil_day_slots_per_zone":len(prefix),
                  "next_civil_day_slots_per_zone":len(suffix),
                  "same_civil_day_valid_by_zone":{z:sum((t,z) in hourly for t in prefix) for z in sorted(REQUIRED)},
                  "next_civil_day_valid_by_zone":{z:sum((t,z) in hourly for t in suffix) for z in sorted(REQUIRED)}}
        coverage["coverage_state"]=("not_returned" if not any(by_zone.values()) else
            "missing_next_civil_tail" if all(v==len(prefix) for v in coverage["same_civil_day_valid_by_zone"].values()) and
            not any(coverage["next_civil_day_valid_by_zone"].values()) else "partial")
        ev["days"].append(coverage)
        if in_day!=set(slots) or any(n!=len(slots) for n in by_zone.values()):continue
        val=sum(hourly[t,z] for t in slots for z in REQUIRED)*minutes/60000
        out.append({"day":d.isoformat(),"metric":kind,"gwh":float(val),"slots":len(slots),"minutes":minutes})
        coverage["complete"]=True
        coverage["coverage_state"]="complete"
    return out


def missing_next_civil_tail(evidence,last):
    """Identify the observed complete civil day / absent 00–06 tail pattern."""
    days=evidence.get("days",[])
    civil=evidence.get("civil_days",[])
    if not days or days[-1].get("day")!=str(last):return False
    tail=days[-1]
    current=next((x for x in civil if x["day"]==str(last)),None)
    return bool(current and current["complete"] and not tail["complete"]
                and tail["minutes"]==current["minutes"]
                and all(x==tail["same_civil_day_slots_per_zone"] for x in tail["same_civil_day_valid_by_zone"].values())
                and tail["next_civil_day_slots_per_zone"]>0
                and all(x==0 for x in tail["next_civil_day_valid_by_zone"].values())
                and all(x["complete"] for x in days[:-1])
                and not (set(evidence.get("rejected_by_reason",{}))-{"outside_window"})
                and not evidence.get("conflicting_slots"))

def validate(batch):
    if set(batch)!={"acquired","first","last","rows","session"} or batch["session"]!=SESSION:
        raise ValueError("Schema previsioni non valido")
    at=datetime.fromisoformat(batch["acquired"])
    first,last=date.fromisoformat(batch["first"]),date.fromisoformat(batch["last"])
    if at.tzinfo is None or not 0<=(last-first).days<7 or last>at.astimezone(ROME).date()+timedelta(days=2):
        raise ValueError("Intervallo non valido")
    seen=set()
    if not isinstance(batch["rows"],list) or not 1<=len(batch["rows"])<=14:
        raise ValueError("Copertura non valida")
    for r in batch["rows"]:
        if set(r)!={"day","metric","gwh","slots","minutes"}:raise ValueError("Record non valido")
        d=date.fromisoformat(r["day"])
        key=(d,r["metric"])
        if key in seen or not first<=d<=last or r["metric"] not in DOCS or r["minutes"] not in (15,60):
            raise ValueError("Record duplicato o non valido")
        seen.add(key)
        n=int((_start(d+timedelta(days=1))-_start(d)).total_seconds()/(60*r["minutes"]))
        if r["slots"]!=n or number(r["gwh"]) is None:raise ValueError("Copertura non valida")
    return batch


def digest(b):
    return sha256(json.dumps(b,sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()


def merge(old,new,now):
    items={}
    for b in [*old,*new]:
        validate(b)
        if datetime.fromisoformat(b["acquired"])>now:raise ValueError("Acquisizione futura")
        items[digest(b)]=b
    if len(items)>MAX_BATCHES:raise ValueError("Limite archivio raggiunto; esporta prima di svuotare.")
    return sorted(items.values(),key=lambda b:(datetime.fromisoformat(b["acquired"]),digest(b)))


def acquire(client,secret,first,last,now=None,clock=utc_now,*,service_records=None,extend_boundary=False,civil_preview=None,wind_reference=None,wind_preview=None):
    now=now or utc_now()
    if not 0<=(last-first).days<7 or last>now.astimezone(ROME).date()+timedelta(days=2):
        raise ValueError("Intervallo massimo 7 giorni, fino a D+2")
    # A caller may retain sanitized service outcomes even on partial success.
    diagnostics={} if service_records is None else service_records
    try:
        token=get_token(client,secret)
    except SourceUnavailable as error:
        diagnostics["OAuth"]=service_diagnostic("OAuth",now,error=error,
            outcome="deferred" if error.diagnostic_code=="deferred" else "failed",stage="oauth")
        raise TernaBatchError([str(error)],diagnostics) from None
    params={"dateFrom":first.strftime("%d/%m/%Y"),"dateTo":(last+timedelta(days=1)).strftime("%d/%m/%Y"),"sessionType":SESSION}
    rows=[];notes=[]
    for kind,url in (("load",LOAD),("wind",WIND)):
        service="Load Forecast" if kind=="load" else "Wind Production Forecast"
        evidence={}
        response_ok=False
        try:
            payload=_json_request("GET",url,params=params,headers={"Authorization":"Bearer "+token,"Accept":"application/json"})
            response_ok=True
            acquired=clock()
            preview=[]
            if kind=="wind" and wind_preview is not None:
                wind_preview.update(acquired=acquired.isoformat(),rows=preview)
            part=parse(payload,kind,first,last,acquired,evidence=evidence,
                       **({"civil_preview":preview} if (kind=="load" and civil_preview is not None) or (kind=="wind" and wind_preview is not None) else {}),
                       **({"wind_reference":wind_reference} if kind=="wind" and wind_reference is not None else {}))
            if kind=="load" and civil_preview is not None:
                civil_preview.update(acquired=acquired.isoformat(),rows=preview)
            # Explicit manual opt-in only, one additional load request when
            # the exact civil-boundary pattern is established. Do not splice
            # forecast editions or broaden the operational target window.
            if kind=="load" and extend_boundary and len(part)!=(last-first).days+1:
                evidence["boundary_retry"]={"outcome":"not_attempted","reason":
                    "horizon_limit" if last>now.astimezone(ROME).date()+timedelta(days=1)
                    else "missing_tail_pattern_not_established"}
            if (kind=="load" and extend_boundary and missing_next_civil_tail(evidence,last)
                    and last<=now.astimezone(ROME).date()+timedelta(days=1)):
                initial={k:v for k,v in evidence.items() if k!="boundary_retry"}
                extended={}
                try:
                    payload2=_json_request("GET",url,params={**params,"dateTo":(last+timedelta(days=2)).strftime("%d/%m/%Y")},headers={"Authorization":"Bearer "+token,"Accept":"application/json"})
                    extended_at=clock()
                    extended_preview=[]
                    replacement=parse(payload2,kind,first,last,extended_at,evidence=extended,
                        **({"civil_preview":extended_preview} if civil_preview is not None else {}))
                    if len(replacement)==(last-first).days+1:
                        part=replacement
                        if civil_preview is not None:
                            civil_preview.update(acquired=extended_at.isoformat(),rows=extended_preview)
                        evidence=extended
                        evidence["boundary_retry"]={"outcome":"complete","initial":initial}
                    else:
                        evidence["boundary_retry"]={"outcome":"incomplete","extended":extended}
                except (SourceUnavailable,ValueError,TypeError,KeyError) as error:
                    evidence["boundary_retry"]={"outcome":"failed","http_status":getattr(error,"http_status",getattr(error,"status",None)),
                        "reason_code":getattr(error,"diagnostic_code",None),"extended":extended}
                    if isinstance(error,TernaHTTPError) and error.status in (401,429):
                        diagnostics["Wind Production Forecast"]=service_diagnostic("Wind Production Forecast",now,outcome="deferred")
                if diagnostics.get("Wind Production Forecast",{}).get("outcome")=="deferred":
                    rows.extend(part)
                    diagnostics[service]=service_diagnostic(service,now,outcome="partial")
                    diagnostics[service]["forecast_diagnostic"]=evidence
                    notes.append(kind+": copertura incompleta; quota o autenticazione")
                    break
            if len(part)!=(last-first).days+1:notes.append(kind+": copertura zonale/temporale incompleta")
            rows.extend(part)
            diagnostics[service]=service_diagnostic(service,now,outcome="acquired" if len(part)==(last-first).days+1 else "partial")
        except (SourceUnavailable,SourceSchemaError) as error:
            notes.append(kind+": "+str(error))
            diagnostics[service]=service_diagnostic(service,now,error=error,outcome="deferred" if getattr(error,"diagnostic_code",None)=="deferred" else "failed")
            if response_ok:diagnostics[service]["http_status"]=200
            if evidence.get("native_wind_diagnostic",{}).get("civil_preview_available"):
                diagnostics[service]=service_diagnostic(service,now,outcome="partial")
                diagnostics[service]["civil_preview_available"]=True
                diagnostics[service]["reason_code"]="no_observation"
            if evidence:diagnostics[service]["forecast_diagnostic"]=evidence
            if isinstance(error,TernaHTTPError) and error.status in (401,429):
                if kind=="load":diagnostics["Wind Production Forecast"]=service_diagnostic("Wind Production Forecast",now,outcome="deferred")
                break
        except (ValueError,TypeError,KeyError) as error:
            notes.append(kind+": fonte non validabile")
            diagnostics[service]=service_diagnostic(service,now,error=error,outcome="failed")
            if response_ok:diagnostics[service]["http_status"]=200
        if evidence:diagnostics[service]["forecast_diagnostic"]=evidence
    if not rows:
        raise TernaBatchError(notes,diagnostics)
    return validate({"acquired":clock().isoformat(),"first":str(first),"last":str(last),"session":SESSION,"rows":rows}),notes



def probe_next_civil(client,secret,day,now=None,clock=utc_now,*,selected=("load","wind")):
    """Explicit, independent same-day query. No archive or forecast splicing.

    Return sanitized evidence plus local civil previews only. A 200 response
    with data for another date is not evidence that the requested day exists.
    """
    now=now or utc_now()
    if not selected or len(set(selected))!=len(selected) or not set(selected)<=set(DOCS):
        raise ValueError("Seleziona almeno un servizio valido.")
    target=day+timedelta(days=1)
    if not now.astimezone(ROME).date()<=target<=now.astimezone(ROME).date()+timedelta(days=2):
        raise ValueError("Il giorno civile successivo deve essere fra oggi e D+2.")
    result={"schema_version":1,"checked_at":now.isoformat(),"requested_civil_day":str(target),
            "query_mode":"same_day_bounds","session":SESSION,"services":{},
            "requested_services":list(selected),
            "operational_certification":False,"archive_modified":False}
    previews={}
    try:token=get_token(client,secret)
    except SourceUnavailable as error:
        result["services"]["OAuth"]=service_diagnostic("OAuth",now,error=error,
            outcome="deferred" if error.diagnostic_code=="deferred" else "failed",stage="oauth")
        return result,previews
    params={"dateFrom":target.strftime("%d/%m/%Y"),"dateTo":target.strftime("%d/%m/%Y"),"sessionType":SESSION}
    for kind,url in (("load",LOAD),("wind",WIND)):
        if kind not in selected:continue
        service="Load Forecast" if kind=="load" else "Wind Production Forecast"
        evidence={};preview=[];response_ok=False
        error=None
        try:
            payload=_json_request("GET",url,params=params,headers={"Authorization":"Bearer "+token,"Accept":"application/json"})
            response_ok=True
            acquired=clock()
            try:
                parse(payload,kind,target,target,acquired,evidence=evidence,civil_preview=preview)
            except SourceSchemaError as exc:
                # The native wind parser deliberately does not produce
                # operational rows even when its civil preview is usable.
                error=exc
            if preview:
                previews[kind]={"acquired":acquired.isoformat(),"rows":preview}
        except (SourceUnavailable,ValueError,TypeError,KeyError) as exc:
            error=exc
        outcome="acquired" if preview else "partial" if response_ok and error is None else "failed"
        record=service_diagnostic(service,now,outcome=outcome,error=error if not preview else None)
        if response_ok:record["http_status"]=200
        record["civil_preview_available"]=bool(preview)
        if evidence:record["forecast_diagnostic"]=evidence
        result["services"][service]=record
        if isinstance(error,TernaHTTPError) and error.status in (401,429):
            if kind=="load" and "wind" in selected:result["services"]["Wind Production Forecast"]=service_diagnostic("Wind Production Forecast",now,outcome="deferred")
            break
    return result,previews


def paired(batch):
    by={}
    for r in batch["rows"]:by.setdefault(r["day"],{})[r["metric"]]=r["gwh"]
    return [{"day":d,**v,"load_minus_wind_gwh":v["load"]-v["wind"]} for d,v in sorted(by.items()) if set(v)==set(DOCS)]


def outlook(state,now):
    today=now.astimezone(ROME).date().isoformat()
    eligible=[b for b in state.get(STATE,[]) if timedelta(0)<=now-datetime.fromisoformat(b["acquired"])<=timedelta(hours=24)]
    # Latest acquisition containing forward data. Do not silently use earlier run.
    if not eligible:return None
    b=eligible[-1]
    by={}
    for r in b["rows"]:
        if r["day"]>=today:by.setdefault(r["day"],{})[r["metric"]]=r["gwh"]
    points=[{"day":d,**v,**({"load_minus_wind_gwh":v["load"]-v["wind"]} if set(v)==set(DOCS) else {})} for d,v in sorted(by.items())]
    if not points:return None
    return {"id":"terna_forward","source":"Terna · MSD1","url":PORTAL,"horizon":2,
        "from":points[0]["day"],"to":points[-1]["day"],"n":len(points),"acquired":b["acquired"],"points":points,
        "limitation":"Carico meno eolico previsto, non residual load completo; niente fotovoltaico, import o altre fonti. Metriche disponibili anche separatamente; proxy soltanto su coppie complete. Dati zonali completi, timestamp assunti inizio intervallo; versioni all'acquisizione."}


def join_forward(samples,batches,asof,*,metrics=("load","wind")):
    """Only captured versions at or before each Snam origin 15:00 cutoff."""
    if not metrics or len(set(metrics))!=len(metrics) or not set(metrics)<=set(DOCS):
        raise ValueError("Seleziona previsioni elettriche valide.")
    rows=[]
    grouped={}
    for b in batches:
        validate(b)
        at=datetime.fromisoformat(b["acquired"]).astimezone(ROME).replace(tzinfo=None)
        if at>asof:continue
        by={}
        for r in b["rows"]:
            if r["metric"] in metrics:by.setdefault(r["day"],{})[r["metric"]]=r["gwh"]
        for day,values in by.items():
            if set(values)==set(metrics):grouped.setdefault(day,[]).append((at,digest(b),values))
    for target,r in samples.iterrows():
        cutoff=r.origin+pd.Timedelta(15, unit="h")
        eligible=[x for x in grouped.get(target.date().isoformat(),[]) if x[0]<=cutoff]
        if not eligible:continue
        newest=max(x[0] for x in eligible)
        same=[x for x in eligible if x[0]==newest]
        if len({tuple(x[2][m] for m in metrics) for x in same})!=1:continue
        at,key,v=sorted(same,key=lambda x:x[1])[0]
        rows.append({"target":target,"power_day":target.date().isoformat(),"power_acquired":at.isoformat(),"power_sha256":key,
                     **{"forward_"+m:v[m] for m in metrics}})
    cols=["forward_"+m for m in metrics]
    if not rows:return samples.assign(**{k:float("nan") for k in cols}),cols
    return samples.join(pd.DataFrame(rows).set_index("target")),cols
