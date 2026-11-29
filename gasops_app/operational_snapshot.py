"""Session-local identity and immutable export payloads for operational evidence.

An ID binds one capture, not a provider revision or deployment attestation.
"""
from contextlib import nullcontext
from dataclasses import asdict,replace
from datetime import timedelta
from hashlib import sha256
import json

KEY="operational_dashboard_snapshot_v1"
MAX_REUSE=timedelta(minutes=5)


def read_view(store):
    return store.read_snapshot() if store is not None and hasattr(store,"read_snapshot") else nullcontext(store)


def plain(value):
    return value.isoformat() if hasattr(value,"isoformat") else str(value)


def freeze(status,now,scope,policy):
    if now.utcoffset() is None or scope not in ("live_cache","bundled_archive"):
        raise ValueError("Invalid snapshot capture")
    if scope=="bundled_archive":
        status=replace(status,early_warning={},programmed_actual={},revision_reconciliation={},storage_intelligence={},operational_priorities={})
    else:
        from .operational_priorities import build
        status=replace(status,operational_priorities=build(status,now))
    payload=asdict(status)
    payload.update(snapshot_id=None,captured_at=now,snapshot_scope=scope)
    canonical=json.dumps({"status":payload,"policy":asdict(policy)},sort_keys=True,
                         ensure_ascii=False,default=plain,allow_nan=False,separators=(",",":"))
    return replace(status,snapshot_id=sha256(canonical.encode()).hexdigest(),
                   captured_at=now,snapshot_scope=scope)


def state_export(status):
    return json.dumps(asdict(status),ensure_ascii=False,indent=2,default=plain,allow_nan=False)


def quality_export(status):
    return json.dumps({"snapshot_id":status.snapshot_id,"captured_at":status.captured_at,
                       "snapshot_scope":status.snapshot_scope,"gas_day":status.gas_day,
                       "source_coverage":asdict(status.source_coverage),
                       "evidence":[asdict(f) for f in status.attention if f.category=="quality"]},
                       ensure_ascii=False,indent=2,default=plain,allow_nan=False)


def remember(state,status,projection):
    """One bounded JSON copy, only the latest closed-day live-cache projection."""
    if (status.snapshot_scope!="live_cache" or status.gas_day!=status.last_completed_gas_day
        or not status.snapshot_id or projection.get("snapshot_id")!=status.snapshot_id):
        state.pop(KEY,None)
        return
    state[KEY]=json.dumps(projection,allow_nan=False)


def reusable(state,day,now):
    try:
        from datetime import datetime
        data=json.loads(state[KEY])
        captured=datetime.fromisoformat(data["captured_at"])
        if (data["snapshot_scope"]=="live_cache" and data["gas_day"]==day.isoformat()
            and len(data["snapshot_id"])==64 and timedelta(0)<=now-captured<=MAX_REUSE):
            return data
    except (ValueError,TypeError,KeyError,AttributeError):
        pass
    return None


def state_for_day(context,saved,now,day,*,all_srg=False):
    """Shared source/failure projection for dashboard and report."""
    from .balancing_cockpit import inventory_state
    from .operational_acquisition import failures
    from .gas_calendar import closed_gas_day
    from .gas_data import MAP_STATE
    state=inventory_state(context,saved,None if all_srg else day,history=True)
    # Pass only decoded previous editions, not a database handle, into status.
    state.pop("entsog_revision_history",None)
    state.pop("entsog_revision_history_diagnostics",None)
    if day is not None and context.get("revision_network") is not None:
        from .revision_history import previous
        copies,diagnostics=previous(context.get("revision_store"),context["revision_network"],
                                   context["snapshots"],day,now)
        state["entsog_revision_history"]=copies
        state["entsog_revision_history_diagnostics"]=diagnostics
    historical=context.get("iip_historical")
    if historical and day and historical["request_from"]<=str(day)<historical["request_to"]:
        state["historical_iip_evidence"]=historical
    else:
        state.pop("historical_iip_evidence",None)
    details=state.get("operational_acquisition",{})
    signals=failures(details,day or closed_gas_day(now))
    old=state.get(MAP_STATE,{})
    facilities=dict(old.get("facilities",{}))
    for provider,identifier,eic,result,_ in context.get("inventory",()):
        if identifier and ((provider,eic) not in facilities or
                (result.get("acquired") and result["acquired"]>facilities[(provider,eic)]["acquired"])):
            facilities[provider,eic]=result
    state[MAP_STATE]={**old,"facilities":facilities,"failures":{**old.get("failures",{}),**dict.fromkeys(signals,True)}}
    state["operational_connections"]={"srg":{"failed":"srg" in signals}}
    for source,field in (("agsi","AGSI+_IT"),("alsi","ALSI_IT")):
        diagnostic=details.get("connections",{}).get(source,{})
        if field in state and state[field].get("result"):
            state[field]={**state[field],"result":{**state[field]["result"],"refresh_diagnostic":diagnostic}}
        if source in signals and field in state:
            state[field]={**state[field],"error":"Aggiornamento non riuscito"}
    return state
