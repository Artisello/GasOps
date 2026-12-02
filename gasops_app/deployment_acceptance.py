"""Single-capture documentary deployment evidence. No live certification."""
import json
from .operational_snapshot import source_acceptance_bundle,digest,capture_fields
from .gas_data import entsog_cache_audit
from .piombino_quantities import cached_report,PIOMBINO
from .event_recovery import scoped_attempt


def capture(status,context,network,journal,view,now):
    if status.snapshot_scope!="live_cache" or status.captured_at!=now:
        raise ValueError("Expected frozen live-cache capture")
    audit=entsog_cache_audit(context,network,journal,status.gas_day,now)
    audit.update(capture_fields(status))
    quantities=cached_report(view,network,status.gas_day,now)
    event=scoped_attempt(journal,"interruptions:"+PIOMBINO,status.gas_day,now)
    payload={"version":1,"acceptance":json.loads(source_acceptance_bundle(status)),
             "cache_audit":audit,
             "piombino":{**capture_fields(status),"event_attempt":event,"quantities":quantities,
                         "quantity_attempt":journal.get("piombino_quantity_attempts",{}).get(str(status.gas_day))},
             "operational_certification":False,
             "scope":"Single database read view; deployment cache evidence, not independent provider certification"}
    payload["capture_digest"]=digest(payload)
    return payload


def export(payload):
    return json.dumps(payload,ensure_ascii=False,indent=2,allow_nan=False)
