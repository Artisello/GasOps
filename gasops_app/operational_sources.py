"""Optional public operational context. No merging with the demand or settlement series."""
import csv
from datetime import date, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from io import StringIO
import json
import math
import os
import re

import pandas as pd

from .data import ROME
from .models import utc_now
from .public_data import NoObservation, SourceNoObservation, SourceSchemaError, SourceUnavailable, retrieve, acquisition_diagnostic_fields

AGSI_URL = "https://agsi.gie.eu/api"
AGSI_SOURCE = "https://agsi.gie.eu/"
ALSI_SOURCE = "https://alsi.gie.eu/"
IIP_SOURCE = "https://iip.gie.eu/"
GIE_TERMS = "https://iip.gie.eu/data-usage"
GIE_CREDIT = {"AGSI+": "Gas Infrastructure Europe (GIE) – AGSI+",
              "ALSI": "Gas Infrastructure Europe (GIE) – ALSI",
              "IIP": "Gas Infrastructure Europe (GIE) – IIP"}
GIE_LINKS = {"AGSI+": AGSI_SOURCE, "ALSI": ALSI_SOURCE, "IIP": IIP_SOURCE}


def gie_key(secrets=None):
    """Read the canonical key or legacy alias, without logging or exposing either."""
    for name in ("GASOPS_GIE_API_KEY","GASOPS_AGSI_API_KEY"):
        value=secrets.get(name,"") if secrets is not None else ""
        if isinstance(value,str) and value.strip():
            return value.strip()
        value=os.getenv(name,"")
        if value.strip():
            return value.strip()
    return ""


def attribution(platform):
    return {"source": GIE_CREDIT[platform], "source_url": GIE_LINKS[platform]}


def attributed_csv(result, *, per_row_source=False, max_rows=10000, max_bytes=5_000_000):
    """Shared CSV writer; normalized rows already carry their own provenance."""
    frame = result["frame"].copy()
    if len(frame)>max_rows:
        raise ValueError("Esportazione troppo grande: riduci il periodo o i punti")
    if not per_row_source:
        frame = frame.assign(**attribution(result["platform"]),retrieved_at=result["acquired"].isoformat())
    def safe(value):
        if isinstance(value,(list,tuple,dict)):
            return json.dumps(value,ensure_ascii=False,default=str,allow_nan=False)
        if pd.isna(value):return None
        if isinstance(value,str) and value.lstrip().startswith(("=","+","-","@")):
            return "'"+value
        return value.isoformat() if isinstance(value,(date,datetime)) else value
    output = frame.apply(lambda column:column.map(safe)).to_csv(index=False,lineterminator="\n")
    if len(output.encode("utf-8"))>max_bytes:
        raise ValueError("Esportazione troppo grande: riduci il periodo o i punti")
    return output

JARVIS_SOURCE = "https://jarvis.snam.it/public-data?lang=it"
GME_SOURCE = "https://gme.mercatoelettrico.org/it-it/Home/Esiti/Gas/PrezzoSbilanciamento/Esiti/PrezzoSbilanciamento"
GME_TERMS = "https://www.mercatoelettrico.org/Portals/0/Documents/it-IT/20261013CONDIZIONI_GENERALI_API.pdf"
JARVIS_COLUMNS = ("gas_day","published_at","expected_withdrawal_gwh","sas_gwh","expected_linepack_gwh")
STORAGE_COLUMNS = {"gasInStorage":"stock_twh","workingGasVolume":"capacity_twh","full":"fill_pct",
                   "injection":"injection_gwh_d","withdrawal":"withdrawal_gwh_d",
                   "injectionCapacity":"injection_capacity_gwh_d","withdrawalCapacity":"withdrawal_capacity_gwh_d"}


def number(value, *, signed=False):
    if value is None or str(value).strip() in ("", "-", "N/A", "n/a"):
        return None
    if isinstance(value,bool):
        raise SourceSchemaError("Valore numerico non valido.",code="invalid_number")
    if isinstance(value,str):
        value=value.strip()
        # Official GIE v007 examples use decimal commas as well as dots.
        # Do not guess thousands separators or mixed-locale formats.
        if re.fullmatch(r"[+-]?\d+,\d+",value):
            value=value.replace(",",".")
    try:
        v=float(value)
    except (ValueError,TypeError):
        raise SourceSchemaError("Valore numerico non valido.",code="invalid_number") from None
    if not math.isfinite(v) or (not signed and v<0):
        raise SourceSchemaError("Valore numerico non valido.",code="invalid_number")
    return v


