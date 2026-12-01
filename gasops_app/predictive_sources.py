"""Session-only feature adapters. Never silently mix sources, points or units."""
from datetime import timedelta
import pandas as pd
from .predictive import Covariate,series_from_rows
from .models import utc_now
from .weather_gas import fetch
from .weather import SOURCE as WEATHER
from .entsog import SOURCE as ENTSOG
from .data import ROME
from .terna_power import PORTAL
from .operational_sources import GIE_LINKS


def session_features(state):
    result={}
    saved=state.get("AGSI+_IT",{})
    agsi=saved.get("result")
    if agsi and agsi.get("scope")=="IT":
        data=agsi["frame"]
        result["storage"]=Covariate("Giacenze AGSI+ Italia",series_from_rows(data.to_dict("records"),"gas_day","stock_twh"),
          "TWh","Italia",GIE_LINKS["AGSI+"],
          "Valori pubblicati, possibili revisioni · acquisizione "+agsi["acquired"].isoformat())
    network=state.get("entsog_network_result_v1")
    if network:
        rows=[r for r in network.rows if r["indicator"]=="Physical Flow" and r["quality"]=="valido"]
        result["flow"]=Covariate("Flusso interconnessione "+network.point,series_from_rows(rows,"gas_day","value_gwh_d"),
               "GWh/d",network.point,ENTSOG,"Singolo punto/direzione · acquisizione "+network.acquired.isoformat())
    from .terna_power import quantity_usable
    terna=state.get("terna_power_v1")
    if terna and terna.get("power"):
        power=terna["power"]
        for metric,label in (("Thermal","Termoelettrico Terna (tutti i combustibili)"),("Wind","Eolico Terna"),("Photovoltaic","Fotovoltaico Terna"),("load","Fabbisogno Terna")):
            rows=[r for r in power["rows"] if quantity_usable(r) and r["metric"]==metric and r["gwh"] is not None]
            if rows:
                result["terna_"+metric]=Covariate(label,series_from_rows(rows,"gas_day","gwh"),"GWh elettrici","Italia",PORTAL,
                    "Agg. gas day sperimentale, timestamp assunto inizio intervallo · "+power["acquired"])
    # Use the versioned historical catalog rather than only the last 14-day
    # download. Observed values only, no forward programmes in this lab.
    from .data_analyst import catalog
    from .models import utc_now
    items,_=catalog(state,utc_now())
    for key in ("terna_Thermal","terna_Wind","terna_Photovoltaic","terna_load","terna_residual_wind_solar"):
        item=items.get(key)
        if item is not None:
            values=item.values.copy()
            values.index=pd.to_datetime(values.index)
            result[key]=Covariate(item.label,values,item.unit,item.scope,item.url,item.status+" · "+item.origin)
    # Archived ENTSOG flows and capacity are distinct point/direction series.
    from .entsog_vintages import STATE,SELECT,records
    from .entsog_network import NAMES
    batches=state.get(STATE,[])
    point=state.get(SELECT)
    if point:
        for ind in ("Physical Flow","Allocation","Firm Technical","Firm Booked","Firm Available"):
            rows=records(batches,point,ind,utc_now(),strict=True)
            if rows:
                result["entsog_"+ind]=Covariate(NAMES[ind]+" "+point,series_from_rows(rows,"day","gwh"),
                    "GWh/d",point,ENTSOG,"Ultimo vintage acquisito; analisi retrospettiva")
    return {k:v for k,v in result.items() if not v.values.dropna().empty}


WEATHER_HISTORY_DAYS=1096


def weather_windows(first,last):
    """Bound requests to calendar-year slices, including leap years."""
    while first<=last:
        end=min(last,first.replace(month=12,day=31))
        yield first,end
        first=end+timedelta(days=1)


def historical_weather(store,frame,now,*,snapshot=None):
    observed=frame["demand_gwh"].dropna()
    if observed.empty:raise ValueError("Storico domanda assente per il meteo.")
    last=min(observed.index.max().date(),now.astimezone(ROME).date()-timedelta(days=7))
    first=max(observed.index.min().date(),last-timedelta(days=WEATHER_HISTORY_DAYS-1))
    if (last-first).days<70:
        raise ValueError("Storico insufficiente per il meteo.")
    chunks=[]
    for a,b in weather_windows(first,last):
        expected=pd.date_range(a,b,freq="D")
        piece=None
        if snapshot and snapshot["acquired"].utcoffset() is not None and snapshot["acquired"]<=now:
            candidate=snapshot["frame"].loc[str(a):str(b)]
            if candidate.index.equals(expected) and candidate["hdd"].notna().all():
                piece=(candidate,snapshot["acquired"],snapshot["cached"],snapshot["failed"])
        if piece is None:
            piece=fetch(store,a,b,"era5")
        weather,at,cached,failed=piece
        if at.utcoffset() is None or at>max(now,utc_now()) or not weather.index.equals(expected):
            raise ValueError("Copertura o acquisizione meteo non valida.")
        chunks.append(piece)
    weather=pd.concat([p[0] for p in chunks])
    values=weather["hdd"]
    if not values.notna().any():
        raise ValueError("Archivio meteo assente.")
    common=int(values.reindex(observed.index).notna().sum())
    acquired=[p[1] for p in chunks]
    provenance=("ERA5 storico realizzato · giorno gas 06–06 Europe/Rome · ritardo modellistico di 7 giorni"
                f" · {int(values.notna().sum())}/{len(values)} giorni HDD validi"
                f" · {common} giorni comuni non traslati con la domanda"
                f" · acquisizioni {min(acquired).isoformat()} – {max(acquired).isoformat()}")
    if any(p[3] for p in chunks):provenance+=" · cache dopo errore"
    elif all(p[2] for p in chunks):provenance+=" · cache"
    return Covariate("HDD base 18 °C",values,"°C · giorno","Milano/Roma/Napoli, pesi uguali",WEATHER,provenance)
