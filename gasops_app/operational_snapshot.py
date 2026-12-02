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


def digest(payload):
    canonical=json.dumps(payload,sort_keys=True,ensure_ascii=False,default=plain,
                         allow_nan=False,separators=(",",":"))
    return sha256(canonical.encode()).hexdigest()


def policy_id(policy):
    return digest(asdict(policy))


def projection_id(data):
    return digest({k:v for k,v in data.items() if k!="projection_id"})


def projection_valid(data):
    try:
        return (isinstance(data,dict) and data.get("projection_id")==projection_id(data))
    except (ValueError,TypeError):
        return False


def freeze(status,now,scope,policy):
    if now.utcoffset() is None or scope not in ("live_cache","bundled_archive"):
        raise ValueError("Invalid snapshot capture")
    if scope=="bundled_archive":
        status=replace(status,early_warning={},programmed_actual={},revision_reconciliation={},storage_intelligence={},operational_priorities={},cross_source_reconciliation={})
    else:
        from .operational_priorities import build
        status=replace(status,operational_priorities=build(status,now))
    from .measure_qualification import indicator_qualifications
    status=replace(status,indicator_qualifications=indicator_qualifications(status,now) if scope=="live_cache" else {},
                   qualification_schema=1 if scope=="live_cache" else None)
    identity=policy_id(policy)
    payload=asdict(status)
    payload.update(snapshot_id=None,captured_at=now,snapshot_scope=scope,snapshot_policy_id=identity)
    return replace(status,snapshot_id=digest({"status":payload,"policy":asdict(policy)}),
                   captured_at=now,snapshot_scope=scope,snapshot_policy_id=identity)


def state_export(status):
    return json.dumps(asdict(status),ensure_ascii=False,indent=2,default=plain,allow_nan=False)


def capture_fields(status):
    return {"snapshot_id":status.snapshot_id,"captured_at":status.captured_at.isoformat(),
            "snapshot_scope":status.snapshot_scope}


def source_acceptance_bundle(status):
    """Export the frozen snapshot and matching priorities in one read-only file."""
    snapshot=json.loads(state_export(status))
    priorities={**snapshot["operational_priorities"],"snapshot_id":snapshot["snapshot_id"],
                "snapshot_scope":snapshot["snapshot_scope"]}
    return json.dumps({"version":1,"snapshot":snapshot,"priorities":priorities},
                      ensure_ascii=False,indent=2,allow_nan=False)


def quality_export(status):
    return json.dumps({"snapshot_id":status.snapshot_id,"captured_at":status.captured_at,
                       "snapshot_scope":status.snapshot_scope,"gas_day":status.gas_day,
                       "snapshot_policy_id":status.snapshot_policy_id,
                       "source_coverage":asdict(status.source_coverage),
                       "indicator_qualifications":status.indicator_qualifications,
                       "qualification_schema":status.qualification_schema,
                       "evidence":[asdict(f) for f in status.attention if f.category=="quality"]},
                       ensure_ascii=False,indent=2,default=plain,allow_nan=False)


def remember(state,status,projection):
    """One bounded JSON copy of the default or latest closed live day."""
    from .gas_calendar import briefing_gas_day
    allowed=(status.last_completed_gas_day,briefing_gas_day(status.captured_at)) if status.captured_at else ()
    if (status.snapshot_scope!="live_cache" or status.gas_day not in allowed
        or not status.snapshot_id or projection.get("snapshot_id")!=status.snapshot_id
        or not projection_valid(projection) or projection.get("comparison_provenance",{}).get("binding")!="paired_frozen"
        or projection["comparison_provenance"].get("policy_id")!=status.snapshot_policy_id):
        state.pop(KEY,None)
        return
    state[KEY]=json.dumps(projection,allow_nan=False)


def reusable(state,day,now,policy=None):
    try:
        from datetime import datetime
        data=json.loads(state[KEY])
        captured=datetime.fromisoformat(data["captured_at"])
        if (data["snapshot_scope"]=="live_cache" and data["gas_day"]==day.isoformat()
            and len(data["snapshot_id"])==64 and timedelta(0)<=now-captured<=MAX_REUSE
            and projection_valid(data) and data.get("comparison_provenance",{}).get("binding")=="paired_frozen"
            and (policy is None or data["comparison_provenance"].get("policy_id")==policy_id(policy))):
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