def _gie_payload(text, *, exact_decimals=False):
    payload=json.loads(text,parse_float=Decimal) if exact_decimals else json.loads(text)
    if not isinstance(payload,dict):
        raise SourceSchemaError("Risposta GIE non riconosciuta",code="schema_invalid_shape")
    if payload.get("error"):
        error=str(payload.get("error","")).lower()+" "+str(payload.get("message","")).lower()
        if "access denied" in error or "api key" in error or "unauthor" in error:
            raise SourceSchemaError("Accesso GIE negato: verifica chiave e abilitazioni",code="access_denied")
        if "too many" in error or "rate limit" in error:
            raise SourceSchemaError("Limite richieste GIE raggiunto",code="rate_limit")
        raise SourceSchemaError("Il servizio GIE ha segnalato un errore",code="provider_error")
    return payload


def _inventory_rows(text, platform):
    payload=_gie_payload(text,exact_decimals=platform=="AGSI")
    data=payload.get("data")
    if isinstance(data,dict):
        data=[data]
    if not isinstance(data,list):
        raise SourceSchemaError("Formato record "+platform+" non valido",code="schema_invalid_shape")
    if not data:
        if str(payload.get("last_page")) in ("0","1") and str(payload.get("total",0))=="0":
            raise NoObservation("Nessuna osservazione "+platform)
        raise SourceSchemaError("Copertura vuota "+platform+" non verificabile",code="pagination_invalid")
    if payload.get("last_page") is None:
        raise SourceSchemaError("Numero pagine GIE assente",code="pagination_metadata_missing")
    try:
        pages=_page_count(payload.get("last_page"),"last_page")
        total=_page_count(payload["total"],"total") if payload.get("total") is not None else None
    except (ValueError,TypeError):
        raise SourceSchemaError("Metadati di paginazione "+platform+" non validi",code="pagination_invalid") from None
    if pages==0:
        raise SourceSchemaError("Numero pagine incompatibile con record presenti",code="pagination_invalid")
    if pages!=1:
        raise SourceSchemaError("Risposta "+platform+" paginata o incompleta",code="pagination_incomplete")
    if len(data)>92 or any(not isinstance(row,dict) for row in data):
        raise SourceSchemaError("Record "+platform+" non validi",code="schema_invalid_shape")
    if total is not None and total!=len(data):
        raise SourceSchemaError("Conteggio record "+platform+" incoerente",code="record_count_mismatch")
    return data


