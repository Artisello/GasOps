"""Recent Italian sectoral exit flows via ENTSOG's public, keyless API.

Mapping reviewed from Bruegel tracker workbook (blob 9daf527c9f601432ada9f10d6a411214f1ac2132).
No supply, storage capacity, trading prices or official national coverage are inferred.
Live endpoint contract must be verified before claiming successful deployment.
"""
from calendar import monthrange
from copy import deepcopy
from functools import lru_cache
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
import json
import math
import re

import pandas as pd

from .data import ROME, Bundle, frame_bundle, utc_starts
from .models import Kind, Origin, utc_now
from .public_data import SourceUnavailable, SourceSchemaError, retrieve
from .store import Store

URL = "https://transparency.entsog.eu/api/v1/operationaldatas"
SOURCE = "https://transparency.entsog.eu/"
# Live browser and hosted probes measured 29–40 s for narrow requests.
# Provider server execution cap: 60 s; retain a bounded read margin.
READ_TIMEOUT = 65
POINTS = {
    "it-tso-0001dis-00005exit": "distribution_gwh",
    "it-tso-0001fnc-00006exit": "power_gwh",
    "it-tso-0001fnc-00005exit": "industry_gwh",
}
FIELDS = tuple(POINTS.values())
# Preserve operator/point key capitalization specified by the API; the
# direction remains lowercase. Normalization is for matching responses only.
QUERY_POINTS = tuple(point[:-4].upper() + point[-4:] for point in POINTS)
MAX_MONTHS = 13
# Preserve the existing interactive loader default and bound.
FORECAST_MONTHS = 37  # calendar-month scan ceiling, not the forecast horizon
FORECAST_DAYS = 1096  # shared inclusive daily coverage window


@dataclass
class Month:
    values: dict
    flags: dict
    retrieved_at: datetime
    cached: bool
    failed: bool
    valid_slots: int = 0
    expected_slots: int = 0
    metadata_warning: bool = False
    revisions: dict = field(default_factory=dict)
    publications: dict = field(default_factory=dict)
    refresh_reason_code: str | None = None
    refresh_http_status: int | None = None
    refresh_retry_after_seconds: int | None = None
    conflicting_cells: set = field(default_factory=set)


def _start(day):
    return datetime.combine(day,time(6),ROME).astimezone(timezone.utc)


def gas_timestamp(value):
    try:
        if not isinstance(value,str):
            raise ValueError("not a timestamp")
        stamp = datetime.fromisoformat(value.replace("Z","+00:00"))
    except ValueError as exc:
        raise SourceSchemaError("Timestamp ENTSOG non riconosciuto") from exc
    if stamp.tzinfo is not None:
        local = stamp.astimezone(ROME)
        if local.time() != time(6):
            raise SourceSchemaError("Intervallo ENTSOG non allineato al giorno gas italiano.")
        return local.date(), stamp.astimezone(timezone.utc), False
    # A naive timestamp is accepted only if the 06:00 local or equivalent UTC
    # convention uniquely matches the Italian gas-day boundary. Preserve a flag.
    day = stamp.date()
    expected = _start(day)
    if stamp.time() == time(6) or stamp == expected.replace(tzinfo=None):
        return day, expected, True
    raise SourceSchemaError("Timestamp senza offset ENTSOG non riconducibile alle 06:00.")


