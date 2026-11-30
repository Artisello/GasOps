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
    current=row.get(field)
    if not isinstance(current,Decimal) or not current.is_finite() or row.get("FlowDate")!=day.isoformat():
        return ("D−1 non disponibile","neutral")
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


def price_observation(item,attempts,day,as_of,kind,field):
    """Same local evidence gate for cards and frozen briefing. Never fetch."""
    result={"status":"missing","value":None,"acquired":None,"product":None,"change":None,"d1_reason":None}
    spec=g.DATASETS[kind]
    segment=spec.segments[0]
    if timestamp(as_of) is None or not g.FIRST_DAY<=day<=closed_gas_day(as_of):
        return {**result,"status":"outside_snapshot"}
    if not item or item.get("origin")!="api" or item.get("kind")!=kind or item.get("segment")!=segment:
        return result
    acquired=timestamp(item.get("acquired"))
    if acquired is None or acquired>as_of:
        return {**result,"status":"outside_snapshot"}
    try:
        g.validate_window(kind,segment,item["first"],item["last"],closed_gas_day(acquired))
        if not item["first"]<=day<=item["last"]:return result
        current=[r for r in item["rows"] if r["FlowDate"]==day.isoformat()]
        # Count every row, including null prices; never select a sole nonnull
        # product out of an ambiguous headline day.
        if item.get("ambiguous") or len(current)>1:
            return {**result,"status":"ambiguous"}
        if not current:return result
        observation=current[0]
        if any(not isinstance(observation.get(k),str) or not observation[k].strip() for k in spec.dimensions):
            return {**result,"status":"ambiguous"}
        value=observation.get(field)
        if not isinstance(value,Decimal) or not value.is_finite():return result
        ttl=RECENT_TTL if day>=closed_gas_day(as_of)-timedelta(days=6) else HISTORICAL_TTL
        stale=as_of-acquired>ttl or _failed_refresh(attempts,kind,segment,day,acquired,as_of)
        _,reason=previous_price(item,observation,field,day,kind)
        return {**result,"status":"stale" if stale else "available","value":value,
                "acquired":acquired,"product":observation.get("Product"),
                "change":price_change(item,observation,field,day,kind),"d1_reason":reason}
    except (ValueError,TypeError,KeyError,AttributeError,ArithmeticError):
        return {**result,"status":"outside_snapshot"}


def project(cache,attempts,day,as_of):
    if (not isinstance(day,date) or isinstance(day,datetime) or as_of.utcoffset() is None
        or not g.FIRST_DAY<=day<=closed_gas_day(as_of)):
        raise ValueError("Giorno gas non valido per il bollettino GME")
    rows=[]
    for kind,field,label in FIELDS:
        spec=g.DATASETS[kind]
        segment=spec.segments[0]
        rows.append({"label":label,"dataset":spec.name,"source_url":spec.source_url(segment),
                     **price_observation(cache.get((kind,segment)),attempts,day,as_of,kind,field)})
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