def parse_agsi(text, acquired, *, scope, cached=False, failed=False, first=None, last=None):
    from .agsi_flow_audit import audit,source_decimal,aggregation_evidence
    data=_inventory_rows(text,"AGSI")
    today=acquired.astimezone(ROME).date()
    rows={}
    for item in data:
        if not {"code","gasDayStart"}<=item.keys():
            raise SourceSchemaError("Identità o data GIE assenti",code="schema_missing_field")
        if str(item["code"]).upper()!=scope:
            raise SourceSchemaError("Perimetro AGSI non riconosciuto.",code="scope_mismatch")
        try:
            day=date.fromisoformat(item["gasDayStart"])
        except (ValueError,TypeError):
            raise SourceSchemaError("Data GIE non valida",code="invalid_date") from None
        if not (first or today-timedelta(days=91)) <= day <= (last or today-timedelta(days=1)):
            raise SourceSchemaError("Giorno-gas AGSI fuori intervallo.",code="period_mismatch")
        if "status" not in item:
            raise SourceSchemaError("Stato AGSI assente",code="schema_missing_field")
        status=item["status"]
        if status not in ("C","E","N"):
            raise SourceSchemaError("Stato AGSI non riconosciuto.",code="invalid_status")
        row={"gas_day":day, "status":status}
        for source,target in STORAGE_COLUMNS.items():
            row[target]=None if status=="N" else number(item.get(source))
        row["net_withdrawal_gwh_d"]=None if status=="N" else number(item.get("netWithdrawal"),signed=True)
        for source,target in (("withdrawal","withdrawal_gwh_d"),("injection","injection_gwh_d"),
                              ("netWithdrawal","net_withdrawal_gwh_d")):
            row[target+"_published_decimal"]=source_decimal(item.get(source)) if row[target] is not None else None
        if scope=="IT":
            # Hashable string preserves dataframe merge semantics; no raw child
            # tree or private identifiers in the operational projection.
            row["aggregation_evidence_json"]=json.dumps(aggregation_evidence(item),sort_keys=True,allow_nan=False)
        if day in rows and rows[day]!=row:
            raise SourceSchemaError("Pubblicazioni AGSI in conflitto.",code="conflicting_records")
        rows[day]=row
    frame=pd.DataFrame(list(rows.values())).sort_values("gas_day").reset_index(drop=True)
    # Gross flows are independent published measures, even if stock is absent.
    if not frame[["stock_twh","withdrawal_gwh_d","injection_gwh_d"]].notna().any().any():
        raise NoObservation("Giacenze e flussi AGSI non disponibili.")
    # Keep source percentages as published (including values above 100%).
    # Show a mismatch rather than overwriting the publisher's fields.
    frame[list(STORAGE_COLUMNS.values())]=frame[list(STORAGE_COLUMNS.values())].astype(float)
    frame["net_withdrawal_gwh_d"]=frame["net_withdrawal_gwh_d"].astype(float)
    # Independent optional source check, without reconstructing missing gross flows.
    audits=[audit(row) for row in frame.to_dict("records")]
    for key in ("calculated_net_gwh_d","residual_gwh_d","absolute_residual_gwh_d",
                "tolerance_gwh_d","documented_resolution_gwh_d","legacy_tolerance_gwh_d",
                "within_legacy_tolerance","precision_basis","rounding_assessment","consistency","opposite_sign_matches"):
        frame[key]=[item[key] for item in audits]
    frame["flow_review"]=frame["consistency"].isin(("discrepancy","precision_conflict"))
    capacity=frame["capacity_twh"].where(frame["capacity_twh"]>0)
    frame["review"]=((frame["capacity_twh"]<=0) |
        ((frame["stock_twh"]/capacity*100-frame["fill_pct"]).abs()>0.5))
    return {"frame":frame,"scope":scope,"acquired":acquired,"cached":cached,"failed":failed,
            "platform":"AGSI+",**attribution("AGSI+")}


def load_agsi(store,api_key,scope="IT",*,now=None,refresh=False,first=None,last=None):
    return _load_inventory(store, api_key, "AGSI+", scope, now, refresh, first, last)


def jarvis_template():
    # Deliberately header-only; no fabricated source observations.
    return ",".join(JARVIS_COLUMNS)+"\n"


def parse_jarvis(content:bytes, *, now=None):
    """Explicitly mapped public report extract, not the native publisher format.

    Preserve every publication time; same day/version conflicts fail closed.
    The input fields are estimates from the report, not recomputed SAS.
    """
    if not content or len(content)>1_000_000:
        raise ValueError("CSV vuoto o superiore a 1 MB.")
    now=now or utc_now()
    try:
        raw=content.decode("utf-8-sig")
        reader=csv.DictReader(StringIO(raw),strict=True)
        if tuple(reader.fieldnames or ())!=JARVIS_COLUMNS:
            raise ValueError("Usa esattamente le intestazioni del modello I.G.O.R..")
        rows={}
        for i,item in enumerate(reader):
            if i>=2000 or None in item or any(v is None for v in item.values()):
                raise ValueError("CSV non valido o superiore a 2.000 record.")
            gas_day=date.fromisoformat(item["gas_day"])
            issued=datetime.fromisoformat(item["published_at"].replace("Z","+00:00"))
            if issued.tzinfo is None or issued>now:
                raise ValueError("La pubblicazione richiede data e offset, non futuri.")
            # Estimates for G only, not G+1/G+2; require the publication
            # inside the indicated Italian gas day.
            local=issued.astimezone(ROME)
            label=local.date() if local.hour>=6 else local.date()-timedelta(days=1)
            if gas_day!=label:
                raise ValueError("Pubblicazione non appartenente al giorno-gas G.")
            row={"gas_day":gas_day,"published_at":issued,
                 "expected_withdrawal_gwh":number(item["expected_withdrawal_gwh"]),
                 "sas_gwh":number(item["sas_gwh"],signed=True),
                 "expected_linepack_gwh":number(item["expected_linepack_gwh"])}
            if all(row[k] is None for k in JARVIS_COLUMNS[2:]):
                raise ValueError("Riga priva di stime.")
            key=(gas_day,issued)
            if key in rows and rows[key]!=row:
                raise ValueError("Versioni Jarvis in conflitto.")
            rows[key]=row
    except (UnicodeError,csv.Error) as exc:
        raise ValueError("CSV non leggibile.") from exc
    if not rows:
        raise ValueError("Nessuna pubblicazione importata.")
    versions=pd.DataFrame(list(rows.values())).sort_values(["gas_day","published_at"])
    latest=versions.drop_duplicates("gas_day",keep="last").reset_index(drop=True)
    return {"versions":versions,"latest":latest,"sha256":sha256(content).hexdigest()}


