"""Private session-only descriptive valuation; not settlement."""
from datetime import date,datetime
from decimal import Decimal as D,InvalidOperation,localcontext
import re
import pandas as pd
from .gas_calendar import gas_day_bounds,closed_gas_day
from .jarvis_archive import merge_extracts,record_dict
from .freshness import timestamp

LIMIT=("Prodotto quantità × prezzo di riferimento, non costo sostenuto, credito/debito, "
       "prezzo marginale, fattura o settlement. Segno della fonte conservato senza inferire il verso monetario. "
       "Estratti dichiarati dall'utente, autenticità e semantica originaria non certificate.")

def _decimal(value):
    if value is None or isinstance(value,bool):return None
    try:
        v=D(str(value))
        return v if v.is_finite() and abs(v)<=D("1e15") else None
    except (InvalidOperation,ValueError,TypeError):return None

def quantity(state,day,now,basis):
    out={"basis":basis,"day":day,"value_mwh":None,"status":"missing","evidence":None}
    if now.utcoffset() is None or not isinstance(day,date) or isinstance(day,datetime) or day>closed_gas_day(now):
        return {**out,"status":"open_or_invalid_day"}
    start,stop=gas_day_bounds(day)
    if basis=="reported":
        rows=[r for r in state.get("jarvis_aggregate_archive_v1",{}).get("records",())
              if r.family=="balance" and r.metric=="system_imbalance_reported" and r.scope=="SRG"
              and r.gas_day==day and r.published_at<=now]
        if not rows:return out
        try:rows=merge_extracts((),rows)
        except ValueError:return {**out,"status":"conflict"}
        latest=max(r.published_at for r in rows)
        selected=[r for r in rows if r.published_at==latest]
        if len(selected)!=1:return {**out,"status":"conflict"}
        r=selected[0];value=_decimal(r.value)
        if (value is None or r.unit not in ("GWh","MWh") or r.published_at<stop
            or r.stage not in ("provisional","definitive") or not r.report_ref):
            return {**out,"status":"incompatible"}
        return {**out,"status":"declared_"+r.stage,"value_mwh":value*(1000 if r.unit=="GWh" else 1),
                "evidence":record_dict(r)}
    if basis!="expected":raise ValueError("Base non riconosciuta")
    frame=state.get("jarvis_public_snapshot_v1",{}).get("versions")
    if not isinstance(frame,pd.DataFrame) or not {"gas_day","published_at","sas_gwh"}<=set(frame.columns):return out
    records=[]
    for _,r in frame.loc[frame.gas_day==day].iterrows():
        at=timestamp(r["published_at"])
        if at is None:return {**out,"status":"incompatible"}
        if start<=at<stop and at<=now:records.append((at,_decimal(r["sas_gwh"])))
    if not records:return out
    last=max(t for t,_ in records)
    candidates={v for t,v in records if t==last}
    if len(candidates)!=1:return {**out,"status":"conflict"}
    v=candidates.pop()
    if v is None:return out
    return {**out,"status":"declared_expected","value_mwh":v*1000,
            "evidence":{"metric":"sas_gwh","unit":"GWh","value":str(v),"published_at":last.isoformat()}}

def manual_reference(day,price_day,value,reference,*,authorized=False):
    v=_decimal(value)
    if not authorized or price_day!=day or v is None or not isinstance(reference,str):
        return None
    reference=reference.strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._:/()+-]{0,119}",reference):return None
    # Block obvious wrong-market or wrong-period labels. User must still
    # verify the actual instrument; a free-text label is not certification.
    if re.search(r"cmem|\bpun\b|mensil|monthly|elettric|electric",reference,re.I):return None
    return {"day":day,"value":v,"unit":"€/MWh","label":reference,"origin":"user_declared_authorized"}

def gme_references(cache,attempts,day,now,*,authorized=False):
    if not authorized:return []
    from .gme_briefing import project
    try:data=project(cache,attempts,day,now)
    except ValueError:return []
    return [{"day":day,"value":r["value"],"unit":"€/MWh","label":r["label"],
             "origin":"restricted_gme","acquired":r["acquired"],"product":r["product"]}
            for r in data["rows"] if r["status"]=="available" and r["value"] is not None]

def value(quantity,reference):
    if not reference or quantity.get("day")!=reference.get("day") or reference.get("unit")!="€/MWh":return None
    if quantity.get("status") not in ("declared_expected","declared_provisional","declared_definitive"):return None
    q,p=_decimal(quantity.get("value_mwh")),_decimal(reference.get("value"))
    if q is None or p is None:return None
    with localcontext() as ctx:
        ctx.prec=50
        return {"signed_eur":q*p,"magnitude_eur":abs(q*p),"quantity_mwh":q,"price_eur_mwh":p,
                "classification":"indicative_only","settlement":False}
