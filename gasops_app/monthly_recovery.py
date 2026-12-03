"""Recover monthly public sources through the existing background worker.

No synthetic fallback, no session objects in worker and no new cache format
for source data. The separate journal contains safe diagnostics only.
"""
from datetime import timedelta
from math import isfinite
import json
from time import monotonic

from . import eurostat,mensile,mase_archive
from .freshness import timestamp
from .publication_refresh import monthly_cache_ttl
from .models import utc_now
from .public_data import acquisition_diagnostic_fields,SourceNoObservation

JOURNAL="monthly-recovery-v1"
TTL={"eurostat":timedelta(hours=8),"arera":timedelta(hours=12),"unmig":mase_archive.NATIVE_TTL}
MANUAL=timedelta(minutes=1)
FAILURE=timedelta(hours=1)
DENIED=timedelta(hours=6)


def journal(store):
    raw=store.cached(JOURNAL)
    if not raw:return {}
    try:
        records=json.loads(raw[1])
        return records if isinstance(records,dict) else {}
    except (ValueError,TypeError):return {}


def plan(store,now,*,force=False):
    """Cold start acquires independently; repeated failures have bounded delay."""
    saved=journal(store)
    work=[]
    for name,ttl in TTL.items():
        item=saved.get(name,{})
        at=timestamp(item.get("at"))
        if at is None or at>now:
            work.append(name);continue
        delay=item.get("retry_after_seconds")
        if type(delay) in (int,float) and isfinite(delay) and (now-at).total_seconds()<delay:
            continue
        outcome=item.get("outcome")
        ttl=monthly_cache_ttl(name,now,ttl,item.get("latest"))
        wait=(DENIED if item.get("http_status") in (400,401,403,404,405,410,422,429) else
              FAILURE if outcome in ("failed","no_observation") else
              MANUAL if force else ttl)
        # A cache hit is not a new acquisition. Keep the loader's freshness
        # clock tied to the stored edition, with a bounded minimum retry delay.
        if outcome=="cached" and not force and wait==ttl:
            acquired=timestamp(item.get("acquired"))
            if acquired is not None and acquired<=at:
                cooldown=FAILURE if at-acquired>=ttl else MANUAL
                if now-at>=cooldown and now-acquired>=ttl:work.append(name)
                continue
        if now-at>=wait:work.append(name)
    return tuple(work)


def recover(store,work,*,force=False,clock=utc_now):
    """One bounded existing-loader invocation per due provider; retain cache."""
    saved=journal(store)
    loaders={"eurostat":eurostat.load,"arera":mensile.load_arera,"unmig":mase_archive.load_native}
    for name in dict.fromkeys(work):
        if name not in loaders:continue
        started=monotonic()
        entry={"outcome":"failed","reason_code":None,"http_status":None}
        try:
            result=loaders[name](store,refresh=force)
            if name=="unmig":
                entry.update(outcome="failed" if result["failed"] else "cached" if result["cached"] else "acquired",
                    acquired=result["acquired"],latest=result["latest"],records=len(result["rows"]),
                    publication_date=result["publication_date"],coverage_to=result["coverage_to"],
                    reason_code=result.get("refresh_reason_code"),http_status=result.get("refresh_http_status"),
                    retry_after_seconds=result.get("refresh_retry_after_seconds"))
                continue
            origin=result.origin if name=="eurostat" else result.source
            now=clock()
            if timestamp(origin.retrieved_at) is None or origin.retrieved_at>now:
                raise ValueError("Acquisizione futura")
            if name=="eurostat":
                from .live_sources import validated_inspection
                validated_inspection(result,now,"monthly")
                if origin.name!="Eurostat · Italia":raise ValueError("Perimetro non valido")
            elif origin.name!="ARERA · CMEM,m" or not result.rows:
                raise ValueError("Serie ARERA non valida")
            entry.update(outcome="failed" if origin.refresh_failed else "cached" if origin.cached else "acquired",
                         reason_code="validation_or_unavailable" if origin.refresh_failed else None,
                         acquired=origin.retrieved_at.isoformat(),latest=origin.latest_period,
                         records=len(result.rows))
        except (ValueError,TypeError,KeyError,AttributeError,OSError,RuntimeError) as error:
            entry.update(acquisition_diagnostic_fields(error),
                         outcome="no_observation" if isinstance(error,SourceNoObservation) else "failed")
        finally:
            at=clock().isoformat()
            entry.update(at=at,duration_seconds=round(monotonic()-started,2))
            saved[name]=entry
            store.cache(JOURNAL,at,json.dumps(saved,separators=(",",":")))
    return saved
