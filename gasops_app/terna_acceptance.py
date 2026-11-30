"""Explicit current-window Terna acceptance, session-only and redacted."""
from datetime import datetime,date,timedelta
from time import monotonic
from math import isfinite
from uuid import UUID

from . import terna_power as power
from .public_data import SourceUnavailable,network_allowed,DIAGNOSTIC_CODES,safe_http_status

STATE="terna_live_acceptance_v1"
SNAPSHOT="terna_live_acceptance_power_v1"
MIN_INTERVAL=timedelta(minutes=1)
METRICS={"Actual Generation":"Thermal","Total Load":"load"}


def _coverage(item,metric,first,last):
    valid={}
    for row in (item or {}).get("rows",()):
        if row.get("metric")!=metric:continue
        try:
            day=date.fromisoformat(row["gas_day"])
            value=row["gwh"]
            from .entsog import _start
            step=60 if metric=="Thermal" else 15
            slots=int((_start(day+timedelta(days=1))-_start(day)).total_seconds()/(step*60))
            if (first<=day<=last and row["valid_slots"]==row["expected_slots"]==slots
                and value is not None and not isinstance(value,bool) and isfinite(value) and value>=0):
                valid.setdefault(day,set()).add(value)
        except (ValueError,TypeError,KeyError,OverflowError,ArithmeticError):
            continue
    days={d for d,values in valid.items() if len(values)==1}
    return {"valid":len(days),"expected":(last-first).days+1,
            "latest":max(days).isoformat() if days else None,
            "missing_days":[(first+timedelta(days=i)).isoformat() for i in range((last-first).days+1)
                            if first+timedelta(days=i) not in days]}


def _uuid(value):
    try:return str(UUID(str(value))) if value else None
    except (ValueError,TypeError,AttributeError):return None


def verify(state,client,secret,now):
    """Run only on explicit request; one OAuth and at most two service calls."""
    if not client or not secret or not network_allowed():return None
    previous=state.get(STATE)
    last_attempt=state.get("terna_power_attempt_v1")
    if previous:
        checked=datetime.fromisoformat(previous["checked_at"])
        if last_attempt is None or checked>last_attempt:last_attempt=checked
    if last_attempt is not None and timedelta(0)<=now-last_attempt<MIN_INTERVAL:return None
    state["terna_power_attempt_v1"]=now
    end=power.latest_day(now)
    first=end-timedelta(days=13)
    started=monotonic()
    item=None
    diagnostics={}
    try:
        with power.token_batch():
            item=power.load_power(client,secret,first,end,now=now)
        diagnostics=item.get("service_diagnostics",{})
        power.power_attempt(state,result=item)
        state[SNAPSHOT]=item
    except SourceUnavailable as error:
        diagnostics=getattr(error,"diagnostics",{})
        power.power_attempt(state,error=error)
    services={}
    for service,metric in METRICS.items():
        raw=diagnostics.get(service,{})
        oauth=diagnostics.get("OAuth",{})
        outcome=raw.get("outcome","deferred" if oauth else "not_recorded")
        if outcome not in ("acquired","partial","failed","deferred","not_recorded"):
            outcome="not_recorded"
        coverage=_coverage(item,metric,first,end)
        code=raw.get("reason_code")
        services[service]={**coverage,"outcome":outcome,"http_status":safe_http_status(raw.get("http_status")),
                           "reason_code":code if code in DIAGNOSTIC_CODES else None,
                           "business_id":_uuid(raw.get("business_id"))}
        detail=raw.get("timestamp_diagnostic")
        if isinstance(detail,dict) and detail.get("expected_minutes") in (15,60):
            counts=detail.get("rejected_by_reason")
            if isinstance(counts,dict):
                services[service]["timestamp_diagnostic"]={
                    "expected_minutes":detail["expected_minutes"],
                    "rejected_by_reason":{k:counts[k] for k in power.TIMESTAMP_REASONS
                        if type(counts.get(k)) is int and 0<counts[k]<=12000}}

    auth=diagnostics.get("OAuth",{})
    oauth={"status":"failed" if auth.get("outcome")=="failed" else "deferred" if auth else
                    "acquired" if any(r["outcome"] in ("acquired","partial","failed") for r in services.values()) else "not_recorded",
           "http_status":safe_http_status(auth.get("http_status")) if auth else None,
           "reason_code":auth.get("reason_code") if auth.get("reason_code") in DIAGNOSTIC_CODES else None}
    report={"schema_version":1,"checked_at":now.isoformat(),"first":first.isoformat(),"last":end.isoformat(),
            "scope":"Italy electricity; experimental gas-day aggregation",
            "oauth":oauth,"services":services,"duration_seconds":round(monotonic()-started,2),
            "coverage_passed":all(r["valid"]==r["expected"] and r["http_status"]==200 and r["outcome"] in ("acquired","partial") for r in services.values()),
            "operational_certification":False}
    state[STATE]=report
    return report
