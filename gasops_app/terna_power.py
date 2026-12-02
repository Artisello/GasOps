"""Terna power context: annual observed statistics and opt-in hourly data.
All joined series use an explicit [06:00,06:00) gas-day label convention.
"""
from datetime import date, datetime, timedelta, timezone
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from time import monotonic
from decimal import Decimal, InvalidOperation
from pathlib import Path
import csv
import json
import os
import re
import math
import requests
from uuid import UUID, uuid4

from . import terna_manager
from .data import ROME
from .models import utc_now
from .entsog import _start, query_params as gas_query, parse_month, URL as GAS_URL
from .public_data import (SourceSchemaError, SourceUnavailable, retrieve, network_allowed,
                          acquisition_diagnostic_fields, safe_http_status)

ANNUAL_URL="https://www.terna.it/it/sistema-elettrico/statistiche/pubblicazioni-statistiche"
CATALOG="https://developer.terna.it/docs/read/apis_catalog"
GEN_DOC=CATALOG+"/generation/Actual_Generation"
LOAD_DOC=CATALOG+"/load/Total_Load"
TOKEN_DOC="https://developer.terna.it/docs/read/Access_Token"
PORTAL="https://dati.terna.it/"
TOKEN="https://api.terna.it/public-api/access-token"
GEN="https://api.terna.it/generation/v2.0/actual-generation"
LOAD="https://api.terna.it/load/v2.0/total-load"
SOURCES=("Thermal","Wind","Photovoltaic","Hydro","Geothermal")
_TOKEN_BATCH=ContextVar("terna_token_batch",default=None)
_BATCH_RATE_LIMIT=object()
_FRESH_OAUTH=ContextVar("terna_fresh_oauth",default=False)
POWER_DIAGNOSTICS="terna_power_diagnostics_v1"
_SERVICES={
    TOKEN:"autenticazione OAuth",
    GEN:"Actual Generation",
    LOAD:"Total Load",
    "https://api.terna.it/market/v1.0/input/forecast-load":"Load Forecast",
    "https://api.terna.it/generation/v2.0/wind-production-forecast":"Wind Production Forecast",
    "https://api.terna.it/adequacy/v1.0/expected-available-capacity":"Expected Available Capacity",
    "https://api.terna.it/load/v2.0/monthly-index-industrial-electrical-consumption":"IMCEI",
}


class TernaHTTPError(SourceUnavailable):
    """Only controlled metadata; never include provider bodies or credentials."""
    def __init__(self,status,service,business_id=None):
        self.status=status
        self.service=service
        try:self.business_id=str(UUID(str(business_id))) if business_id else None
        except (ValueError,TypeError,AttributeError):self.business_id=None
        auth=service==_SERVICES[TOKEN]
        hints={
            400:"Verifica credenziali e richiesta OAuth." if auth else "Verifica i parametri della richiesta.",
            401:"Verifica chiave e secret." if auth else "Token rifiutato o scaduto.",
            403:"Accesso OAuth negato; verifica chiave e applicazione Public." if auth else
                "Accesso al servizio negato; verifica abilitazione nel Developer Portal.",
            404:"Endpoint non trovato; verifica il catalogo ufficiale.",
            429:"Limite richieste raggiunto; riprova dopo il ripristino della quota.",
        }
        super().__init__(f"Terna · {service}: HTTP {status}. "+hints.get(status,"Servizio non disponibile."),
                         code="rate_limit" if status==429 else "access_denied" if status in (401,403) else "redirect_blocked" if 300<=status<400 else "http_error",
                         http_status=safe_http_status(status))




class TernaBatchError(SourceUnavailable):
    """Preserve each service outcome; aggregate status only when unambiguous."""
    def __init__(self,notes,diagnostics):
        self.diagnostics=diagnostics
        failures=[r for r in diagnostics.values() if r["outcome"]=="failed"]
        deferred=bool(diagnostics) and all(r["outcome"]=="deferred" for r in diagnostics.values())
        codes={r["reason_code"] for r in failures}
        statuses={r["http_status"] for r in failures}
        super().__init__(" · ".join(notes) or "Terna: nessun dato utilizzabile.",
                         code="deferred" if deferred else next(iter(codes)) if len(codes)==1 else "validation_or_unavailable",
                         http_status=next(iter(statuses)) if len(statuses)==1 else None)


