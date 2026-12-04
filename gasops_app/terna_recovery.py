"""Authenticated Terna retrieval with scoped reuse of validated observations."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Lock
from time import monotonic

from . import terna_power,terna_forward
from .terna_cache import OBSERVED
from .data import ROME
from .freshness import timestamp
from .models import utc_now
from .public_data import acquisition_diagnostic_fields

ATTEMPTS="terna_recovery_attempts_v1"
JOB="terna_recovery_job_v1"
GATE="terna_recovery_gate_v1"
GATE_STATES=frozenset(("offline","profile_not_authorized","historical_selection","credentials_missing",
                       "running","cooldown","worker_busy","worker_failed","completed"))
TTL={"power":timedelta(hours=12),"forward":timedelta(hours=6)}
_LOCK=Lock()
_POOL=ThreadPoolExecutor(max_workers=1,thread_name_prefix="gasops-terna-session")
_BUSY=False
_LAST=None
_ACTIVE=None


def plan(state,now,*,force=False):
    work=[]
    for kind,ttl in TTL.items():
        row=state.get(ATTEMPTS,{}).get(kind,{})
        at=timestamp(row.get("at"))
        if at is None or at>now:
            work.append(kind);continue
        denied=row.get("http_status") in (401,403,429)
        wait=timedelta(hours=6) if denied else timedelta(hours=1) if row.get("outcome")!="acquired" else timedelta(minutes=1) if force else ttl
        if now-at>=wait:work.append(kind)
    return tuple(work)


def acquire(client,secret,work,*,clock=utc_now,reuse=True):
    """Reuse token within this batch; never return secrets or raw errors."""
    records={};items={};service_records={};civil_capture=None
    with terna_power.token_batch():
        blocked=False
        for kind in work:
            if kind not in TTL or blocked:continue
            now=clock()
            row={"at":now.isoformat(),"outcome":"failed","reason_code":None,"http_status":None}
            diagnostics={}
            queried=True
            try:
                if kind=="power":
                    end=terna_power.latest_day(now)
                    item,queried=OBSERVED.acquire(terna_power.load_power,client,secret,end-timedelta(days=13),end,now=now,reuse=reuse)
                    diagnostics=item.get("service_diagnostics",{})
                    partial=bool(item.get("warning")) or any(x.get("outcome")!="acquired" for x in diagnostics.values())
                else:
                    day=now.astimezone(ROME).date()
                    # Preserve usable civil grids from these same responses,
                    # even when the 06–06 gas-day window cannot be validated.
                    # They remain session-only and never enter model inputs.
                    previews={"load":{},"wind":{}}
                    civil_capture={"first":day,"last":day+timedelta(days=1),
                                   "checked_at":now,"records":diagnostics,"previews":previews}
                    item,notes=terna_forward.acquire(client,secret,day,day+timedelta(days=1),
                                                     now=now,clock=clock,service_records=diagnostics,
                                                     civil_preview=previews["load"],wind_preview=previews["wind"])
                    partial=bool(notes)
                items[kind]=item
                row["outcome"]="partial" if partial else "acquired"
            except (ValueError,TypeError,KeyError,OSError,RuntimeError) as error:
                row.update(acquisition_diagnostic_fields(error))
                diagnostics=getattr(error,"diagnostics",{}) or {}
            if kind=="forward" and diagnostics:
                row["service_diagnostics"]=diagnostics
                if civil_capture and any(p.get("rows") for p in civil_capture["previews"].values()):
                    row["civil_preview_available"]=True
                    if row["outcome"]=="failed":row["outcome"]="partial"
            for service,d in diagnostics.items():
                if kind=="power" and queried:service_records[service]=d
                if d.get("outcome")=="failed":
                    row["reason_code"]=d.get("reason_code") or row["reason_code"]
                    row["http_status"]=d.get("http_status") or row["http_status"]
                    if service=="OAuth" or d.get("http_status") in (401,429):blocked=True
            if row["http_status"] in (401,429):blocked=True
            if queried:
                row["at"]=clock().isoformat()
            else:
                row["at"]=item["acquired"]
                row["cache_reused"]=True
            records[kind]=row
    from .terna_history import sync_private
    history,history_status=sync_private(client,secret,clock(),items.get("power"))
    return {"items":items,"attempts":records,"services":service_records,
            "history":history,"history_status":history_status,"civil_capture":civil_capture}


def _run(client,secret,work,reuse=True):
    global _BUSY
    try:return acquire(client,secret,work,reuse=reuse)
    finally:
        with _LOCK:_BUSY=False


def submit(client,secret,work,*,reuse=True):
    # Sessions using the same account can follow the same in-flight acquisition.
    # Neither a different account nor a larger work set may receive its result.
    from .terna_manager import credential_key
    global _BUSY,_LAST,_ACTIVE
    with _LOCK:
        now=monotonic()
        scope=credential_key(client,secret)
        if _ACTIVE is not None:
            key,pending,job=_ACTIVE
            if not job.done() and key==scope and set(work)<=pending:return job
        if _BUSY or (_LAST is not None and now-_LAST<60):return None
        _LAST=now
        _BUSY=True
        try:
            job=_POOL.submit(_run,client,secret,work,reuse)
            _ACTIVE=(scope,frozenset(work),job)
            return job
        except RuntimeError:
            _BUSY=False
            return None


def restore_current(state,client,secret,now):
    """Caller is the authorized UI. No HTTP, no new acquisition timestamp."""
    from .briefing_market_sources import CACHE
    from .terna_cache import complete
    from .terna_history import remember_observation
    item=OBSERVED.current(client,secret,now=now)
    if item is None:return False
    last=terna_power.latest_day(now);first=last-timedelta(days=13)
    cache=dict(state.get(CACHE,{}))
    prior=cache.get("power")
    if prior and str(prior.get("first"))==str(first) and str(prior.get("last"))==str(last):
        at=timestamp(prior.get("acquired"))
        if at is not None and timestamp(item["acquired"])<=at<=now:return False
    # Retain the best coherent per-metric previous snapshots and never
    # overwrite later service failure diagnostics with restored HTTP success.
    for candidate in (prior,item):
        terna_power.remember_previous_power(state,candidate,now)
    cache["power"]=item
    state[CACHE]=cache
    remember_observation(state,item,now)
    state["terna_restored_observed_v1"]={"acquired":item["acquired"],"first":str(first),"last":str(last)}
    attempts=dict(state.get(ATTEMPTS,{}))
    at=timestamp(attempts.get("power",{}).get("at"))
    if at is None or at<timestamp(item["acquired"]):
        attempts["power"]={"at":item["acquired"],"outcome":"acquired" if complete(item,first,last) else "partial","reason_code":None,
                           "http_status":None,"cache_reused":True}
        state[ATTEMPTS]=attempts
    return True


def apply(state,result,now):
    from .briefing_market_sources import CACHE
    from .terna_history import remember_observation,merge,STATE as HISTORY
    cache=dict(state.get(CACHE,{}))
    if result.get("history"):
        try:state[HISTORY]=merge(state.get(HISTORY,[]),result["history"])
        except (ValueError,TypeError,KeyError):
            state["terna_history_status_v1"]="unavailable"
        else:state["terna_history_status_v1"]=result.get("history_status","available")
    elif "history_status" in result:
        state["terna_history_status_v1"]=result["history_status"]
    state[ATTEMPTS]={**state.get(ATTEMPTS,{}),**result["attempts"]}
    if capture:=result.get("civil_capture"):
        from . import terna_civil_availability as civil
        if timedelta(0)<=now-capture["checked_at"]<=civil.TTL:
            civil.remember(state,capture["first"],capture["last"],capture["checked_at"],
                           capture["records"],capture["previews"],now=now)
    if result["services"]:
        state[terna_power.POWER_DIAGNOSTICS]=result["services"]
    power=result["items"].get("power")
    if power is not None:
        remember_observation(state,power,now)
        for prior in (state.get("terna_power_v1",{}).get("power"),cache.get("power"),power):
            terna_power.remember_previous_power(state,prior,now)
        prior=cache.get("power")
        if prior is None or timestamp(prior.get("acquired")) is None or timestamp(power["acquired"])>=timestamp(prior["acquired"]):
            cache["power"]=power
    forward=result["items"].get("forward")
    if forward is not None:
        try:state[terna_forward.STATE]=terna_forward.merge(state.get(terna_forward.STATE,[]),[forward],now)
        except (ValueError,TypeError,KeyError):pass
        prior=cache.get("forward")
        if prior is None or timestamp(prior.get("acquired")) is None or timestamp(forward["acquired"])>=timestamp(prior["acquired"]):
            cache["forward"]=forward
    state[CACHE]=cache
