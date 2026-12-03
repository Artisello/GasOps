"""Shared public cache recovery. No authenticated Terna data here."""
from datetime import timedelta
from math import isfinite
import json
from time import monotonic

from . import acer_market,weather_gas
from .data import ROME
from .models import utc_now
from .freshness import timestamp
from .publication_refresh import acer_cache_ttl,acer_publication_check
from .public_data import acquisition_diagnostic_fields,SourceNoObservation

JOURNAL="secondary-recovery-v1"
TTL={"acer":timedelta(hours=24),"era5":timedelta(hours=24),"forecast":timedelta(hours=6)}
FAILURE=timedelta(hours=1)
DENIED=timedelta(hours=6)


def journal(store):
    item=store.cached(JOURNAL)
    if not item:return {}
    try:
        value=json.loads(item[1])
        return value if isinstance(value,dict) else {}
    except (TypeError,ValueError):return {}


def plan(store,now,*,weather=False,force=False):
    saved=journal(store)
    work=[]
    today=now.astimezone(ROME).date()
    for name,ttl in TTL.items():
        if name!="acer" and not weather:continue
        row=saved.get(name,{})
        at=timestamp(row.get("at"))
        if at is None or at>now:
            work.append(name);continue
        delay=row.get("retry_after_seconds")
        if type(delay) in (int,float) and isfinite(delay) and (now-at).total_seconds()<delay:
            continue
        if name=="acer":ttl=acer_cache_ttl(now,ttl,row.get("latest_eu"))
        wait=(DENIED if row.get("http_status") in (400,401,403,404,405,410,422,429) else
              FAILURE if row.get("outcome") in ("failed","partial","no_observation") else
              timedelta(minutes=1) if force else ttl)
        if name=="acer" and not force and row.get("outcome") in ("cached","acquired"):
            slot=acer_publication_check(now)
            if at<slot<=now and row.get("latest_eu")!=slot.date().isoformat():
                work.append(name);continue
            acquired=timestamp(row.get("acquired"))
            if row.get("outcome")=="cached" and acquired is not None and acquired<=at:
                cooldown=FAILURE if at-acquired>=ttl else timedelta(minutes=1)
                if now-at>=cooldown and now-acquired>=ttl:work.append(name)
                continue
        # New weather windows should not wait a full previous-day TTL.
        if not force and name!="acer" and row.get("outcome") in ("cached","acquired") and at.astimezone(ROME).date()!=today:
            wait=min(wait,timedelta(hours=1))
        if now-at>=wait:work.append(name)
    return tuple(work)


def recover(store,work,*,force=False,clock=utc_now):
    saved=journal(store)
    for name in dict.fromkeys(work):
        if name not in TTL:continue
        now=clock();today=now.astimezone(ROME).date();started=monotonic()
        entry={"outcome":"failed","reason_code":None,"http_status":None}
        try:
            if name=="acer":
                result=acer_market.load_lng(store,refresh=force)
                at,cached,failed=result.acquired,result.cached,result.failed
                valid=[r["date"] for r in result.rows if any(r.get(k) is not None for k in ("eu","nwe","south"))]
                expected=None
                count=len(valid)
                latest=max(valid,default=None)
                entry["latest_eu"]=max((r["date"] for r in result.rows if r.get("eu") is not None),default=None)
            else:
                first,last=(today-timedelta(days=365),today-timedelta(days=7)) if name=="era5" else (today+timedelta(days=1),today+timedelta(days=7))
                frame,at,cached,failed=weather_gas.fetch(store,first,last,name,refresh=force)
                good=frame.loc[str(first):str(last)].dropna(subset=["temperature_c","hdd"])
                expected=(last-first).days+1
                count=len(good)
                latest=good.index[-1].date().isoformat() if count else None
            if timestamp(at) is None or at>clock() or not count:
                raise ValueError("Nessuna osservazione valida")
            entry.update(outcome="failed" if failed else "partial" if expected is not None and count<expected else "cached" if cached else "acquired",
                         reason_code="validation_or_unavailable" if failed else None,
                         acquired=at.isoformat(),latest=latest,records=count,expected=expected)
        except (ValueError,TypeError,KeyError,AttributeError,OSError,RuntimeError) as error:
            entry.update(acquisition_diagnostic_fields(error),
                         outcome="no_observation" if isinstance(error,SourceNoObservation) else "failed")
        end=clock().isoformat()
        entry.update(at=end,duration_seconds=round(monotonic()-started,2))
        saved[name]=entry
        store.cache(JOURNAL,end,json.dumps(saved,separators=(",",":")))
    return saved