def service_diagnostic(service,now,*,error=None,outcome="acquired",stage="service"):
    fields=acquisition_diagnostic_fields(error) if error is not None else {"reason_code":None,"http_status":200 if outcome in ("acquired","partial") else None}
    return {"at":now.isoformat(),"service":service,"stage":stage,"outcome":outcome,
            "status":"Da aggiornare" if outcome=="failed" else "Acquisito" if outcome=="acquired" else "Da verificare",
            "business_id":error.business_id if isinstance(error,TernaHTTPError) else None,**fields}


PREVIOUS_POWER="terna_previous_metric_editions_v1"


def remember_previous_power(state,power,now):
    """Retain at most one coherent prior API edition per monitored metric in session."""
    if not power:return
    import math
    from datetime import date
    from .freshness import timestamp
    end=latest_day(now);first=end-timedelta(days=13)
    def score(p,metric):
        if not p:return None
        try:
            at=timestamp(p["acquired"])
            if at is None or at>now:return None
            values={}
            for r in p["rows"]:
                if r["metric"]!=metric or r["gwh"] is None:continue
                day=date.fromisoformat(r["gas_day"])
                if not first<=day<=end or not 0<r["valid_slots"]==r["expected_slots"]:continue
                if not math.isfinite(r["gwh"]) or r["gwh"]<0:return None
                if day in values and values[day]!=r["gwh"]:return None
                values[day]=r["gwh"]
            return (len(values),max(values,default=date.min),at) if values else None
        except (ValueError,TypeError,KeyError,AttributeError):return None
    saved=dict(state.get(PREVIOUS_POWER,{}))
    for metric in ("Thermal","load"):
        old=score(saved.get(metric),metric);new=score(power,metric)
        if new is not None and (old is None or new>old):
            saved[metric]={**power,"rows":[dict(r) for r in power["rows"] if r["metric"]==metric]}
    state[PREVIOUS_POWER]=saved


def power_attempt(state,result=None,error=None):
    """Same safe diagnostics for manual acquisition and central refresh."""
    records=result.get("service_diagnostics") if result else getattr(error,"diagnostics",None)
    if isinstance(records,dict):state[POWER_DIAGNOSTICS]=records


@contextmanager
def token_batch():
    """Reuse credentials only inside one explicit acquisition, never in UI/cache."""
    marker=_TOKEN_BATCH.set({})
    try:
        yield
    finally:
        _TOKEN_BATCH.reset(marker)
MAX_BYTES=2_000_000
UTC=timezone.utc
METRICS={"demand":"TWh","production_for_consumption":"TWh","net_imports":"TWh",
         "gross_generation":"TWh","net_generation":"TWh","gas_gross":"TWh",
         "gas_gross_yoy":"%","gas_share_thermal":"%","wind_gross":"TWh","hydro_gross":"TWh",
         "bioenergy_gross":"TWh","solid_fuels_gross":"TWh","installed_gross":"GW",
         "renewable_installed":"GW","pv_installed":"GW","wind_installed":"GW","thermal_installed":"GW"}


def annual_rows():
    path=Path(__file__).resolve().parents[1]/"data/terna/annual-2025-summary.csv"
    rows=[]
    seen=set()
    with path.open(encoding="utf-8",newline="") as f:
        reader=csv.DictReader(f,strict=True)
        if reader.fieldnames!=["year","metric","value","unit"]:
            raise ValueError("Schema annuale Terna non valido.")
        for r in reader:
            m=r["metric"]
            if r["year"]!="2025" or m in seen or METRICS.get(m)!=r["unit"]:
                raise ValueError("Metrica annuale non valida.")
            seen.add(m)
            amount=number(r["value"])
            if amount is None:
                raise ValueError("Valore annuale mancante.")
            rows.append({**r,"value":amount,"source":"Terna, Dati statistici 2025, sintesi web",
                         "source_url":ANNUAL_URL,"provenance":"trascrizione valori arrotondati pubblicati"})
    if seen!=set(METRICS):
        raise ValueError("Copertura annuale incompleta.")
    return rows


