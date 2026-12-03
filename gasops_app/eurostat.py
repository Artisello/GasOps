"""Bilancio mensile italiano del gas naturale da Eurostat nrg_cb_gasm."""

from datetime import datetime, timedelta, timezone
import json
import math
import re

import pandas as pd

from .data import Bundle, frame_bundle, utc_starts
from .models import Kind, Origin
from .public_data import retrieve,SourceSchemaError
from .store import Store

URL = "https://ec.europa.eu/eurostat/api/dissemination/statistics/1.0/data/nrg_cb_gasm"
SOURCE_PAGE = "https://doi.org/10.2908/nrg_cb_gasm"
PARAMETERS = {"freq": "M", "siec": "G3000", "unit": "TJ_GCV", "geo": "IT"}
SERIES = {
    "IC_OBS": "demand_gwh",
    "IC_CAL_MG": "supply_gwh",
    "IPRD": "production_gwh",
    "IMP": "imports_gwh",
    "EXP": "exports_gwh",
    "STK_CHG_MG": "stock_change_gwh",
}
CACHE_KEY = "eurostat-nrg_cb_gasm-IT-bilancio-TJ_GCV"
COUNTRIES = {"IT":"Italia","DE":"Germania"}


def _parameters(geo):
    if geo not in COUNTRIES:
        raise ValueError("Perimetro Eurostat non supportato.")
    return {**PARAMETERS,"geo":geo}


def _indexed(items: dict | list, position: int):
    return items.get(str(position)) if isinstance(items, dict) else items[position]


def _index(raw,size):
    if isinstance(raw,list):
        if any(not isinstance(k,str) for k in raw) or len(set(raw))!=len(raw):
            raise ValueError("Categorie Eurostat duplicate o non valide")
        raw={k:i for i,k in enumerate(raw)}
    if (not isinstance(raw,dict) or len(raw)!=size or any(type(v) is not int for v in raw.values())
            or set(raw.values())!=set(range(size))):
        raise ValueError("Indice Eurostat non valido")
    return raw


def _cells(raw,size,*,status=False):
    # JSON-stat permits dense arrays, sparse cell objects and a global status.
    if status and isinstance(raw,str):return raw
    if isinstance(raw,list):
        if len(raw)!=size:raise ValueError("Dimensione osservazioni Eurostat non valida")
    elif isinstance(raw,dict):
        if any(not isinstance(k,str) or not re.fullmatch(r"0|[1-9]\d*",k) or int(k)>=size for k in raw):
            raise ValueError("Posizione osservazione Eurostat non valida")
    else:raise ValueError("Osservazioni JSON-stat non riconosciute")
    if status and any(v is not None and not isinstance(v,str) for v in (raw.values() if isinstance(raw,dict) else raw)):
        raise ValueError("Stato osservazione Eurostat non valido")
    return raw


