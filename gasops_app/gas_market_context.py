"""Gas-first overview context. No acquisition, forecast promotion or balance mutation."""
from datetime import date,timedelta
from decimal import Decimal
from math import isfinite

from .data import ROME
from .freshness import timestamp
from .terna_power import (PREVIOUS_POWER,POWER_DIAGNOSTICS,latest_day,
                          expected_slot_counts,quantity_usable)
from .terna_acceptance import SNAPSHOT
from .briefing_market_sources import CACHE


def finite(value):
    try:
        if isinstance(value,bool) or not isfinite(value):return None
        return float(value)
    except (ValueError,TypeError,OverflowError,ArithmeticError):return None


def power_observation(state,metric,day,now,*,allow_previous=False):
    """Select a complete day and edition independently, never sum copies.

    Historical selection is exact. Default overview may show a dated previous
    observation (up to 3 days), never a future observation or a forecast.
    """
    end=min(day,latest_day(now))
    first=day-timedelta(days=3) if allow_previous else day
    if first>end:return None
    candidates=(state.get("terna_power_v1",{}).get("power"),
                state.get(CACHE,{}).get("power"),state.get(SNAPSHOT),
                state.get(PREVIOUS_POWER,{}).get(metric))
    by_day={}
    for candidate in candidates:
        if not candidate:continue
        try:
            at=timestamp(candidate["acquired"])
            if at is None or at>now:continue
            groups={}
            for r in candidate["rows"]:
                if r.get("metric")!=metric:continue
                d=date.fromisoformat(r["gas_day"])
                if first<=d<=end:groups.setdefault(d,[]).append(r)
            for d,rows in groups.items():
                valid=None
                if len(rows)==1:
                    r=rows[0];v=finite(r.get("gwh"));n=r.get("expected_slots")
                    if (v is not None and v>=0 and type(n) is int and
                        type(r.get("valid_slots")) is int and r["valid_slots"]==n and
                        n in expected_slot_counts(d,metric) and quantity_usable(r)):
                        valid=(v,n,r.get("quantity_basis"))
                by_day.setdefault(d,[]).append((at,valid,bool(candidate.get("warning"))))
        except (ValueError,TypeError,KeyError,AttributeError,ArithmeticError):continue
    for d,editions in sorted(by_day.items(),reverse=True):
        at=max(x[0] for x in editions)
        current=[x for x in editions if x[0]==at]
        values={x[1] for x in current}
        if len(values)!=1 or None in values:continue
        value,slots,basis=next(iter(values))
        service="Total Load" if metric=="load" else "Actual Generation"
        records=state.get(POWER_DIAGNOSTICS,{})
        attempt=records.get(service) or records.get("OAuth") or {}
        checked=timestamp(attempt.get("at"))
        review=bool(any(x[2] for x in current) or
                    checked is not None and at<=checked<=now and attempt.get("outcome") in ("failed","partial","deferred"))
        return {"value":value,"day":d,"acquired":at,"slots":slots,"quantity_basis":basis,
                "previous":d!=day,"review":review,"stale":now-at>timedelta(hours=24)}
    return None


def acer_observation(results,field,now,*,last=None):
    """Latest finite field, not latest complete multi-field row."""
    end=min(last,now.astimezone(ROME).date()) if last else now.astimezone(ROME).date()
    cells={}
    for result in results:
        if result is None:continue
        try:
            at=timestamp(result.acquired)
            if at is None or at>now:continue
            for row in result.rows:
                d=date.fromisoformat(row["date"])
                if d>end:continue
                v=finite(row.get(field))
                # Retain explicit nulls in newest editions of a date.
                cells.setdefault(d,[]).append((at,v,result))
        except (ValueError,TypeError,KeyError,AttributeError):continue
    for d,editions in sorted(cells.items(),reverse=True):
        at=max(x[0] for x in editions)
        current=[x for x in editions if x[0]==at]
        values={x[1] for x in current}
        if len(values)!=1 or None in values:continue
        value=next(iter(values))
        return {"value":value,"day":d,"acquired":at,
                "review":any(x[2].failed or "utente" in x[2].provenance.lower() for x in current),
                "stale":now-at>timedelta(hours=24) or (now.astimezone(ROME).date()-d).days>4}
    return None


def gas_power_measure(status,now):
    m=next((c.measure for c in status.components if c.id=="power"),None)
    if m is None or m.gas_day!=status.gas_day or m.status!="observed":return None
    at=timestamp(m.retrieved_at);v=finite(m.value)
    if at is None or at>now or v is None or v<0 or m.unit!="GWh/d":return None
    if not 0<m.coverage.valid==m.coverage.expected:return None
    return {"value":v,"day":m.gas_day,"acquired":at,
            "review":m.freshness=="partial" or bool(m.warnings),
            "stale":m.freshness=="stale"}


def civil_preview(state,kind,today,now):
    """Current civil preview only, separate from observations and gas model."""
    from .terna_wind_native import WIND_MW_BASIS_V1
    key="terna_civil_load_preview_v1" if kind=="load" else "terna_civil_wind_preview_v1"
    item=state.get(key) or {}
    at=timestamp(item.get("acquired"))
    if at is None or not timedelta(0)<=now-at<=timedelta(hours=24):return None
    rows=[r for r in item.get("rows",[]) if r.get("civil_day")==str(today)]
    if len(rows)!=1:return None
    r=rows[0]
    from .gas_calendar import gas_day_bounds
    # Civil day length is computed separately from the gas day.
    from datetime import datetime,time,timezone
    a=datetime.combine(today,time.min,ROME).astimezone(timezone.utc)
    b=datetime.combine(today+timedelta(days=1),time.min,ROME).astimezone(timezone.utc)
    slots=int((b-a).total_seconds()/900)
    if r.get("zones")!=7 or r.get("slots_per_zone")!=slots:return None
    if kind=="wind" and r.get("quantity_basis")!=WIND_MW_BASIS_V1:return None
    value=finite(r.get(kind+"_gwh"))
    if value is None or value<0:return None
    return {"value":value,"day":today,"acquired":at,"slots":slots}