def credentials(secrets=None):
    """Server-side credential reader for explicitly authorized CLI collectors."""
    def get(key):
        v=secrets.get(key,"") if secrets is not None else ""
        return v.strip() if isinstance(v,str) and v.strip() else os.getenv(key,"").strip()
    return get("GASOPS_TERNA_CLIENT_ID"),get("GASOPS_TERNA_CLIENT_SECRET")


def session_credentials(secrets=None):
    """Fail closed before reading configured secrets in any interactive path."""
    from .access import terna_session_allowed
    if not terna_session_allowed():
        return "", ""
    return credentials(secrets)


def number(value):
    if value is None or value=="":
        return None
    if isinstance(value,bool):
        raise SourceSchemaError("Valore Terna non valido.")
    try:
        d=Decimal(str(value))
    except InvalidOperation as exc:
        raise SourceSchemaError("Valore Terna non numerico.") from exc
    if not d.is_finite() or d<0 or d>Decimal("1e9"):
        raise SourceSchemaError("Valore Terna fuori limite.")
    return d


def latest_day(now):
    # End of gas day must fall on a calendar day <= D-1 (documented data lag).
    return now.astimezone(ROME).date()-timedelta(days=2)


def dates(first,last,now):
    if not 0<=(last-first).days<14 or last>latest_day(now):
        raise SourceSchemaError("Seleziona da 1 a 14 giorni gas conclusi, fino a D-2.")
    return {"dateFrom":first.strftime("%d/%m/%Y"),"dateTo":(last+timedelta(days=1)).strftime("%d/%m/%Y")}


def _json_request(method,url,*,data=None,params=None,headers=None):
    # No redirects, logs, URL/body details or token echo. Only fixed endpoints.
    if url not in _SERVICES or method!=("POST" if url==TOKEN else "GET"):
        raise SourceUnavailable("Endpoint Terna non autorizzato dal catalogo locale.")
    if not network_allowed():
        raise SourceUnavailable("Terna: accesso rete disattivato.",code="deferred")
    batch=_TOKEN_BATCH.get()
    if batch is not None and batch.get(_BATCH_RATE_LIMIT):
        raise SourceUnavailable("Terna: altre richieste sospese in questo ciclo dopo un limite quota.",code="deferred")
    headers=dict(headers or {})
    business_id=None
    if method=="GET":
        business_id=str(uuid4())
        headers["businessID"]=business_id
    else:
        headers["Content-Type"]="application/x-www-form-urlencoded"
    managed=terna_manager.enabled()
    try:
        with terna_manager.MANAGER.request() if managed else nullcontext():
            with requests.request(method,url,data=data,params=params,headers=headers,
                                  timeout=(5,25),allow_redirects=False,stream=True) as response:
                if managed:
                    terna_manager.MANAGER.observe(response.status_code,headers.get("Authorization"),
                        getattr(response,"headers",{}).get("Retry-After"))
                if response.status_code!=200:
                    if response.status_code==401 and batch is not None:
                        batch.clear()
                    if response.status_code==429 and batch is not None:
                        batch[_BATCH_RATE_LIMIT]=True
                    raise TernaHTTPError(response.status_code,_SERVICES[url],business_id)
                body=bytearray()
                for c in response.iter_content(16384):
                    body.extend(c)
                    if len(body)>MAX_BYTES:
                        raise SourceUnavailable("Terna: risposta superiore a 2 MB.",code="response_too_large",http_status=200)
                payload=json.loads(body.decode("utf-8-sig"))
    except requests.RequestException as error:
        raise SourceUnavailable(f"Terna · {_SERVICES[url]}: connessione non riuscita.",code=acquisition_diagnostic_fields(error)["reason_code"]) from None
    except (UnicodeError,ValueError) as error:
        raise SourceUnavailable(f"Terna · {_SERVICES[url]}: risposta non valida.",code=acquisition_diagnostic_fields(error)["reason_code"],http_status=200) from None
    if not isinstance(payload,dict):
        raise SourceUnavailable("Terna: risposta non riconosciuta.",code="schema_invalid_shape",http_status=200)
    return payload


@contextmanager
def fresh_oauth():
    """Explicit diagnostic must test OAuth, not merely an existing token."""
    marker=_FRESH_OAUTH.set(True)
    try:
        yield
    finally:
        _FRESH_OAUTH.reset(marker)