def parse_alsi(text, acquired, *, scope, cached=False, failed=False, first=None, last=None):
    """LNG liquid volume remains separate from energy; no assumed conversion factor."""
    data=_inventory_rows(text,"ALSI")
    today=acquired.astimezone(ROME).date()
    rows={}
    for item in data:
        if not {"code","gasDayStart"}<=item.keys():
            raise SourceSchemaError("Identità o data GIE assenti",code="schema_missing_field")
        if str(item["code"]).upper()!=scope:
            raise SourceSchemaError("Perimetro ALSI non riconosciuto.",code="scope_mismatch")
        try:
            day=date.fromisoformat(item["gasDayStart"])
        except (ValueError,TypeError):
            raise SourceSchemaError("Data GIE non valida",code="invalid_date") from None
        if not (first or today-timedelta(days=91)) <= day <= (last or today-timedelta(days=1)):
            raise SourceSchemaError("Giorno-gas ALSI fuori intervallo.",code="period_mismatch")
        status=item.get("status")
        if status not in (None,"C","E","N"):
            raise SourceSchemaError("Stato ALSI non riconosciuto.",code="invalid_status")
        stock=item.get("inventory")
        # v007 documents scalar inventory in 10^3 m3 LNG; newer responses
        # may separate liquid volume (lng) and energy (gwh).
        liquid=stock.get("lng") if isinstance(stock,dict) else stock
        energy=stock.get("gwh") if isinstance(stock,dict) else None
        maximum=item.get("dtmi")
        if isinstance(maximum,dict):
            maximum=maximum.get("lng")
        row={"gas_day":day,"status":status or "non indicato"}
        for name,value in {"inventory_1000m3_lng":liquid,"inventory_gwh":energy,
                           "dtmi_1000m3_lng":maximum,"sendout_gwh_d":item.get("sendOut"),
                           "dtrs_gwh_d":item.get("dtrs")}.items():
            row[name]=None if status=="N" else number(value)
        if day in rows and rows[day]!=row:
            raise SourceSchemaError("Pubblicazioni ALSI in conflitto.",code="conflicting_records")
        rows[day]=row
    frame=pd.DataFrame(list(rows.values())).sort_values("gas_day").reset_index(drop=True)
    measure_columns=[c for c in frame.columns if c not in ("gas_day","status")]
    frame[measure_columns]=frame[measure_columns].astype(float)
    if not frame[["sendout_gwh_d","inventory_1000m3_lng","inventory_gwh"]].notna().any().any():
        raise NoObservation("Dati ALSI non disponibili.")
    denominator=frame["dtrs_gwh_d"].where(frame["dtrs_gwh_d"]>0)
    frame["sendout_reference_pct"]=100*frame["sendout_gwh_d"]/denominator
    return {"frame":frame,"scope":scope,"acquired":acquired,"cached":cached,"failed":failed,
            "platform":"ALSI",**attribution("ALSI")}


def load_alsi(store,api_key,scope="IT",*,now=None,refresh=False,first=None,last=None):
    return _load_inventory(store, api_key, "ALSI", scope, now, refresh, first, last)


