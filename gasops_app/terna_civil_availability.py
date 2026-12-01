"""Private session-only, date/service-scoped MSD1 civil evidence.

No gas-day archive, model, AI, disk persistence or cross-edition arithmetic.
"""
from datetime import date,datetime,time,timedelta,timezone
from math import isfinite
from .data import ROME
from .freshness import timestamp
from .terna_wind_native import WIND_MW_BASIS_V1

STATE="terna_civil_availability_v1"
SERVICES={"load":"Load Forecast","wind":"Wind Production Forecast"}
TTL=timedelta(hours=24)
MAX_DAYS=8


def _row(kind,row,day):
    if not isinstance(row,dict) or row.get("civil_day")!=str(day):return None
    a=datetime.combine(day,time.min,ROME).astimezone(timezone.utc)
    b=datetime.combine(day+timedelta(days=1),time.min,ROME).astimezone(timezone.utc)
    minutes=row.get("minutes",15)
    if minutes not in (15,60) or (kind=="wind" and minutes!=15):return None
    if row.get("zones")!=7 or row.get("slots_per_zone")!=int((b-a).total_seconds()/(minutes*60)):return None
    value=row.get(kind+"_gwh")
    if type(value) not in (int,float) or not isfinite(value) or value<0:return None
    if kind=="wind" and (row.get("quantity_basis")!=WIND_MW_BASIS_V1 or row.get("issue_timestamp_verified") is not False):return None
    return {"value_gwh":value,"slots_per_zone":row["slots_per_zone"],"minutes":minutes,
            **({"reference_exact_match":row.get("reference_exact_match") is True} if kind=="wind" else {})}


def remember(state,first,last,checked,records,previews,*,now,selected=("load","wind")):
    """Update just requested dates/services; failures never delete another cell."""
    if not 0<=(last-first).days<7 or not timedelta(0)<=now-checked<=TTL:
        raise ValueError("Invalid civil capture scope")
    saved=dict(state.get(STATE,{}))
    for kind in selected:
        service=SERVICES[kind]
        record=records.get(service) or records.get("OAuth") or {}
        preview=previews.get(kind) or {}
        at=timestamp(preview.get("acquired"))
        valid_at=at is not None and checked<=at<=now
        for offset in range((last-first).days+1):
            day=first+timedelta(days=offset)
            key=kind+":"+str(day)
            prior=dict(saved.get(key,{}))
            prior_attempt=timestamp(prior.get("checked_at"))
            if prior_attempt is not None and prior_attempt>checked:continue
            rows=[r for r in preview.get("rows",[]) if isinstance(r,dict) and r.get("civil_day")==str(day)]
            candidate=_row(kind,rows[0],day) if valid_at and len(rows)==1 else None
            outcome="available" if candidate is not None else "not_available_in_response"
            prior.update(kind=kind,civil_day=str(day),checked_at=checked.isoformat(),outcome=outcome,
                         service_outcome=record.get("outcome"),http_status=record.get("http_status"),
                         reason_code=record.get("reason_code"))
            if candidate is not None:
                old_at=timestamp(prior.get("acquired"))
                if old_at is None or at>old_at:
                    prior.update(candidate,acquired=at.isoformat())
                elif at==old_at and any(prior.get(k)!=v for k,v in candidate.items()):
                    for k in ("value_gwh","slots_per_zone","minutes","reference_exact_match","acquired"):prior.pop(k,None)
                    prior["outcome"]="conflicting_copy"
            saved[key]=prior
    # Bound session storage by acquisition/attempt age and number of civil days.
    retained={}
    for kind in SERVICES:
        eligible=[(k,v) for k,v in saved.items() if v.get("kind")==kind
                  and (at:=timestamp(v.get("checked_at"))) is not None and timedelta(0)<=now-at<=TTL]
        for k,v in sorted(eligible,key=lambda item:(item[1]["civil_day"],item[1]["checked_at"]),reverse=True)[:MAX_DAYS]:
            retained[k]=v
    state[STATE]=retained


def rows(state,now):
    """Return display records with original vintage and explicit refresh outcome."""
    result=[]
    for item in state.get(STATE,{}).values():
        checked=timestamp(item.get("checked_at"))
        if checked is None or not timedelta(0)<=now-checked<=TTL:continue
        row=dict(item)
        at=timestamp(row.get("acquired"))
        if at is None or not timedelta(0)<=now-at<=TTL:
            for k in ("value_gwh","slots_per_zone","minutes","reference_exact_match","acquired"):row.pop(k,None)
            row["display_state"]="unavailable"
        elif row["outcome"]=="available":row["display_state"]="available"
        else:row["display_state"]="previous_copy"
        result.append(row)
    return sorted(result,key=lambda r:(r["civil_day"],r["kind"]))