def get_token(client,secret):
    # A shared reentrant lock coalesces concurrent OAuth exchanges. The
    # network and credential checks still run before accessing cached tokens.
    managed=terna_manager.enabled()
    with terna_manager.MANAGER.lock if managed else nullcontext():
        return _get_token(client,secret,managed)


def _get_token(client,secret,managed):
    if not network_allowed():
        raise SourceUnavailable("Terna: accesso rete disattivato.",code="deferred")
    if not client or not secret:
        raise SourceUnavailable("Credenziali Terna non configurate.",code="credentials_missing")
    cache=_TOKEN_BATCH.get()
    key=(client,secret)
    manager=terna_manager.MANAGER
    shared_key=terna_manager.credential_key(client,secret) if managed else None
    if cache is not None and cache.get(_BATCH_RATE_LIMIT):
        raise SourceUnavailable("Terna: altre richieste sospese in questo ciclo dopo un limite quota.",code="deferred")
    if managed:
        denied=manager.denial(shared_key)
        if denied is not None:
            raise SourceUnavailable("Terna: recente rifiuto OAuth; nuova richiesta sospesa.",code="deferred",http_status=None)
        shared=manager.token(shared_key)
        if shared is not None and not _FRESH_OAUTH.get():return shared
    if cache is not None and key in cache:
        cached,expiry=cache[key]
        if isinstance(cached,TernaHTTPError):
            raise TernaHTTPError(cached.status,cached.service)
        if not managed and not _FRESH_OAUTH.get() and expiry>monotonic():
            return cached
    started=manager.clock() if managed else monotonic()
    try:
        payload=_json_request("POST",TOKEN,data={"client_id":client,"client_secret":secret,
                              "grant_type":"client_credentials"},headers={"Accept":"application/json"})
    except TernaHTTPError as error:
        # Do not repeat rejected authentication for each service in one batch.
        if cache is not None and error.status in (400,401,403,429):
            cache[key]=(TernaHTTPError(error.status,error.service),0)
        if managed and error.status in (400,401,403,429):
            manager.deny(shared_key,error.status)
        raise
    token=payload.get("access_token")
    if not isinstance(token,str) or not token or len(token)>4096 or any(c.isspace() for c in token):
        raise SourceUnavailable("Terna: token non valido.",code="schema_invalid_shape",http_status=200)
    lifetime=payload.get("expires_in")
    if managed:
        manager.save_token(shared_key,token,lifetime,started)
    if not managed and cache is not None and isinstance(lifetime,(int,float)) and not isinstance(lifetime,bool) and math.isfinite(lifetime) and lifetime>15:
        cache[key]=(token,started+min(lifetime,300)-15)
    return token


TIMESTAMP_REASONS=("timezone_label","timestamp_format","offset_format","invalid_datetime",
                   "rome_offset_mismatch","interval_alignment")


class TernaTimestampError(SourceSchemaError):
    """Fixed diagnostic vocabulary; never include a provider record or value."""
    def __init__(self,reason,minutes,counts=None):
        self.timestamp_reason=reason
        self.expected_minutes=minutes
        self.counts=dict(counts or {reason:1})
        super().__init__("Timestamp Terna non conforme: "+reason+".",code="invalid_date")


def timestamp_diagnostic(error):
    if not isinstance(error,TernaTimestampError):
        return None
    return {"expected_minutes":error.expected_minutes,
            "rejected_by_reason":{k:error.counts[k] for k in TIMESTAMP_REASONS if k in error.counts}}