def _load_inventory(store, api_key, platform, scope, now, refresh, first, last):
    storage = platform == "AGSI+"
    if not isinstance(api_key,str) or not api_key.strip():
        raise SourceSchemaError("Chiave GIE non configurata.",code="credentials_missing")
    if scope not in (("IT","DE","EU") if storage else ("IT","EU")):
        raise SourceSchemaError("Perimetro GIE non valido.",code="invalid_request")
    now = now or utc_now()
    latest = now.astimezone(ROME).date()-timedelta(days=1)
    ranged = first is not None or last is not None
    last = last or latest
    first = first or last-timedelta(days=89)
    if not 0 <= (last-first).days < 90 or last > latest:
        raise SourceSchemaError("Periodo GIE non valido.",code="invalid_request")
    params = {"from":first.isoformat(),"to":last.isoformat(),"size":100,"page":1}
    params.update({"country":scope} if scope!="EU" else {"type":"eu"})
    parser = parse_agsi if storage else parse_alsi
    kind = "agsi" if storage else "alsi"
    key = f"{kind}-public-range-v1:{scope}:{first}:{last}" if ranged else f"{kind}-public-v2-{scope}"
    def parse(text, acquired, **kwargs):
        data = parser(text, acquired, scope=scope, first=first if ranged else None,
                      last=last if ranged else None, **kwargs)
        return {**data,"first":first,"last":last} if ranged else data
    # Retain one prior exact-range response when the new edition omits days.
    prior_raw=None
    staged=[]
    if scope=="IT" and ranged and store is not None:
        prior_raw=store.cached_bounded(key,max_bytes=1_000_000)
    previous = None
    if store is not None and scope=="IT" and not ranged:
        from .gas_data import cached_national_inventory
        previous = cached_national_inventory(store,platform,now)
        if (previous and not refresh and not previous["failed"] and
                timedelta(0)<=now-previous["acquired"]<timedelta(hours=24)):
            return previous
    try:
        result = retrieve(store,key=key,name=GIE_CREDIT[platform],url=AGSI_URL if storage else ALSI_SOURCE+"api",
            parse=parse,ttl=timedelta(hours=24),params=params,attempts=1,
            headers={"x-key":api_key.strip(),"Accept":"application/json"},timeout=(5,20),
            diagnostics=True,refresh=refresh,
            cache_result=(lambda *entry:staged.append(entry)) if prior_raw else None)
    except SourceNoObservation:
        if previous:
            return {**previous,"failed":False,"no_observation":True,"attempted_at":now.isoformat()}
        raise
    except SourceUnavailable as error:
        if previous:
            detail=acquisition_diagnostic_fields(error)
            return {**previous,"failed":True,"refresh_error":str(error),
                    "refresh_reason_code":detail["reason_code"],"refresh_http_status":detail["http_status"],
                    "refresh_retry_after_seconds":detail.get("retry_after_seconds")}
        raise
    if prior_raw and not result.get("cached") and not result.get("failed"):
        try:
            at=datetime.fromisoformat(prior_raw[0])
            if at.utcoffset() is not None and at<result["acquired"]:
                old=parse(prior_raw[1],at,cached=True)
                def usable_days(item):
                    frame=item["frame"]
                    fields=("stock_twh","withdrawal_gwh_d","injection_gwh_d") if storage else ("sendout_gwh_d",)
                    return set(frame.loc[frame.reindex(columns=fields).notna().any(axis=1),"gas_day"])
                new_days=set(result["frame"].gas_day)
                if usable_days(old)-new_days:
                    backup=f"{kind}-public-range-backup-v1:IT:{first}:{last}"
                    retained=store.cached_bounded(backup,max_bytes=1_000_000)
                    if retained:
                        rt=datetime.fromisoformat(retained[0])
                        kept=parse(retained[1],rt,cached=True)
                    else:kept=None
                    if kept is None or usable_days(kept)<=usable_days(old):
                        staged.append((backup,at.isoformat(),prior_raw[1]))
        except (ValueError,TypeError,KeyError,AttributeError):
            pass
    if staged:
        store.cache_batch(staged,edition_key=key,acquired=result["acquired"].isoformat())
    return result if result.get("cached") or result.get("failed") else {**result,"first":first,"last":last}