def parse_month(payload: dict, first: date, last: date, retrieved_at: datetime,
                *, cached=False, failed=False, allow_partial=False) -> Month:
    if not isinstance(payload,dict):
        raise SourceSchemaError("Risposta ENTSOG non valida.")
    items = payload.get("operationalData",payload.get("operationaldatas"))
    if not isinstance(items,list):
        raise SourceSchemaError("Array operationalData assente")
    if not items:
        raise SourceSchemaError("Nessun record restituito",code="no_observation")
    if len(items)>=500:
        raise SourceSchemaError("Limite risposta raggiunto (500 record)")
    meta=payload.get("meta") or {}
    if not isinstance(meta,dict):
        raise SourceSchemaError("Metadati ENTSOG non validi")
    def meta_int(field,default=None,*,allow_unlimited=False):
        value=meta.get(field,default)
        if value is None:return None
        if allow_unlimited and str(value)=="-1":return -1
        if isinstance(value,bool) or not re.fullmatch(r"\d{1,9}",str(value)):
            raise SourceSchemaError("Conteggi ENTSOG non validi",code="pagination_invalid")
        return int(value)
    count=meta_int("count")
    total=meta_int("total")
    offset=meta_int("offset",0)
    limit=meta_int("limit",500,allow_unlimited=True)
    if offset!=0 or (count is not None and count!=len(items)):
        raise SourceSchemaError("Conteggio o offset di pagina incoerente",code="record_count_mismatch")
    if (total is not None and total<len(items)) or (limit is not None and limit!=-1 and limit<=len(items)):
        raise SourceSchemaError("Risposta ENTSOG incompleta: conteggio o limite di pagina incoerente",code="pagination_incomplete")
    # Missing metadata cannot establish revision completeness, even if the
    # requested day/sector grid is numerically complete.
    metadata_missing=count is None or total is None
    total_discrepant=total is not None and total!=len(items)
    metadata_warning=metadata_missing or total_discrepant
    if total is not None and total!=len(items) and count!=len(items):
        raise SourceSchemaError("Risposta ENTSOG incompleta: conteggio o limite di pagina incoerente",code="pagination_incomplete")
    fingerprints={json.dumps(item,sort_keys=True,separators=(",",":"),ensure_ascii=False) for item in items}
    duplicate_records=len(fingerprints)!=len(items)
    metadata_warning=metadata_warning or duplicate_records
    grouped, notes = {}, {}
    for item in items:
        required={"operatorKey","pointKey","directionKey","indicator","periodType","unit","periodFrom","periodTo"}
        if not isinstance(item,dict) or not required<=item.keys():
            raise SourceSchemaError("Record ENTSOG privo di uno o più campi obbligatori")
        point = (str(item["operatorKey"])+str(item["pointKey"])+str(item["directionKey"])).lower()
        if point not in POINTS or item["indicator"]!="Physical Flow" or str(item["periodType"]).lower()!="day":
            raise SourceSchemaError("Punto, indicatore o granularità ENTSOG inattesi.")
        if str(item["unit"]).strip().lower()!="kwh/d":
            raise SourceSchemaError("Unità ENTSOG non riconosciuta; atteso kWh/d.")
        day,start,naive=gas_timestamp(item["periodFrom"])
        end_day,end,end_naive=gas_timestamp(item["periodTo"])
        if end_day!=day+timedelta(days=1) or end!=_start(end_day) or start!=_start(day):
            raise SourceSchemaError("Intervallo ENTSOG non giornaliero.")
        if not first<=day<=last:
            continue
        key=(day,POINTS[point])
        value=item.get("value")
        na=str(item.get("isNA","false")).lower() in ("true","1")
        if value is None or value=="" or na:
            number=None
        else:
            if isinstance(value,bool):
                raise SourceSchemaError("Valore ENTSOG non numerico.")
            try:
                number=float(value)
            except (ValueError,TypeError,OverflowError) as exc:
                raise SourceSchemaError("Valore di flusso ENTSOG non numerico") from exc
            if not math.isfinite(number) or number<0:
                raise SourceSchemaError("Flusso ENTSOG non valido.")
            number/=1_000_000
        # Conflicting releases remain missing, never pick an arbitrary version.
        raw_revision = item.get("lastUpdateDateTime", item.get("lastUpdateDate"))
        try:
            stamp = datetime.fromisoformat(raw_revision.replace("Z", "+00:00"))
            if stamp.tzinfo is None or stamp > retrieved_at:
                stamp = None
        except (AttributeError, ValueError):
            stamp = None
        from .entsog_publication import classify
        publication=classify("Physical Flow",item.get("flowStatus"))
        grouped.setdefault(key,set()).add((stamp,number,publication))
        flag=notes.setdefault(day,set())
        if total_discrepant:flag.add("metadati_totale_discordante")
        if metadata_missing:flag.add("metadati_mancanti")
        if duplicate_records:flag.add("record_duplicati")
        # Status belongs to the selected revision, not every historical release.
        if naive or end_naive:
            flag.add("timestamp_senza_offset_allineato")
    values,revisions,publications={},{},{}
    conflicts=set()
    for key, candidates in grouped.items():
        ordered = all(stamp is not None for stamp,_,_ in candidates)
        latest = max(stamp for stamp,_,_ in candidates) if ordered else None
        selected=[(value,status) for stamp,value,status in candidates if not ordered or stamp == latest]
        amounts={value for value,_ in selected}
        states={status for _,status in selected}
        publications[key]=next(iter(states)) if len(states)==1 else "mixed"
        if latest is not None:
            revisions[key] = latest
        if len(amounts)==1:
            values[key]=next(iter(amounts))
        else:
            values[key]=None
            conflicts.add(key)
            notes[key[0]].add("versioni_in_conflitto")
    expected={(first+timedelta(days=i),field)
              for i in range((last-first).days+1) for field in FIELDS}
    complete=sum(values.get(key) is not None for key in expected)
    if total_discrepant and complete!=len(expected) and not allow_partial:
        raise SourceSchemaError(f"Copertura ENTSOG incompleta: {complete}/{len(expected)} valori giorno-settore validi; "
                                f"ricevuti {len(items)}, totale dichiarato {total}")
    if complete!=len(expected):
        # For the most recent window, preserve individually validated records.
        # This is not a complete response: missing and conflicting slots
        # remain missing; never assume their values or revision status.
        for day,field in expected:
            if values.get((day,field)) is None:
                notes.setdefault(day,set()).add("copertura_parziale")
    if allow_partial and not complete:
        raise SourceSchemaError("Nessuna cella SRG valida nella finestra.",
                                code="conflicting_records" if conflicts else "no_observation")
    if not allow_partial and not any(
            all(values.get((day,field)) is not None for field in FIELDS) for day in notes):
        raise SourceSchemaError("Nessun giorno con i tre aggregati ENTSOG completi.")
    return Month(values,notes,retrieved_at,cached,failed,complete,len(expected),metadata_warning,
                 revisions,publications,conflicting_cells=conflicts)


