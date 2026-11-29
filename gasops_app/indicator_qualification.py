"""Conservative indicator/day scoping of documented ENTSOG record defects.

Response completeness, publication status and numeric eligibility are separate.
Callers retain their own publication, cutoff, TTL and calculation checks.
"""
from datetime import datetime
from decimal import Decimal
from .gas_calendar import gas_day_bounds
from .temporal_provenance import edition_end,record_vintage_valid

LOCAL={"unaligned_record":"unaligned","conflicting_record":"conflict"}
SUPPORTED={"Physical Flow","Nomination","Renomination"}


def _overlaps(o,start,stop):
    return o.period_from<stop and o.period_to>start


def _stamp(value):
    try:
        dt=datetime.fromisoformat(value.replace("Z","+00:00"))
        return dt if dt.utcoffset() is not None else None
    except (ValueError,TypeError,AttributeError):return None


def copy_blockers(copy,day,indicators):
    """Only explicit, attributable local defects may be scoped away."""
    start,stop=gas_day_bounds(day)
    names=set(indicators)
    if not names or not copy.first<=day<=copy.last:return ("scope_unverified",)
    if copy.failed:return ("refresh_failed",)
    if getattr(copy,"page_manifest",()) and not record_vintage_valid(copy):
        return ("page_provenance_invalid",)
    if len(getattr(copy,"page_manifest",()))>1:return ("page_vintage_unverified",)
    reasons=set(getattr(copy,"partial_reasons",()) or ())
    records=copy.records
    if not copy.partial and reasons:return ("inconsistent_copy_metadata",)
    defects=[o for o in records if o.quality_status in LOCAL.values()]
    if copy.partial and (not reasons or not reasons<=LOCAL.keys()):
        return tuple(sorted(reasons)) or ("partial_reason_unverified",)
    # A bad overlapping record cannot disappear because a merged view dropped it.
    if any(o.indicator in names and _overlaps(o,start,stop) for o in defects):
        return ("local_record_defect",)
    if not copy.partial:return ()
    if not names<=SUPPORTED:return ("scope_unverified",)
    if {LOCAL[r] for r in reasons}!={o.quality_status for o in defects}:
        return ("partial_reason_unverified",)
    if any(o.point_direction!=copy.point_direction or o.period_from.utcoffset() is None
           or o.period_to.utcoffset() is None or o.period_from>=o.period_to for o in defects):
        return ("defect_scope_unverified",)
    # No missing indicator or removal can be inferred from a partial response.
    # Require exact, dated usable cells before granting the narrow exemption.
    for name in names:
        cells=[o for o in records if o.indicator==name and _overlaps(o,start,stop)]
        if not cells:return ("indicator_absent_in_partial_copy",)
        for o in cells:
            t=_stamp(o.observed_at)
            if (o.point_direction!=copy.point_direction or o.mapping_confidence!="confirmed"
                or o.gas_day!=day or (o.period_from,o.period_to)!=(start,stop)
                or o.unit!="GWh/d" or o.quality_status!="valid"
                or not isinstance(o.value,Decimal) or not o.value.is_finite() or o.value<0
                or t is None or t>o.retrieved_at
                or (name=="Physical Flow" and t<stop)):
                return ("indicator_cell_unverified",)
    return ()


def covering_copies(snapshots,point,day,now):
    eligible=[s for s in snapshots if s.point_direction==point and s.first<=day<=s.last
              and edition_end(s) is not None and edition_end(s)<=now]
    latest=max((s.acquired for s in eligible),default=None)
    return tuple(s for s in eligible if s.acquired==latest)


def scope_blockers(copies,day,indicators):
    """Equal-time copies must agree in the requested cells, including holes."""
    if not copies:return ("copy_missing",)
    names=tuple(indicators)
    issues={r for s in copies for r in copy_blockers(s,day,names)}
    if issues:return tuple(sorted(issues))
    start,stop=gas_day_bounds(day)
    scoped=[sorted((o for o in s.records if o.indicator in names and _overlaps(o,start,stop)),key=repr)
            for s in copies]
    if any(rows!=scoped[0] for rows in scoped[1:]):return ("tied_copy_conflict",)
    return ()