IIP_PAGE_SIZE = 20
IIP_MAX_PAGE_SIZE = 50  # Actual GIE meta.per_page observed in deployment.
IIP_MAX_PAGES = 5


def _page_count(value, field="last_page"):
    if value is None:
        return None
    if isinstance(value,bool) or not re.fullmatch(r"[0-9]{1,9}",str(value)):
        raise SourceSchemaError(f"IIP: {field} non è un intero non negativo")
    return int(value)


def iip_pagination_diagnostic(payload, pages, record_count, *, page=1):
    """Metadata-only diagnostic, without message content, URLs or credentials."""
    # List known paging fields and safe structural names, never arbitrary
    # response values. Numeric values are limited to known paging fields.
    numeric_names={"lastpage","totalpages","pagecount","total","count","totalcount",
                   "totalrecords","recordcount","currentpage","page","size","pagesize",
                   "perpage","limit","offset","last","current","records","numberofpages",
                   "numberofrecords","totalitems","itemcount"}
    container_names={"pagination","paging","pageinfo","meta","metadata","page"}
    def normalized(name):
        return re.sub(r"[^a-z0-9]","",name.lower())
    def describe(obj):
        result={}
        for key,val in obj.items():
            name=normalized(key)
            if name in numeric_names and isinstance(val,(int,str)) and not isinstance(val,bool):
                if re.fullmatch(r"[0-9]{1,9}",str(val)):
                    result[key]=int(val)
        return result
    safe_keys=[key for key in payload if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]{0,39}",key)
               and not any(x in normalized(key) for x in ("key","token","secret","password","auth","credential"))]
    details={"source":GIE_CREDIT["IIP"],"source_url":IIP_SOURCE,
             "returned_records":record_count,"requested_page":page,"requested_size":IIP_PAGE_SIZE,
             "recognized_last_page":pages,"top_level_fields":sorted(safe_keys)[:40],
             "numeric_pagination_fields":describe(payload),"nested_pagination_fields":{}}
    for key in safe_keys:
        if normalized(key) in container_names and isinstance(payload[key],dict):
            details["nested_pagination_fields"][key]=describe(payload[key])
    return details