def _last_completed(now: datetime) -> date:
    local=now.astimezone(ROME)
    current=local.date() if local.time()>=time(6) else local.date()-timedelta(days=1)
    return current-timedelta(days=1)


def month_windows(last: date, months: int=MAX_MONTHS):
    if not 1<=months<=FORECAST_MONTHS:
        raise SourceSchemaError("Numero di mesi fuori limite.")
    start=last.replace(day=1)
    for _ in range(months):
        end=min(last,start.replace(day=monthrange(start.year,start.month)[1]))
        yield start,end
        start=(start-timedelta(days=1)).replace(day=1)


def monthly_key(first):
    return f"entsog-srg-three-v4-{first:%Y-%m}"


# Retain only bounded, already validated public payloads in process memory.
# The complete raw edition and its original date are the key, not just
# a timestamp: same-stamp corrections and database replacement stay visible.
@lru_cache(maxsize=96)
def _parsed_cached_edition(raw,first,last,at):
    return parse_month(json.loads(raw),first,last,at,cached=True,allow_partial=True)


def _cached_edition(raw,first,last,at):
    # Bound retained raw payloads (at most 24 MiB for 96 UTF-8 editions).
    # Larger valid copies remain supported but are not retained in memory.
    if len(raw.encode("utf-8"))>256*1024:
        return parse_month(json.loads(raw),first,last,at,cached=True,allow_partial=True)
    # Month contains mutable mappings; never expose the shared cached object.
    return deepcopy(_parsed_cached_edition(raw,first,last,at))


def _cached_window(entry,first,last,now,*,clip_month=False):
    try:
        if entry is None:return None
        stamp,raw=entry
        at=datetime.fromisoformat(stamp)
        if at.utcoffset() is None or at>now:return None
        closed=_last_completed(at)
        end=min(last,closed) if clip_month else last
        if not first<=end<=closed:return None
        return _cached_edition(raw,first,end,at)
    except (ValueError,TypeError,KeyError,SourceUnavailable):return None


def cached_month(store,first,last,now):
    """Bounded raw monthly cache read with the original acquisition date."""
    return _cached_window(store.cached_bounded(monthly_key(first),max_bytes=1_000_000),
                          first,last,now,clip_month=True)


def monthly_parser(store,first,last,now,*,allow_partial):
    prior=cached_month(store,first,last,now) if store is not None else None
    return _window_parser(first,last,prior,allow_partial=allow_partial,clip_month=True)


