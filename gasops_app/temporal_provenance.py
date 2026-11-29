"""Original acquisition boundaries, not local restoration time."""
from datetime import datetime, timezone
import re


def stamp(value):
    try:
        dt=value if isinstance(value,datetime) else datetime.fromisoformat(value.replace("Z","+00:00"))
        return dt if dt.utcoffset() is not None else None
    except (ValueError,TypeError,AttributeError):return None


def page_times(copy):
    manifest=getattr(copy,"page_manifest",())
    if not manifest:return (copy.acquired,)
    try:
        offsets=[p["offset"] for p in manifest]
        times=tuple(stamp(p["acquired_at"]) for p in manifest)
        if (offsets!=list(range(0,len(offsets)*200,200)) or len(offsets)>3
            or any(t is None for t in times) or min(times)!=copy.acquired
            or any(not re.fullmatch(r"[0-9a-f]{64}",p["sha256"] or "") for p in manifest)):
            return ()
        return times
    except (KeyError,ValueError,TypeError,AttributeError):return ()


def edition_end(copy):
    times=page_times(copy)
    return max(times) if times else None


def record_vintage_valid(copy):
    times=page_times(copy)
    return bool(times) and all(o.retrieved_at in times for o in copy.records)


def fresh_sequence_valid(copy):
    if not record_vintage_valid(copy):return False
    manifest=getattr(copy,"page_manifest",())
    if not manifest:return True
    if getattr(copy,"acquisition_mode","legacy")!="fresh_sequence":return False
    times=page_times(copy)
    try:
        return (list(times)==sorted(times)
                and all(type(p["count"]) is int and 0<=p["count"]<=200 for p in manifest)
                and all(p["count"]==200 for p in manifest[:-1])
                and {p["total"] for p in manifest}=={sum(p["count"] for p in manifest)})
    except (KeyError,TypeError):return False


def srg_acquired(flags,fallback,now):
    prefix="acquisition_oldest="
    tokens=[v[len(prefix):] for v in str(flags).split() if v.startswith(prefix)]
    if not tokens:return stamp(fallback)
    if len(tokens)!=1:return None
    at=stamp(tokens[0])
    return at if at is not None and at<=now else None


def closed_measure_chronology(day, captured_at, retrieved_at, published_at=None):
    """Common time gate for normalized observed daily measures.

    A missing provider publication timestamp is not invented: upstream source
    qualification must establish publication status independently. Compare
    absolute instants, including repeated local hours at the DST transition.
    """
    from .gas_calendar import gas_day_bounds

    def instant(value):
        return (value.astimezone(timezone.utc)
                if isinstance(value, datetime) and value.utcoffset() is not None
                else None)

    capture = instant(captured_at)
    if capture is None:
        raise ValueError("Timestamp con fuso richiesto")
    acquired = instant(retrieved_at)
    if acquired is None or acquired > capture:
        return "acquisizione_non_verificata"
    if published_at is not None:
        published = instant(published_at)
        if published is None or published > acquired:
            return "pubblicazione_non_verificata"
    if instant(gas_day_bounds(day)[1]) > capture:
        return "giorno_non_concluso"
    return None
