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


def _valid_days(item,metric,first,last,*,quantitative=False):
    """Exactly one complete observation per day/category; reject duplicates."""
    by_day={}
    for row in (item or {}).get("rows",()):
        if row.get("metric")!=metric:continue
        try:
            day=date.fromisoformat(row["gas_day"])
            if first<=day<=last:by_day.setdefault(day,[]).append(row)
        except (ValueError,TypeError,KeyError):continue
    days=set()
    for day,rows in by_day.items():
        if len(rows)!=1:continue
        row=rows[0]
        try:
            value=row["gwh"]
            slots=power.expected_slot_counts(day,metric)
            if (type(row["expected_slots"]) is int and type(row["valid_slots"]) is int
                and row["valid_slots"]==row["expected_slots"] and row["expected_slots"] in slots
                and value is not None and not isinstance(value,bool) and isfinite(value) and value>=0
                and (not quantitative or power.quantity_usable(row))):
                days.add(day)
        except (ValueError,TypeError,KeyError,OverflowError,ArithmeticError):continue
    return days


def _coverage_days(days,first,last):
    return {"valid":len(days),"expected":(last-first).days+1,
            "latest":max(days).isoformat() if days else None,
            "missing_days":[(first+timedelta(days=i)).isoformat() for i in range((last-first).days+1)
                            if first+timedelta(days=i) not in days]}


def _coverage(item,metric,first,last,*,quantitative=False):
    return _coverage_days(_valid_days(item,metric,first,last,quantitative=quantitative),first,last)


def generation_coverage(item,first,last):
    temporal={m:_valid_days(item,m,first,last) for m in power.SOURCES}
    quantitative={m:_valid_days(item,m,first,last,quantitative=True) for m in power.SOURCES}
    return {"temporal":_coverage_days(set.intersection(*temporal.values()),first,last),
            "quantitative":_coverage_days(set.intersection(*quantitative.values()),first,last),
            "categories":{m:{"temporal":_coverage_days(temporal[m],first,last),
                             "quantitative":_coverage_days(quantitative[m],first,last)} for m in power.SOURCES},
            "provider_definition_confirmed":False}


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
    generation=generation_coverage(item,first,end)
    for service,metric in METRICS.items():
        raw=diagnostics.get(service,{})
        oauth=diagnostics.get("OAuth",{})
        outcome=raw.get("outcome","deferred" if oauth else "not_recorded")
        if outcome not in ("acquired","partial","failed","deferred","not_recorded"):
            outcome="not_recorded"
        coverage=generation["temporal"] if service=="Actual Generation" else _coverage(item,metric,first,end)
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
    report={"schema_version":2,"checked_at":now.isoformat(),"first":first.isoformat(),"last":end.isoformat(),
            "scope":"Italy electricity; experimental gas-day aggregation",
            "oauth":oauth,"services":services,"duration_seconds":round(monotonic()-started,2),
            "coverage_passed":all(r["valid"]==r["expected"] and r["http_status"]==200 and r["outcome"] in ("acquired","partial") for r in services.values()),
            "generation_coverage":generation,
            "quantity_gate_passed":generation["quantitative"]["valid"]==generation["quantitative"]["expected"]
                and services["Actual Generation"]["http_status"]==200
                and services["Actual Generation"]["outcome"] in ("acquired","partial"),
            "operational_certification":False,
            "quantity_diagnostic":power.quantity_diagnostic((item or {}).get("rows",[]))}
    state[STATE]=report
    return report


def acceptance_summary(state,now):
    """Read-only review of existing session evidence, never a new API call.

    The two checks have different purposes and timestamps. Do not silently
    reuse yesterday's or pre-normalization evidence as today's acceptance.
    """
    day=power.latest_day(now)
    today=now.astimezone(power.ROME).date()
    def recent(item):
        try:
            checked=datetime.fromisoformat(item["checked_at"])
            return timedelta(0)<=now-checked<=timedelta(hours=24)
        except (ValueError,TypeError,KeyError,AttributeError):return False
    observed=state.get(STATE) or {}
    probe=state.get("terna_all_probe_v1") or {}
    observed_current=(recent(observed) and observed.get("schema_version")==2
        and observed.get("last")==str(day) and observed.get("first")==str(day-timedelta(days=13)))
    services=probe.get("services",{})
    probe_current=recent(probe)
    checks=[]
    for service in ("OAuth","Actual Generation","Total Load","Load Forecast","Wind Production Forecast"):
        row=services.get(service,{})
        expected_day=str(day if service in ("Actual Generation","Total Load") else today)
        current=probe_current and (service=="OAuth" or row.get("coverage",{}).get("day")==expected_day)
        access=probe_current and row.get("oauth")=="OK" and row.get("status")==("OK" if service=="OAuth" else "HTTP 200")
        coverage=row.get("coverage",{})
        complete=current and access and (service=="OAuth" or
            (coverage.get("expected")== (len(power.SOURCES) if service=="Actual Generation" else 1)
             and coverage.get("valid")==coverage.get("expected")))
        checks.append({"service":service,"access_verified":bool(access),"coverage_verified":bool(complete),
                       "period":coverage.get("day"),"checked_at":probe.get("checked_at")})
    gates={"observed_14_days":bool(observed_current and observed.get("coverage_passed")),
           "generation_quantity_method":bool(observed_current and observed.get("quantity_gate_passed")),
           "five_service_checks":all(r["coverage_verified"] for r in checks)}
    return {"schema_version":1,"reviewed_at":now.isoformat(),"gas_day":str(day),
            "observed_checked_at":observed.get("checked_at"),"observed_report_current":bool(observed_current),
            "services":checks,"gates":gates,"all_selected_gates_passed":all(gates.values()),
            "provider_definition_confirmed":False,"operational_certification":False,
            "limitation":"Session evidence only; separate capture times; no independent provider or deployment attestation."}