def _window_parser(first,last,prior,*,allow_partial=True,clip_month=False):
    """Reject silent omissions of previously valid cells in a fresh response.

    Explicit nulls and conflicting editions remain meaningful evidence and
    are not filled from older data. The normal retrieval fallback retains
    the original raw payload and acquisition timestamp after rejection.
    """
    protected={key for key,value in prior.values.items() if value is not None} if prior is not None else set()
    def parse(text,at,**kwargs):
        cached=kwargs.get("cached",False)
        closed=_last_completed(at)
        end=min(last,closed) if cached and clip_month else last
        if not first<=end<=closed:
            raise SourceSchemaError("Finestra SRG parzialmente aperta alla data di acquisizione.")
        month=parse_month(json.loads(text),first,end,at,
                          allow_partial=allow_partial or cached,**kwargs)
        if not cached and protected.difference(month.values):
            raise SourceSchemaError("Risposta SRG omette valori già acquisiti; copia precedente conservata.",
                                    code="pagination_incomplete")
        return month
    return parse


def load_history_month(store,first,last,*,now,refresh=False):
    if first.day!=1 or first.month!=last.month or first.year!=last.year or last>_last_completed(now):
        raise SourceSchemaError("Finestra mensile SRG non valida.")
    parse=monthly_parser(store,first,last,now,allow_partial=True)
    return retrieve(store,key=monthly_key(first),name="ENTSOG · storico SRG",
        url=URL,parse=parse,ttl=timedelta(days=30),attempts=1,
        timeout=(5,READ_TIMEOUT),diagnostics=True,refresh=refresh,
        params=query_params(first,last))


HISTORY_SLICE_CACHE="entsog-srg-history-slice-v1:"


def history_slices(first,last):
    """Fixed non-overlapping chunks within a civil month, at most seven days."""
    if first.day!=1 or first.year!=last.year or first.month!=last.month or last<first:
        raise ValueError("Mese SRG non valido.")
    while first<=last:
        end=min(last,first+timedelta(days=6))
        yield first,end
        first=end+timedelta(days=1)


def history_slice_key(first,last):
    return f"{HISTORY_SLICE_CACHE}{first}:{last}"


def cached_history_slices(store,first,last,now):
    """Only deterministic exact keys; never scan arbitrary historic windows."""
    windows=tuple(history_slices(first,last))
    keys={history_slice_key(a,b):(a,b) for a,b in windows}
    entries=store.cached_exact_batch(keys,max_bytes=5_000_000,per_entry=1_000_000)
    copies=[]
    for key,entry in entries.items():
        a,b=keys[key]
        if (month:=_cached_window(entry,a,b,now)) is not None:
            copies.append((a,b,month))
    return copies


def load_history_slice(store,first,last,*,now,refresh=False):
    month_start=first.replace(day=1)
    month_end=first.replace(day=monthrange(first.year,first.month)[1])
    if (first,last) not in tuple(history_slices(month_start,month_end)) or last>_last_completed(now):
        raise SourceSchemaError("Finestra breve SRG non valida.")
    key=history_slice_key(first,last)
    prior=_cached_window(store.cached_bounded(key,max_bytes=1_000_000),first,last,now)
    return retrieve(store,key=key,name="ENTSOG · recupero breve SRG",
        url=URL,params=query_params(first,last),parse=_window_parser(first,last,prior),ttl=timedelta(days=30),
        attempts=1,timeout=(5,READ_TIMEOUT),diagnostics=True,refresh=refresh)


