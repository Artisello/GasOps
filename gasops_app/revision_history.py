"""Prospective, bounded ENTSOG revision history, isolated from current values."""
import logging
import sqlite3
from hashlib import sha256
from datetime import date
from .italian_network_sources import encode_snapshot,decode_snapshot,timestamp
from .indicator_qualification import covering_copies
from .italian_network import verified_bindings
from .temporal_provenance import fresh_sequence_valid,edition_end,record_vintage_valid

LOG=logging.getLogger(__name__)
MAX_READ_BYTES=8_000_000


def _retention_valid(snapshot):
    if snapshot.acquisition_mode in ("bulk_flow_documentary","bulk_indicators_documentary"):
        detailed=snapshot.acquisition_mode=="bulk_indicators_documentary"
        manifest=snapshot.page_manifest
        reasons={"pagination_unverified"} if detailed else {"bulk_flow_only","pagination_unverified"}
        if (not snapshot.partial or set(snapshot.partial_reasons)!=reasons
            or len(manifest)!=1 or not record_vintage_valid(snapshot)):
            return False
        page=manifest[0]
        count,total=page.get("count"),page.get("total")
        scope="multi_point_indicators" if detailed else "multi_point_physical_flow"
        from .entsog_network import INDICATORS
        return (page.get("scope")==scope and page.get("count_verified") is True
            and type(count) is int and 0<count<500 and type(total) is int and total>=count
            and bool(snapshot.records) and all(o.indicator in (INDICATORS if detailed else ("Physical Flow",))
                and (o.value is None and o.quality_status=="N/A" or o.value is not None
                     and o.value.is_finite() and o.value>=0 and o.quality_status in ("valid","capacity_interval"))
                for o in snapshot.records))
    if snapshot.partial and (not snapshot.partial_reasons or
        not set(snapshot.partial_reasons)<={"unaligned_record","conflicting_record","page_vintage_unverified"}):
        return False
    return fresh_sequence_valid(snapshot)


def retain(store,snapshot):
    if snapshot.cached or snapshot.failed or not hasattr(store,"retain_entsog_edition"):return False
    if not _retention_valid(snapshot):return False
    try:
        return store.retain_entsog_edition(snapshot.point_direction,snapshot.first,snapshot.last,
                                          snapshot.acquired,encode_snapshot(snapshot))
    except (sqlite3.Error,OSError,ValueError,TypeError):
        LOG.warning("Persistenza revisioni ENTSOG non riuscita")
        return False


def previous(store,network,snapshots,day,now):
    """Only prior copies of currently represented points; no current fallback."""
    if store is None or not hasattr(store,"retained_entsog_editions"):return (),{"status":"unavailable","copies":0,"points":0}
    out=[];remaining=MAX_READ_BYTES;issues=0;points=set()
    for b in sorted(verified_bindings(network),key=lambda b:b.point_direction):
        current=covering_copies(snapshots,b.point_direction,day,now)
        if not current:continue
        try:
            rows=store.retained_entsog_editions(b.point_direction,day,current[0].acquired,
                                               max_bytes=min(2_000_000,remaining))
            candidates=[]
            for first,last,at,digest,payload in rows:
                remaining-=len(payload.encode("utf-8"))
                if sha256(payload.encode("utf-8")).hexdigest()!=digest:raise ValueError("Digest mismatch")
                s=decode_snapshot(payload)
                if (s.point_direction!=b.point_direction or s.first!=date.fromisoformat(first)
                    or s.last!=date.fromisoformat(last) or s.acquired!=timestamp(at)
                    or not s.first<=day<=s.last or s.acquired>=current[0].acquired
                    or s.cached or s.failed or not _retention_valid(s)
                    or edition_end(s)>=current[0].acquired or any(
                        o.point_direction!=b.point_direction or o.infrastructure_id!=b.infrastructure_id
                        or o.mapping_confidence!="confirmed" for o in s.records)):
                    raise ValueError("Edition identity mismatch")
                candidates.append(s)
            out.extend(candidates)
            if candidates:points.add(b.point_direction)
        except (sqlite3.Error,OSError,ValueError,TypeError,KeyError,AttributeError):
            issues+=1
    return tuple(out),{"status":"read_with_exclusions" if issues else "bounded_read",
                       "copies":len(out),"points":len(points),"excluded_points":issues,
                       "complete_history":False,"read_budget_bytes":MAX_READ_BYTES}