def parse_iip(text,acquired,*,cached=False,failed=False,expected_page=1):
    """Keep original UMM records. Unknown pagination is explicitly unverified."""
    payload=_gie_payload(text)
    legacy_pages=_page_count(payload.get("last_page"))
    meta=payload.get("meta")
    if meta is not None and not isinstance(meta,dict):
        raise SourceSchemaError("IIP: meta non valido")
    meta=meta or {}
    nested_pages=_page_count(meta.get("last_page"))
    if legacy_pages is not None and nested_pages is not None and legacy_pages!=nested_pages:
        raise SourceSchemaError("IIP: metadati di paginazione in conflitto")
    pages=nested_pages if nested_pages is not None else legacy_pages
    current=_page_count(meta.get("current_page"),"current_page")
    per_page=_page_count(meta.get("per_page"),"per_page")
    total=_page_count(meta.get("total"),"total")
    if current is not None and current!=expected_page:
        raise SourceSchemaError("IIP: la pagina restituita non corrisponde alla richiesta")
    if expected_page>1 and (pages is None or pages<expected_page):
        raise SourceSchemaError("IIP: pagina oltre il totale dichiarato")
    if per_page is not None and not 1<=per_page<=IIP_MAX_PAGE_SIZE:
        raise SourceSchemaError("IIP: dimensione della pagina fuori dal limite supportato (50)")
    if "data" not in payload:
        raise SourceSchemaError("IIP: campo data assente nella risposta JSON")
    data=payload["data"]
    record_keys=None
    if data is None or data=={}:
        if pages!=0 and not (total==0 and pages==1 and current==1 and per_page is not None):
            raise SourceSchemaError("IIP: data vuoto senza conferma di zero risultati")
        messages=[]
    elif isinstance(data,list):
        messages=data
    elif isinstance(data,dict):
        # Accept a single identifiable record or an associative collection.
        # This compatibility path preserves source records and keys; it does
        # not claim the authenticated publisher schema has been verified.
        ids={"messageid","messageidentifier","ummid","id"}
        fields={re.sub(r"[^a-z0-9]","",k.lower()) for k in data}
        if ids & fields:
            messages=[data]
        elif data and all(isinstance(v,dict) and v for v in data.values()):
            record_keys=list(data.keys())
            messages=list(data.values())
        else:
            raise SourceSchemaError("IIP: oggetto data non riconducibile a messaggi")
    else:
        raise SourceSchemaError("IIP: data non è una lista o un oggetto JSON")
    if len(messages)>(per_page if per_page is not None else IIP_PAGE_SIZE):
        raise SourceSchemaError("IIP: la risposta supera la dimensione di pagina supportata")
    if any(not isinstance(r,dict) or not r for r in messages):
        raise SourceSchemaError("IIP: uno o più record non sono oggetti JSON validi")
    if (pages==0 and messages) or (pages is not None and pages>1 and not messages):
        raise SourceSchemaError("IIP: paginazione incompatibile con il numero di record")
    if not messages and (pages is None or payload.get("message")):
        raise SourceSchemaError("IIP: risposta vuota non confermata; consultare il portale")
    if total is not None:
        if total<len(messages) or (total>0 and not messages):
            raise SourceSchemaError("IIP: totale incompatibile con i messaggi ricevuti")
        if pages==0 and total!=0:
            raise SourceSchemaError("IIP: zero pagine con totale positivo")
        if pages==1 and total!=len(messages):
            raise SourceSchemaError("IIP: pagina unica con conteggio incompleto")
        if pages is not None and per_page is not None:
            expected=(total+per_page-1)//per_page
            if pages!=expected and not (total==0 and pages==1):
                raise SourceSchemaError("IIP: totale e numero di pagine incoerenti")
            if len(messages)!=min(max(0,total-(expected_page-1)*per_page),per_page):
                raise SourceSchemaError("IIP: conteggio della pagina incoerente")
    verified=(nested_pages is not None and current==expected_page and per_page is not None and total is not None)
    return {"messages":messages,"record_keys":record_keys,"pages":pages,
            "reported_total":total,"server_page_size":per_page,"pagination_verified":verified,
            "partial":pages is None or pages>1,"acquired":acquired,"cached":cached,"failed":failed,
            "pagination_diagnostic":iip_pagination_diagnostic(payload,pages,len(messages),page=expected_page),
            "platform":"IIP",**attribution("IIP")}


def load_iip(store,api_key,*,now=None,refresh=False,query_day=None):
    from .public_data import network_allowed
    if network_allowed() and (not api_key or not api_key.strip()):
        raise ValueError("Chiave IIP non valida.")
    now=now or utc_now()
    today=now.astimezone(ROME).date()
    if query_day is not None:
        if network_allowed() or refresh or query_day>=today:
            raise SourceSchemaError("IIP: edizioni storiche solo dalla cache.")
        today=query_day
    # Follow verified page metadata only; cap requests and preserve a valid
    # partial result when the publisher changes or a subsequent page fails.
    params={"from":today.isoformat(),"to":(today+timedelta(days=7)).isoformat(),
            "status":"active","size":IIP_PAGE_SIZE,"page":1}
    result=retrieve(store,key="iip-active-v2-"+today.isoformat(),name=GIE_CREDIT["IIP"],
                    url=IIP_SOURCE+"api",parse=parse_iip,ttl=timedelta(hours=2),
                    params=params,attempts=1,headers={"x-key":(api_key or "").strip(),"Accept":"application/json"},
                    timeout=(5,20),diagnostics=True,refresh=refresh,max_bytes=2_000_000)
    parts=[result]
    failure=False
    failure_fields={}
    if result["acquired"]>now and not network_allowed():
        raise SourceSchemaError("IIP: cache futura")
    verified=result.get("pagination_verified",False)
    if verified and not result.get("failed"):
        for page in range(2,min(result["pages"],IIP_MAX_PAGES)+1):
            def parse(text,acquired,**kwargs):
                return parse_iip(text,acquired,expected_page=page,**kwargs)
            try:
                part=retrieve(store,key=f"iip-active-v3-{today}-page-{page}",name=GIE_CREDIT["IIP"],
                    url=IIP_SOURCE+"api",parse=parse,ttl=timedelta(hours=2),
                    params={**params,"page":page},attempts=1,
                    headers={"x-key":(api_key or "").strip(),"Accept":"application/json"},
                    timeout=(5,20),diagnostics=True,refresh=refresh,max_bytes=2_000_000)
                if part["acquired"]>now and not network_allowed():
                    verified=False
                    break
                if not part.get("pagination_verified") or any(part[k]!=result[k] for k in ("pages","reported_total","server_page_size")):
                    verified=False
                    break
                parts.append(part)
                if part.get("failed"):break
            except (ValueError,SourceUnavailable) as error:
                detail=acquisition_diagnostic_fields(error)
                failure_fields={"refresh_reason_code":detail["reason_code"],"refresh_http_status":detail["http_status"],
                                "refresh_retry_after_seconds":detail.get("retry_after_seconds")}
                failure=True
                break
    messages=[]
    seen=set()
    for part in parts:
        for message in part["messages"]:
            identity=json.dumps(message,sort_keys=True,separators=(",",":"))
            if identity not in seen:
                messages.append(message)
                seen.add(identity)
    for part in parts:
        if part.get("failed"):
            failure_fields.update(refresh_reason_code=part.get("refresh_reason_code"),refresh_http_status=part.get("refresh_http_status"),
                                  refresh_retry_after_seconds=part.get("refresh_retry_after_seconds"))
    complete=verified and len(parts)==max(1,result["pages"]) and len(messages)==result["reported_total"]
    return {**result,**failure_fields,"messages":messages,"record_keys":result["record_keys"] if len(parts)==1 else None,
        "acquired":min(p["acquired"] for p in parts),"cached":any(p.get("cached") for p in parts),
        "failed":failure or any(p.get("failed") for p in parts),"partial":not complete,
        "pagination_verified":verified,"pagination_complete":complete,"pages_loaded":len(parts),
        "limit_reached":bool(result["pages"] and result["pages"]>IIP_MAX_PAGES),
        "pagination_diagnostic":{**result["pagination_diagnostic"],"returned_records":len(messages),
            "loaded_pages":len(parts),"complete":complete},
        "request_from":params["from"],"request_to":params["to"]}