def combine(months: list[Month], first: date, last: date, *, documentary_only=False) -> Bundle:
    if not months:
        raise SourceUnavailable("ENTSOG non disponibile; scegli Eurostat o l’archivio locale.")
    data,notes,revisions,publications,acquisitions={},{},{},{},{}
    candidates={}
    recomputed={"copertura_parziale","versioni_in_conflitto","aggregati_incompleti"}
    for month in months:
        for day,flags in month.flags.items():
            if first<=day<=last:
                notes.setdefault(day,set()).update(set(flags)-recomputed)
        for key,value in month.values.items():
            if first<=key[0]<=last:
                candidates.setdefault(key,set()).add((month.revisions.get(key),value,
                    month.publications.get(key,"unknown"),month.retrieved_at,key in month.conflicting_cells))
    for key,editions in candidates.items():
        # A dated provider revision outranks an undated copy. Tied revisions
        # are evaluated together, never resolved by retrieval or input order.
        known=[e[0] for e in editions if e[0] is not None]
        revision=max(known) if known else None
        selected=[e for e in editions if e[0]==revision]
        amounts={e[1] for e in selected}
        states={e[2] for e in selected}
        data[key]=next(iter(amounts)) if len(amounts)==1 else None
        if len(amounts)>1 or any(e[4] for e in selected):
            notes.setdefault(key[0],set()).add("versioni_in_conflitto")
        publications[key]=next(iter(states)) if len(states)==1 else "mixed"
        revisions[key]=revision
        acquisitions[key]=max(e[3] for e in selected)
    periods=pd.date_range(first,last,freq="D")
    rows=[]
    latest=None
    for stamp,utc in zip(periods,utc_starts(periods,"daily"),strict=True):
        day=stamp.date()
        row={field:data.get((day,field)) for field in FIELDS}
        complete=all(v is not None for v in row.values())
        flags=set(notes.get(day,set()))
        states={publications.get((day,field),"missing") for field in FIELDS}
        publication=next(iter(states)) if len(states)==1 else "mixed"
        flags.add("publication_"+publication)
        contributing=[acquisitions[(day,field)] for field in FIELDS if row[field] is not None]
        if contributing:flags.add("acquisition_oldest="+min(contributing).isoformat())
        if complete and publication=="confirmed":
            from .entsog_confirmation import _chronology
            verified=all(_chronology(day,acquisitions[(day,field)],revisions[(day,field)]) for field in FIELDS)
            flags.add("srg_chronology_verified" if verified else "srg_chronology_unverified")
        if not complete:
            flags.add("aggregati_incompleti")
            if day in notes:flags.add("copertura_parziale")
        else:
            latest=day
        rows.append({**row,"demand_gwh":sum(row.values()) if complete else None,
                     "period":day.isoformat(),"timestamp_utc":utc.isoformat(),
                     "energy_unit":"GWh","source_flag":" ".join(sorted(flags))})
    if latest is None and (not documentary_only or not any(row[field] is not None for row in rows for field in FIELDS)):
        raise SourceUnavailable("ENTSOG: nessun giorno completo.")
    return frame_bundle(pd.DataFrame(rows),Origin(
        name="ENTSOG · aggregati di prelievo SRG",kind=Kind.HISTORICAL,grain="daily",
        fields=("demand_gwh",*FIELDS),url=SOURCE,retrieved_at=max(m.retrieved_at for m in months),
        latest_period=latest.isoformat() if latest is not None else None,cached=all(m.cached for m in months),
        refresh_failed=any(m.failed for m in months),
        description="Somma dei tre aggregati di uscita Snam Rete Gas (distribuzione, termoelettrico, industria) "
                    "pubblicati come Physical Flow su ENTSOG. Valori giornalieri kWh/d divisi per 1.000.000 "
                    "per ottenere GWh per giorno gas; nessun fattore orario aggiunto. "
                    "Proxy dei prelievi del perimetro SRG, non totale nazionale certificato. "
                    "Le distribuzioni non coincidono necessariamente con i soli consumi domestici. "
                    "Mapping Bruegel; nessun dato mancante trasformato in zero. Status e revisioni "
                    "della fonte possono cambiare. Non include offerta, scorte o prezzi."
    ))


def query_params(first: date, last: date):
    return {"pointDirection":",".join(QUERY_POINTS),"from":first.isoformat(),
            "to":last.isoformat(),"indicator":"Physical Flow","periodType":"day",
            "timeZone":"CET","limit":500,"operatorKey":"IT-TSO-0001","directionKey":"exit","offset":0}


RANGE_CACHE = "entsog-srg-window-v1:"


def load_range(store, first, last, *, now=None, refresh=False):
    now=now or utc_now()
    if not 0 <= (last-first).days < 31 or last > _last_completed(now):
        raise SourceSchemaError("Seleziona da 1 a 31 giorni gas conclusi.")
    key=f"{RANGE_CACHE}{first}:{last}"
    prior=_cached_window(store.cached_bounded(key,max_bytes=1_000_000),first,last,now) if store is not None else None
    return retrieve(store,key=key,name="ENTSOG · prelievi SRG",
        url=URL,params=query_params(first,last),parse=_window_parser(first,last,prior),ttl=timedelta(hours=12),
        attempts=1,timeout=(5,READ_TIMEOUT),diagnostics=True,refresh=refresh)