def _timestamp(item,minutes):
    stamp,offset,tz=(item.get(k) for k in ("date","date_offset","date_tz"))
    if tz!="Europe/Rome":
        raise TernaTimestampError("timezone_label",minutes)
    if not isinstance(stamp,str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:00",stamp):
        raise TernaTimestampError("timestamp_format",minutes)
    if not isinstance(offset,str) or not re.fullmatch(r"\+[0-9]{2}:[0-9]{2}",offset):
        raise TernaTimestampError("offset_format",minutes)
    try:
        dt=datetime.fromisoformat(stamp+offset)
        local=dt.astimezone(ROME)
    except (ValueError,OverflowError):
        raise TernaTimestampError("invalid_datetime",minutes) from None
    if local.replace(tzinfo=None)!=dt.replace(tzinfo=None) or local.utcoffset()!=dt.utcoffset():
        raise TernaTimestampError("rome_offset_mismatch",minutes)
    if dt.minute%minutes:
        raise TernaTimestampError("interval_alignment",minutes)
    return dt.astimezone(UTC)


def expected_slot_counts(day,metric):
    """Complete DST-aware days; generation accepts hourly or quarter-hourly energy."""
    seconds=int((_start(day+timedelta(days=1))-_start(day)).total_seconds())
    return (seconds//3600,seconds//900) if metric in SOURCES else (seconds//900,)


# Empirical validation: national Terna exports, gas days 1–28 Nov 2026.
# This is not a provider-certified field definition. Do not silently
# upgrade old aggregates or apply this factor twice.
GENERATION_BASIS_V1="terna_qh_hour_equivalent_2026_11_v1"


def quantity_usable(row):
    """Only tagged, complete corrected quarter-hour quantities are usable."""
    if row.get("metric") not in SOURCES:
        return True
    slots=row.get("expected_slots",row.get("slots"))
    if isinstance(slots,bool) or not isinstance(slots,int):
        return False
    if row.get("quantity_basis")==GENERATION_BASIS_V1:
        try:
            day=date.fromisoformat(row.get("gas_day",row.get("day")))
            return (slots==max(expected_slot_counts(day,row["metric"]))
                    and row.get("valid_slots",slots)==slots and row.get("gwh") is not None)
        except (ValueError,TypeError,KeyError):
            return False
    # Unknown version, missing cadence, or unmarked old quartorary sum.
    return row.get("quantity_basis") is None and 0<slots<=25


def quantity_diagnostic(rows):
    pending={r["gas_day"] for r in rows if r.get("metric") in SOURCES
             and not quantity_usable(r) and r.get("gwh") is not None}
    corrected={r["gas_day"] for r in rows if r.get("metric") in SOURCES
               and r.get("quantity_basis")==GENERATION_BASIS_V1 and quantity_usable(r)}
    return {"generation_quarter_hour_days_pending":len(pending),
            "generation_quarter_hour_days_corrected":len(corrected),
            "quarter_hour_generation_basis":GENERATION_BASIS_V1 if corrected else "unverified",
            "factor_applied":bool(corrected),
            "provider_definition_confirmed":False}


def raw_generation_sum(row):
    """Recover the original sum for the comparison tool, never for analysis."""
    value=row["gwh"]
    if row.get("quantity_basis")==GENERATION_BASIS_V1:
        if not quantity_usable(row):raise ValueError("Base quantitativa non valida.")
        return Decimal(str(value))*4
    if row.get("quantity_basis") is not None:raise ValueError("Base quantitativa sconosciuta.")
    return value


def parse_power(payload,kind,first,last):
    key,step=("actual_generation",15) if kind=="generation" else ("total_load",15)
    if not isinstance(payload,dict) or not isinstance(payload.get("result"),dict) or payload["result"].get("status")!="Completed":
        raise SourceSchemaError("Stato risposta Terna non completato.")
    rows=payload.get(key)
    if not isinstance(rows,list) or not rows or len(rows)>12000:
        raise SourceSchemaError("Array Terna assente o troppo grande.")
    groups={}
    timestamp_errors={}
    start,end=_start(first),_start(last+timedelta(days=1))
    for item in rows:
        if not isinstance(item,dict):
            raise SourceSchemaError("Record Terna non valido.")
        try:
            stamp=_timestamp(item,step)
        except TernaTimestampError as error:
            reason=error.timestamp_reason
            timestamp_errors[reason]=timestamp_errors.get(reason,0)+1
            continue
        if kind=="generation":
            field=item.get("primary_source")
            if field=="Self-consumption":
                continue  # not added to other categories; possible overlap
            if field not in SOURCES or "actual_generation_GWh" not in item:
                raise SourceSchemaError("Fonte o quantità Terna inattesa.")
            vals={field:number(item["actual_generation_GWh"])}
        else:
            if item.get("bidding_zone")!="Italy" or "total_load_MW" not in item:
                raise SourceSchemaError("Perimetro o quantità Terna inattesi.")
            vals={"load":number(item["total_load_MW"]),"load_forecast":number(item.get("forecast_total_load_MW"))}
        if not start<=stamp<end:
            continue
        for field,value in vals.items():
            groups.setdefault((stamp,field),set()).add(value)
    if timestamp_errors:
        # Keep the existing fail-closed contract, but collect all timestamp reasons.
        raise TernaTimestampError(next(iter(timestamp_errors)),step,timestamp_errors)
    # Resolve generation cadence once per requested batch, across categories.
    # Any quarter-hour evidence requires the full quarter-hour grid for every
    # published aggregate in that batch; never downsample a sparse day to hourly.
    if kind=="generation" and not any(t.astimezone(ROME).minute for t,_ in groups):
        step=60
    result=[]
    fields=SOURCES if kind=="generation" else ("load","load_forecast")
    for i in range((last-first).days+1):
        day=first+timedelta(days=i)
        begin,finish=_start(day),_start(day+timedelta(days=1))
        expected=int((finish-begin).total_seconds()//(step*60))
        for field in fields:
            values=[]
            for slot in range(expected):
                candidates=groups.get((begin+timedelta(minutes=slot*step),field),set())
                if len(candidates)==1:
                    val=next(iter(candidates))
                    if val is not None:
                        values.append(val)
            value=sum(values,Decimal(0)) if len(values)==expected else None
            basis={}
            if value is not None and kind=="load":
                value*=Decimal("0.00025") # MW × 0.25 h / 1000
            elif value is not None and kind=="generation" and step==15:
                value*=Decimal("0.25") # empirical hourly-equivalent basis, Nov 2026
                basis={"quantity_basis":GENERATION_BASIS_V1}
            result.append({"gas_day":day.isoformat(),"metric":field,"gwh":value,
                           "valid_slots":len(values),"expected_slots":expected,**basis})
    if not any(r["gwh"] is not None for r in result):
        raise SourceSchemaError("Terna: nessuna serie giorno gas completa.")
    return result


def load_power(client,secret,first,last,*,now=None):
    now=now or utc_now()
    params=dates(first,last,now)
    diagnostics={}
    try:
        token=get_token(client,secret)
    except SourceUnavailable as error:
        # These services were not queried: keep the actual failure at the OAuth stage.
        outcome="deferred" if error.diagnostic_code=="deferred" else "failed"
        diagnostics["OAuth"]=service_diagnostic("OAuth",now,error=error,outcome=outcome,stage="oauth")
        raise TernaBatchError([str(error)],diagnostics) from None
    headers={"Authorization":"Bearer "+token,"Accept":"application/json"}
    rows=[];notes=[]
    for kind,url,filters in (("generation",GEN,{"type":list(SOURCES)}),
                             ("load",LOAD,{"biddingZone":"Italy"})):
        service=_SERVICES[url]
        response_ok=False
        try:
            payload=_json_request("GET",url,params={**params,**filters},headers=headers)
            response_ok=True
            part=parse_power(payload,kind,first,last)
            rows.extend(part)
            # The historical forecast in Total Load is optional. Its absence
            # does not invalidate a complete observed electricity load.
            complete=all(r["gwh"] is not None for r in part if r["metric"]!="load_forecast")
            diagnostics[service]=service_diagnostic(service,now,outcome="acquired" if complete else "partial")
        except (SourceUnavailable,ValueError,TypeError,KeyError) as error:
            safe=isinstance(error,(SourceUnavailable,SourceSchemaError))
            notes.append(str(error) if safe else f"Terna · {service}: copertura o schema non validabile.")
            outcome="deferred" if getattr(error,"diagnostic_code",None)=="deferred" else "failed"
            diagnostics[service]=service_diagnostic(service,now,error=error,outcome=outcome)
            if response_ok:
                diagnostics[service]["http_status"]=200
            if detail:=timestamp_diagnostic(error):
                diagnostics[service]["timestamp_diagnostic"]=detail
            if isinstance(error,TernaHTTPError) and error.status in (401,429):
                if kind=="generation":
                    diagnostics["Total Load"]=service_diagnostic("Total Load",now,outcome="deferred")
                break
    if not rows:
        raise TernaBatchError(notes,diagnostics)
    return {"rows":rows,"acquired":now.isoformat(),"first":first,"last":last,
            "warning":" · ".join(notes) or None,"service_diagnostics":diagnostics}


def load_gas(store,first,last,*,now=None):
    # Reuse validated SRG mapping; query one bounded period, not 13 months.
    now=now or utc_now()
    dates(first,last,now)
    def parse(text,when,**kwargs):
        return parse_month(json.loads(text),first,last,when,allow_partial=True,**kwargs)
    month=retrieve(store,key=f"terna-gas-srg-v1:{first}:{last}",name="ENTSOG SRG",
                   url=GAS_URL,parse=parse,params=gas_query(first,last),
                   ttl=timedelta(hours=12),attempts=1,timeout=(5,20),diagnostics=True)
    return {"gas":{day.isoformat():value for (day,field),value in month.values.items()
                   if field=="power_gwh" and value is not None},
            "cached":month.cached,"failed":month.failed,"acquired":month.retrieved_at.isoformat(),
            "metadata_warning":month.metadata_warning}


def paired(rows,gas):
    """Match one valid thermal aggregate to one SRG withdrawal on the same gas day."""
    by={}
    for row in rows:
        if row.get("metric")!="Thermal":continue
        try:day=date.fromisoformat(row["gas_day"])
        except (ValueError,TypeError,KeyError):continue
        by.setdefault(day,[]).append(row)
    result=[]
    for day,entries in sorted(by.items()):
        if len(entries)!=1:continue
        row=entries[0]
        if not quantity_usable(row):continue
        slots=row.get("expected_slots")
        if type(slots) is not int or type(row.get("valid_slots")) is not int:continue
        if row["valid_slots"]!=slots or slots not in expected_slot_counts(day,"Thermal"):continue
        thermal=row.get("gwh")
        observed=gas.get(str(day))
        try:
            if isinstance(thermal,bool) or isinstance(observed,bool):continue
            if not (math.isfinite(thermal) and math.isfinite(observed) and thermal>=0 and observed>=0):continue
        except (ValueError,TypeError,OverflowError,ArithmeticError):continue
        result.append({"gas_day":str(day),"thermal_gwh":float(thermal),"sr_gas_gwh":float(observed)})
    return result


def correlation(rows):
    if len(rows)<7:
        return None
    x=[r["thermal_gwh"] for r in rows]
    y=[r["sr_gas_gwh"] for r in rows]
    mx,my=sum(x)/len(x),sum(y)/len(y)
    dx,dy=[v-mx for v in x],[v-my for v in y]
    denom=math.sqrt(sum(v*v for v in dx)*sum(v*v for v in dy))
    if denom==0:
        return None
    return sum(a*b for a,b in zip(dx,dy,strict=True))/denom


def power_gas_review(power,gas):
    """One read-only comparison gate for UI and KPIs; not a forecast test."""
    result={"pairs":[],"level_r":None,"change_r":None,"change_n":0,
            "expected_days":0,"missing_days":[],"reason":"missing_source",
            "predictive_validated":False,"publication_verified":False}
    if not power or not gas:return result
    try:
        first,last=(date.fromisoformat(str(power[k])) for k in ("first","last"))
        if not 0<=(last-first).days<14:return result
    except (ValueError,TypeError,KeyError):return result
    days=[str(first+timedelta(days=i)) for i in range((last-first).days+1)]
    result.update(expected_days=len(days),missing_days=days)
    if gas.get("failed") is not False or gas.get("metadata_warning") is not False:
        result["reason"]="gas_source_not_clear"
        return result
    if not isinstance(gas.get("gas"),dict) or not isinstance(power.get("rows"),list):return result
    pairs=[p for p in paired(power["rows"],gas["gas"]) if first<=date.fromisoformat(p["gas_day"])<=last]
    present={p["gas_day"] for p in pairs}
    changes=[]
    for a,b in zip(pairs,pairs[1:]):
        if date.fromisoformat(b["gas_day"])-date.fromisoformat(a["gas_day"])!=timedelta(days=1):continue
        changes.append({"thermal_gwh":b["thermal_gwh"]-a["thermal_gwh"],
                        "sr_gas_gwh":b["sr_gas_gwh"]-a["sr_gas_gwh"]})
    r=correlation(pairs)
    result.update(pairs=pairs,level_r=r,change_r=correlation(changes),change_n=len(changes),
                  missing_days=[d for d in days if d not in present],
                  reason="descriptive_only" if r is not None else "insufficient_or_constant")
    return result
