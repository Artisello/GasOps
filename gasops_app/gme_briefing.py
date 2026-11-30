"""Read-only local GME briefing. Never attach authenticated values to a Run."""
from datetime import date,datetime,timedelta
from decimal import Decimal
from . import gme_market as g
from .gas_calendar import closed_gas_day
from .italiano import numero
from .freshness import timestamp

STATE="assistant_gme_briefings_v1"
RECENT_TTL=timedelta(hours=1)
HISTORICAL_TTL=timedelta(hours=12)
FIELDS=(("igi","Price","IGI · GME"),("prices","WeightedAveragePrice","Prezzo medio di remunerazione · GME"))


def previous_price(item,row,field,day,kind):
    """Exact previous gas day, same dataset dimensions and same field."""
    previous_day=day-timedelta(days=1)
    if item.get("first") is not None and previous_day<item["first"] or item.get("last") is not None and previous_day>item["last"]:
        return None,"outside_window"
    candidates=[r for r in item["rows"] if r["FlowDate"]==previous_day.isoformat()]
    if not candidates:return None,"missing_day"
    dimensions=g.DATASETS[kind].dimensions
    matches=[r for r in candidates if all(r.get(k)==row.get(k) for k in dimensions)]
    if not matches:return None,"scope_mismatch"
    if len(matches)!=1:return None,"ambiguous"
    previous=matches[0].get(field)
    if previous is None:return None,"missing_measure"
    if not isinstance(previous,Decimal) or not previous.is_finite():return None,"invalid_measure"
    return previous,"available"


D1_REASONS={
    "outside_window":"giorno precedente fuori dalla finestra acquisita",
    "missing_day":"nessuna riga per il giorno precedente nella risposta acquisita",
    "scope_mismatch":"giorno presente, perimetro non coincidente",
    "ambiguous":"più righe per lo stesso perimetro",
    "missing_measure":"giorno presente, misura assente nella risposta",
    "invalid_measure":"misura precedente non valida",
}


def price_change(item,row,field,day,kind):
    """Compare exact D−1 and all dataset identity dimensions."""
    previous,status=previous_price(item,row,field,day,kind)
    if status!="available":
        return ("D−1 non disponibile","neutral")
    delta=row[field]-previous
    direction="up" if delta>0 else "down" if delta<0 else "neutral"
    arrow="↑" if delta>0 else "↓" if delta<0 else "→"
    absolute=numero(delta,3,signed=delta!=0)
    pct=numero(delta/previous*100,2,signed=delta!=0)+"%" if previous>0 else None
    return (f"{arrow} {absolute} €/MWh"+(f" ({pct})" if pct else "")+" · D−1",direction)


def _failed_refresh(attempts,kind,segment,day,acquired,as_of):
    """Return a boolean only; never retain raw provider errors."""
    for window,(checked,error) in attempts.items():
        if (window[:2]==(kind,segment) and window[2]<=day<=window[3]
            and error and checked and acquired<=checked<=as_of):
            return True
    return False


def project(cache,attempts,day,as_of):
    if (not isinstance(day,date) or isinstance(day,datetime) or as_of.utcoffset() is None
        or not g.FIRST_DAY<=day<=closed_gas_day(as_of)):
        raise ValueError("Giorno gas non valido per il bollettino GME")
    rows=[]
    for kind,field,label in FIELDS:
        spec=g.DATASETS[kind]
        segment=spec.segments[0]
        row={"label":label,"dataset":spec.name,"source_url":spec.source_url(segment),
             "status":"missing","value":None,"acquired":None,"product":None,"change":None}
        rows.append(row)
        item=cache.get((kind,segment))
        if not item or item.get("origin")!="api" or item.get("kind")!=kind or item.get("segment")!=segment:
            continue
        acquired=timestamp(item.get("acquired"))
        if acquired is None or acquired>as_of:
            row["status"]="outside_snapshot"
            continue
        if not item["first"]<=day<=item["last"]:
            continue
        current=[r for r in item["rows"] if r["FlowDate"]==day.isoformat()]
        if len(current)>1:
            row["status"]="ambiguous"
            continue
        if not current or not isinstance(current[0].get(field),Decimal) or not current[0][field].is_finite():
            continue
        observation=current[0]
        ttl=RECENT_TTL if day>=closed_gas_day(as_of)-timedelta(days=6) else HISTORICAL_TTL
        stale=as_of-acquired>ttl or _failed_refresh(attempts,kind,segment,day,acquired,as_of)
        change=("D−1 non disponibile","neutral")
        if item["first"]<=day-timedelta(days=1):
            change=price_change(item,observation,field,day,kind)
        row.update(status="stale" if stale else "available",value=observation[field],
                   acquired=acquired,product=observation.get("Product"),change=change)
    return {"day":day,"as_of":as_of,"rows":rows}


def remember(state,report_id,cache,attempts,day,as_of,*,fresh=False,authorized=False):
    """Immutable session-only sidecar; no history recapture or persistent write."""
    if not authorized:
        state.pop(STATE,None)
        return None
    saved=state.get(STATE,{})
    if report_id not in saved and fresh:
        saved={**saved,report_id:project(cache,attempts,day,as_of)}
        state[STATE]=dict(list(saved.items())[-12:])
    return saved.get(report_id)