def cached_ranges(store, first, last, now, *, stratified=False):
    """Read validated SRG windows; optional coverage-oriented metadata budget.

    A single newest-first limit can hide older days when revision traffic
    generates many overlapping recent keys. Forecast reads reserve 24
    candidates for each 30-day segment (at most three), deduplicated.
    """
    results = []
    if stratified:
        if not 0<=(last-first).days<90:
            raise ValueError("Finestra SRG fuori limite")
        entries={}
        right=last
        while right>=first:
            left=max(first,right-timedelta(days=29))
            for key,edition,size in store.cached_entries(RANGE_CACHE,window=(left,right),limit=24):
                entries[(key,edition)]=size
            right=left-timedelta(days=1)
        candidates=[(key,edition,size) for (key,edition),size in entries.items()]
    else:
        candidates=store.cached_entries(RANGE_CACHE,window=(first,last),limit=24)
    for key,edition,size in candidates:
        if size>1_000_000:
            continue
        try:
            left,right = map(date.fromisoformat,key[len(RANGE_CACHE):].split(":"))
            entry=store.cached_bounded(key,max_bytes=1_000_000,fetched_at=edition)
            if (month:=_cached_window(entry,left,right,now)) is not None:
                results.append((left,right,month))
        except (ValueError,TypeError,KeyError):
            continue
    return results


def cached_windows(store,first,last,now):
    """Same bounded SRG observations for the map and demand forecast."""
    last=min(last,_last_completed(now))
    if first>last:return []
    windows=cached_ranges(store,max(first,last-timedelta(days=89)),last,now,stratified=True)
    closed=_last_completed(now)
    for left,right in month_windows(last,FORECAST_MONTHS):
        if right<first:break
        end=left.replace(day=monthrange(left.year,left.month)[1])
        available_end=min(end,closed)
        month=cached_month(store,left,available_end,now)
        if month is not None:windows.append((left,available_end,month))
        if end<=closed:
            windows.extend((a,b,copy) for a,b,copy in cached_history_slices(store,left,end,now)
                           if b>=first and a<=last)
    return windows


def load(store: Store, *, refresh=False, now: datetime|None=None, months=MAX_MONTHS) -> tuple[Bundle,str|None]:
    """Fetch bounded monthly windows sequentially; cache completed older months.

    Refresh current and preceding month only. Stop after an unavailable older
    month rather than hammering the public API. No silent synthetic fallback.
    """
    if not 1<=months<=MAX_MONTHS:
        raise SourceSchemaError("Numero di mesi fuori limite per il caricamento interattivo.")
    now = now or utc_now()
    last=_last_completed(now)
    loaded=[]
    warnings=[]
    earliest=last.replace(day=1)
    for i,(first,end) in enumerate(month_windows(last,months)):
        parse=monthly_parser(store,first,end,now,allow_partial=i==0)
        try:
            month=retrieve(store,key=f"entsog-srg-three-v4-{first:%Y-%m}",name="ENTSOG",
                url=URL,parse=parse,ttl=timedelta(hours=12 if i<2 else 24*30),
                refresh=refresh and i<2,attempts=1,timeout=(5,READ_TIMEOUT),diagnostics=True,
                params=query_params(first,end))
        except SourceUnavailable as exc:
            warnings.append(f"{first:%m/%Y}: {exc}")
            # Early-month publication lag is possible; try the preceding month once.
            if i==0:
                continue
            break
        loaded.append(month)
        earliest=first
        if month.expected_slots and month.valid_slots<month.expected_slots:
            warnings.append(f"{first:%m/%Y}: copertura parziale ENTSOG {month.valid_slots}/{month.expected_slots} valori giorno-settore; soltanto i giorni completi contribuiscono al totale.")
    monthly_count = len(loaded)
    windows = cached_ranges(store,last-timedelta(days=89),last,now) if store is not None else []
    if windows:
        earliest = min(earliest,*(first for first,_,_ in windows))
        loaded = sorted((*loaded,*(window for _,_,window in windows)),key=lambda item:item.retrieved_at)
        if not monthly_count and not refresh:
            warnings.clear()
    if not loaded:
        raise SourceUnavailable("ENTSOG non disponibile. " + " ".join(warnings))
    bundle=combine(loaded,earliest,last)
    if monthly_count<months:
        warnings.append("Storico parziale: nessuna sostituzione con dati di esempio.")
    if any(m.metadata_warning for m in loaded):
        warnings.append("ENTSOG: metadati mancanti, discordanti o record ripetuti; completezza delle revisioni non certificata.")
    if bundle.origin.refresh_failed:
        warnings.append("Una o più finestre usano l’ultima cache valida.")
    if (last-date.fromisoformat(bundle.origin.latest_period)).days>2:
        warnings.append("Ultimo giorno completo non recente: verifica pubblicazione e disponibilità.")
    return bundle," ".join(warnings) or None
