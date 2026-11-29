"""Retrospective joint monthly shocks; not a point-in-time trading calibration."""
from dataclasses import dataclass
from hashlib import sha256
import json
from math import isfinite

import numpy as np
import pandas as pd

from .models import Kind
from .data import utc_starts

FIELDS=("demand_gwh","supply_gwh","price_eur_mwh")
MIN_ROWS=24
MAX_MONTHS=60


@dataclass(frozen=True)
class JointHistory:
    dates: tuple[str,...]
    shocks: tuple[tuple[float,float,float],...]
    source_sha256: str
    cutoff: str
    expected: int
    source_acquired: str
    price_acquired: str

    def __post_init__(self):
        n=len(self.dates)
        if not MIN_ROWS<=n<=self.expected<=MAX_MONTHS or n*5<self.expected*4:
            raise ValueError("Campione congiunto insufficiente.")
        if len(self.shocks)!=n or tuple(sorted(set(self.dates)))!=self.dates:
            raise ValueError("Date congiunte duplicate o incoerenti.")
        for day,row in zip(self.dates,self.shocks,strict=True):
            stamp=pd.Timestamp(day)
            if stamp.day!=1 or stamp.date().isoformat()!=day or day>self.cutoff:
                raise ValueError("Periodo congiunto non valido.")
            if len(row)!=3 or not all(isfinite(x) for x in row) or min(row[:2])< -1:
                raise ValueError("Shock storico non valido.")

    def values(self):
        return np.asarray(self.shocks,dtype=float)

    def metadata(self):
        values=self.values()
        varying=np.ptp(values,axis=0)>0
        corr={}
        for i,j,name in ((0,1,"demand_supply"),(0,2,"demand_price"),(1,2,"supply_price")):
            corr[name]=float(np.corrcoef(values[:,i],values[:,j])[0,1]) if varying[i] and varying[j] else None
        rows=[{"period":d,"demand_relative":r[0],"supply_relative":r[1],"price_delta_eur_mwh":r[2]}
              for d,r in zip(self.dates,self.shocks,strict=True)]
        digest=sha256(json.dumps(rows,sort_keys=True,allow_nan=False).encode()).hexdigest()
        return {"version":1,"scope":"IT_monthly_accounting_Eurostat_ARERA",
                "method":"seasonal_volume_relative_and_previous_month_price_error",
                "source_sha256":self.source_sha256,"shock_sha256":digest,"cutoff":self.cutoff,
                "source_acquired":self.source_acquired,"price_acquired":self.price_acquired,
                "n":len(rows),"expected":self.expected,"missing":self.expected-len(rows),
                "first_period":self.dates[0],"last_period":self.dates[-1],
                "correlations":corr,"rows":rows,"historical_vintages_verified":False}


def build(bundle,usable,now,cutoff):
    """Use one validated source bundle, exact calendar lags and closed months."""
    origin=bundle.origin
    companions=[p for p in origin.companions if "price_eur_mwh" in p.fields]
    if (origin.name!="Eurostat · Italia" or origin.grain!="monthly" or origin.archive
        or origin.kind not in (Kind.LIVE,Kind.HISTORICAL) or not set(FIELDS)<=set(origin.fields)
        or len(companions)!=1 or companions[0].name!="ARERA · CMEM,m"
        or companions[0].kind not in (Kind.LIVE,Kind.HISTORICAL)):
        raise ValueError("Servono Eurostat Italia e ARERA CMEM,m mensili nello stesso perimetro.")
    price=companions[0]
    if now.utcoffset() is None or any(p.refresh_failed or p.retrieved_at>now or
            p.published_at is not None and p.published_at>p.retrieved_at for p in (origin,price)):
        raise ValueError("Acquisizioni non aggiornate o cronologia non valida.")
    if cutoff is None:raise ValueError("Mese di riferimento assente.")
    end=pd.Timestamp(cutoff)
    if pd.isna(end) or end.tzinfo is not None or end.day!=1 or end!=end.normalize():
        raise ValueError("Mese di riferimento non valido.")
    closed=utc_starts(pd.DatetimeIndex([end+pd.offsets.MonthBegin(1)]),"monthly")[0].to_pydatetime()
    if closed>min(now,origin.retrieved_at,price.retrieved_at):
        raise ValueError("Il mese di riferimento non era concluso all’acquisizione.")
    idx=usable.index
    if (not isinstance(idx,pd.DatetimeIndex) or idx.tz is not None or not idx.is_unique
        or not idx.is_monotonic_increasing or not idx.is_month_start.all() or not (idx==idx.normalize()).all()):
        raise ValueError("Calendario mensile non valido.")
    frame=usable.loc[:end,list(FIELDS)].asfreq("MS")
    if frame.empty or end not in frame.index:
        raise ValueError("Mese di riferimento assente.")
    # Exclude leading periods before both lag definitions can be formed;
    # interior missing values remain in the denominator.
    first_price=frame.price_eur_mwh.first_valid_index()
    if first_price is None:raise ValueError("Prezzo storico assente.")
    first=max(frame.index[0]+pd.DateOffset(months=12),first_price+pd.DateOffset(months=1),
              end-pd.DateOffset(months=MAX_MONTHS-1))
    calendar=pd.date_range(first,end,freq="MS")
    dates=[];shocks=[]
    for month in calendar:
        current=frame.loc[month] if month in frame.index else None
        year=month-pd.DateOffset(months=12)
        previous=month-pd.DateOffset(months=1)
        if current is None or year not in frame.index or previous not in frame.index:continue
        d,s,p=map(float,current)
        d0,s0=map(float,frame.loc[year,list(FIELDS[:2])])
        p0=float(frame.at[previous,FIELDS[2]])
        if not all(isfinite(x) for x in (d,s,p,d0,s0,p0)) or min(d,s)<0 or min(d0,s0)<=0:continue
        row=(d/d0-1,s/s0-1,p-p0)
        if not all(isfinite(x) for x in row):continue
        dates.append(month.date().isoformat());shocks.append(row)
    if len(dates)<MIN_ROWS or len(dates)*5<len(calendar)*4:
        raise ValueError(f"Campione congiunto insufficiente: {len(dates)}/{len(calendar)} mesi; minimo 24 e copertura 80%.")
    if pd.Timestamp(dates[-1])<end-pd.DateOffset(months=2):
        raise ValueError("Ultimi shock congiunti troppo distanti dal mese di riferimento.")
    return JointHistory(tuple(dates),tuple(shocks),bundle.fingerprint,end.date().isoformat(),len(calendar),
                        origin.retrieved_at.isoformat(),price.retrieved_at.isoformat())