def parse(payload: dict, retrieved_at: datetime, *, cached: bool = False, failed: bool = False, geo: str = "IT") -> Bundle:
    parameters=_parameters(geo)
    if not isinstance(payload,dict):raise ValueError("Risposta Eurostat non riconosciuta")
    warning=payload.get("warning")
    if isinstance(warning,dict) and warning.get("status")==413 and str(warning.get("label","")).startswith("ASYNCHRONOUS_RESPONSE"):
        raise SourceSchemaError("Eurostat: elaborazione asincrona in corso.",code="deferred")
    if payload.get("source") != "ESTAT" or payload.get("class") != "dataset":
        raise ValueError("Risposta Eurostat non riconosciuta")
    dimensions = payload["dimension"]
    codes, sizes = payload["id"], payload["size"]
    if (len(codes) != len(sizes) or set(codes) != {*parameters, "nrg_bal", "time"} or len(set(codes)) != len(codes)
            or any(type(n) is not int or not 1<=n<=500 for n in sizes)):
        raise ValueError("Dimensioni Eurostat non riconosciute")
    indices={field:_index(dimensions[field]["category"]["index"],sizes[codes.index(field)]) for field in codes}
    for field, code in parameters.items():
        if sizes[codes.index(field)] != 1 or indices[field] != {code: 0}:
            raise ValueError(f"Filtro Eurostat non valido ({field})")
    balances = indices["nrg_bal"]
    balance_size = sizes[codes.index("nrg_bal")]
    if set(balances) != SERIES.keys() or set(balances.values()) != set(range(balance_size)):
        raise ValueError("Voci del bilancio Eurostat non riconosciute")
    time_index = indices["time"]
    time_size = sizes[codes.index("time")]
    if set(time_index.values()) != set(range(time_size)) or not 1 <= time_size <= 500:
        raise ValueError("Asse mensile Eurostat non valido")
    strides = {code: math.prod(sizes[i + 1:]) for i, code in enumerate(codes)}
    cells=math.prod(sizes)
    values, flags = _cells(payload["value"],cells),_cells(payload.get("status",{}),cells,status=True)
    ordered = sorted(time_index.items())
    if any(not re.fullmatch(r"\d{4}-(?:0[1-9]|1[0-2])", month) for month, _ in ordered):
        raise ValueError("Mese Eurostat non valido")

    periods = pd.DatetimeIndex([f"{month}-01" for month, _ in ordered])
    rows = []
    for (month, index), stamp in zip(ordered, utc_starts(periods, "monthly"), strict=True):
        row = {"period": f"{month}-01", "timestamp_utc": stamp.isoformat(), "energy_unit": "GWh"}
        row_flags = set()
        for code, field in SERIES.items():
            position = balances[code] * strides["nrg_bal"] + index * strides["time"]
            value = _indexed(values, position)
            if value is not None and (
                type(value) not in (float, int) or not math.isfinite(value)
                or (value < 0 and field != "stock_change_gwh")
            ):
                raise ValueError(f"Valore Eurostat non valido ({code})")
            flag = flags if isinstance(flags,str) else _indexed(flags, position)
            if flag:
                row_flags.update(flag.split())
            row[field] = None if value is None else value / 3.6
        row["source_flag"] = " ".join(sorted(row_flags))
        rows.append(row)

    frame = pd.DataFrame(rows)
    frame[list(SERIES.values())] = frame[list(SERIES.values())].apply(pd.to_numeric)
    if frame["demand_gwh"].notna().sum() == 0:
        raise ValueError("Consumi del perimetro richiesto assenti nella risposta Eurostat")
    # Il segno MOS GAS è positivo in caso di aumento delle scorte.
    frame["net_imports_gwh"] = frame["imports_gwh"] - frame["exports_gwh"]
    frame["storage_gwh"] = (-frame["stock_change_gwh"]).clip(lower=0)
    return frame_bundle(frame, Origin(
        name="Eurostat · "+COUNTRIES[geo], kind=Kind.HISTORICAL, grain="monthly",
        fields=(*SERIES.values(), "net_imports_gwh", "storage_gwh"), url=SOURCE_PAGE,
        retrieved_at=retrieved_at,
        latest_period=frame.loc[frame["demand_gwh"].notna(),"period"].max(),
        published_at=_published(payload["updated"]),
        description=f"nrg_cb_gasm ({geo}, G3000). Consumo osservato (IC_OBS) e disponibilità contabile "
                    "(consumo interno calcolato MOS GAS, IC_CAL_MG). Produzione, importazioni, esportazioni e "
                    "variazione scorte in TJ a PCS, divisi per 3,6 per ottenere GWh. La variazione scorte è positiva "
                    "in accumulo. Il contributo di prelievo netto è max(0, −variazione scorte).",
        cached=cached, refresh_failed=failed,
    ))


def _published(raw):
    stamp=datetime.fromisoformat(raw)
    if stamp.utcoffset() is None:raise ValueError("Aggiornamento Eurostat senza timezone")
    return stamp.astimezone(timezone.utc)


def _parse_text(text: str, fetched_at: datetime, **kwargs) -> Bundle:
    return parse(json.loads(text), fetched_at, **kwargs)


def load(store: Store, *, refresh: bool = False, geo: str = "IT") -> Bundle:
    parameters=_parameters(geo)
    def parse_country(text,fetched_at,**kwargs):
        return _parse_text(text,fetched_at,geo=geo,**kwargs)
    return retrieve(
        store, key=f"eurostat-nrg_cb_gasm-{geo}-bilancio-TJ_GCV", name="Eurostat", url=URL, parse=parse_country,
        ttl=timedelta(hours=8), refresh=refresh, publication="eurostat", diagnostics=True,
        timeout=(5,20),attempts=1,headers={"Accept":"application/json"},
        params={**parameters, "nrg_bal": tuple(SERIES), "lang": "EN", "sinceTimePeriod": "2018-01"},
    )