def cached_iip(store,now):
    """Read the exact current active-query edition with networking prohibited."""
    from .public_data import cached_only
    if store is None:return None
    try:
        with cached_only():
            result=load_iip(store,None,now=now)
        if result["acquired"]<=now:return result
    except (ValueError,TypeError,KeyError,SourceUnavailable,OSError):
        pass
    return None


def cached_iip_for_day(store,now,day):
    """Recover bounded prior active editions whose windows contain the gas day.

    Each edition retains its own acquisition and pagination metadata. This is
    positive documentary evidence only, not a historical archive or coverage
    certification. Never make a network request or combine page totals.
    """
    from .public_data import cached_only
    today=now.astimezone(ROME).date()
    if store is None or day>=today:return None
    editions=[]
    with cached_only():
        # A seven-civil-day request can cover both gas-day boundary dates
        # only when its start is in [day-6, day].
        for offset in range(7):
            query_day=day-timedelta(days=offset)
            try:
                result=load_iip(store,None,now=now,query_day=query_day)
                if (result["acquired"]<=now and result["messages"]
                    and result["request_from"]<=str(day)<result["request_to"]):
                    editions.append(result)
            except (ValueError,TypeError,KeyError,SourceUnavailable,OSError):
                continue
    if not editions:return None
    editions.sort(key=lambda r:r["acquired"],reverse=True)
    return {**editions[0],"historical_active_copy":True,"historical_editions":editions}


def attributed_iip_json(result):
    return json.dumps({**attribution("IIP"),"retrieved_at":result["acquired"].isoformat(),
                       "pages":result["pages"],"partial":result["partial"],
                       "reported_total":result.get("reported_total"),"server_page_size":result.get("server_page_size"),
                       "request_from":result.get("request_from"),"request_to":result.get("request_to"),
                       "pagination_verified":result.get("pagination_verified",False),
                       "pagination_complete":result.get("pagination_complete",False),
                       "pages_loaded":result.get("pages_loaded",1),"limit_reached":result.get("limit_reached",False),
                       "record_keys":result.get("record_keys"),"pagination_diagnostic":result.get("pagination_diagnostic"),
                       "messages":result["messages"]},ensure_ascii=False,indent=2,allow_nan=False)
