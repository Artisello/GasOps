"""Portable public ENTSOG cache: reuse native validators and SQLite keys.

Only the Italian OPD catalogue, map bulk and bounded SRG responses can be shared.
No operational journal, credentials, session state or private observations.
"""
from datetime import date,timedelta
from hashlib import sha256
import json

from .data import ROOT
from .entsog_bulk import groups,prefix,parse as parse_bulk,MAX_BYTES as PAGE_BYTES,INDICATOR_PREFIX
from .entsog import RANGE_CACHE,_window_parser
from .freshness import timestamp
from .gas_calendar import closed_gas_day
from .italian_network_sources import parse_catalog
from .models import utc_now
from .public_data import retrieve,acquisition_diagnostic_fields,refresh_diagnostic_fields

BUNDLED=ROOT/"data/italian-network/entsog-cache.json"
BRANCH="public-entsog-cache"
URL=f"https://raw.githubusercontent.com/Artisello/GasOps/{BRANCH}/data/italian-network/entsog-cache.json"
CACHE_KEY="entsog-shared-cache-v1"
JOURNAL="entsog-shared-cache-status-v1"
CATALOG="italian-map-opd-v1"
MAX_BYTES=4_000_000
MAX_ENTRIES=12
TTL=timedelta(hours=1)


def _scopes(network):
    return {prefix(group,detailed=detailed):(group,detailed)
            for group in groups(network) for detailed in (False,True)}


def _srg_window(key,now):
    first,last=map(date.fromisoformat,key[len(RANGE_CACHE):].split(":"))
    closed=closed_gas_day(now)
    if not closed-timedelta(days=89)<=first<=last<=closed or (last-first).days>=14:
        raise ValueError("Periodo SRG condiviso non valido")
    return first,last


def _validate(key,raw,at,network,now,catalog):
    if key==CATALOG:return parse_catalog(raw,at,cached=True)
    if key.startswith(RANGE_CACHE):
        first,last=_srg_window(key,now)
        return _window_parser(first,last,None)(raw,at,cached=True)
    from .operational_acquisition import _verified
    for start,(group,detailed) in _scopes(network).items():
        if not key.startswith(start):continue
        first,last=map(date.fromisoformat,key[len(start):].split(":"))
        closed=closed_gas_day(now)
        if not closed-timedelta(days=89)<=first<=last<=closed:
            raise ValueError("Periodo cache condivisa non valido")
        if (last-first).days>=(1 if detailed else 14):raise ValueError("Finestra eccessiva")
        if not all(_verified(b,catalog) and b.point_direction not in catalog["conflicts"] for b in group):
            raise ValueError("Associazione cache condivisa non verificata")
        return parse_bulk(raw,group,first,last,at,cached=True,detailed=detailed)
    raise ValueError("Chiave cache non condivisibile")


def parse(text,network,now):
    if len(text.encode())>MAX_BYTES:raise ValueError("Cache condivisa eccessiva")
    obj=json.loads(text)
    if (not isinstance(obj,dict) or set(obj)!={"schema_version","generated_at","entries"}
            or type(obj["schema_version"]) is not int or obj["schema_version"]!=1
            or not isinstance(obj["entries"],list) or not 2<=len(obj["entries"])<=MAX_ENTRIES):
        raise ValueError("Schema cache condivisa non valido")
    generated=timestamp(obj["generated_at"])
    if generated is None or generated>now:raise ValueError("Data cache condivisa non valida")
    entries={}
    for entry in obj["entries"]:
        if not isinstance(entry,dict) or set(entry)!={"key","acquired_at","payload"}:raise ValueError("Record cache non valido")
        key,raw,at=entry["key"],entry["payload"],timestamp(entry["acquired_at"])
        if (not isinstance(key,str) or key in entries or not isinstance(raw,str) or len(raw.encode())>PAGE_BYTES
                or at is None or not now-timedelta(days=90)<=at<=generated):
            raise ValueError("Edizione cache condivisa non valida")
        entries[key]=(at.isoformat(),raw)
    if CATALOG not in entries:raise ValueError("Catalogo cache assente")
    at,raw=entries[CATALOG]
    catalog=parse_catalog(raw,timestamp(at),cached=True)
    for key,(at,raw) in entries.items():_validate(key,raw,timestamp(at),network,now,catalog)
    return obj,entries,catalog


def export(store,network,now):
    """Export only explicitly allowed source payloads, never the runtime DB."""
    items=[]
    catalog=store.cached_bounded(CATALOG,max_bytes=PAGE_BYTES)
    if catalog is None:raise ValueError("Catalogo ENTSOG assente")
    items.append({"key":CATALOG,"acquired_at":catalog[0],"payload":catalog[1]})
    for start in _scopes(network):
        # Two recent gas days plus the wider historical flow copy. Keep
        # the latest detail edition, within the existing byte budget.
        for key,at,size in store.cached_entries(start,limit=1 if start.startswith(INDICATOR_PREFIX) else 3):
            raw=store.cached_bounded(key,max_bytes=PAGE_BYTES,fetched_at=at)
            if raw is not None:items.append({"key":key,"acquired_at":at,"payload":raw[1]})
    # Two recent days and an optional historical window. Monthly/forecast
    # payloads and private state are excluded; keep the native SRG source key.
    candidates=[]
    for key,at,size in store.cached_entries(RANGE_CACHE,limit=24):
        try:first,last=_srg_window(key,now)
        except (ValueError,TypeError):continue
        candidates.append((last,at,first,key))
    retained={True:0,False:0}
    for last,at,first,key in sorted(candidates,reverse=True):
        daily=first==last
        if retained[daily]>=(2 if daily else 1):continue
        raw=store.cached_bounded(key,max_bytes=PAGE_BYTES,fetched_at=at)
        if raw is not None:
            items.append({"key":key,"acquired_at":at,"payload":raw[1]})
            retained[daily]+=1
    if len(items)<2:raise ValueError("Nessun dato ENTSOG condivisibile")
    generated=max(timestamp(item["acquired_at"]) for item in items)
    body=json.dumps({"schema_version":1,"generated_at":generated.isoformat(),
                     "entries":sorted(items,key=lambda r:r["key"])},sort_keys=True,separators=(",",":"))
    parse(body,network,now)
    return body


def install(store,text,network,now,*,source):
    obj,entries,catalog=parse(text,network,now)
    accepted=[]
    for key,(at,raw) in entries.items():
        old=store.cached_bounded(key,max_bytes=PAGE_BYTES)
        if old is not None:
            previous=timestamp(old[0])
            if previous is not None and previous>=timestamp(at):continue
            if key!=CATALOG and previous is not None:
                try:
                    before=_validate(key,old[1],previous,network,now,catalog)
                    after=_validate(key,raw,timestamp(at),network,now,catalog)
                    def cells(result,*,numeric):
                        if key.startswith(RANGE_CACHE):
                            return {cell for cell,value in result.values.items() if not numeric or value is not None}
                        return {(s.point_direction,r.indicator,r.period_from,r.period_to)
                                for s in result["snapshots"] for r in s.records if not numeric or r.value is not None}
                    if not cells(before,numeric=True)<=cells(after,numeric=False):continue
                except (ValueError,TypeError,KeyError):pass
        accepted.append((key,at,raw))
    if accepted:
        store.cache_batch(accepted)
        from .operational_acquisition import checkpoint
        checkpoint(store,now.isoformat(),shared_cache={"source":source,"generated_at":obj["generated_at"],
                   "entries":len(accepted),"sha256":sha256(text.encode()).hexdigest()})
    return len(accepted)


def bundled(store,network,now):
    """Local-only first paint. Older local successes always take precedence."""
    try:
        if BUNDLED.stat().st_size>MAX_BYTES:return 0
        return install(store,BUNDLED.read_text(),network,now,source="bundled_public_cache")
    except (OSError,ValueError,TypeError,KeyError):return 0


def sync(store,network,*,now=None):
    now=now or utc_now()
    old=store.cached(JOURNAL)
    try:saved=json.loads(old[1]) if old else {}
    except (ValueError,TypeError):saved={}
    at=timestamp(saved.get("at"))
    wait=TTL if saved.get("outcome")=="received" else timedelta(minutes=15)
    if at is not None and timedelta(0)<=now-at<wait:return
    record={"at":now.isoformat(),"outcome":"failed"}
    try:
        def validated(text,when,**kw):
            parse(text,network,when)
            return {"text":text,"cached":kw.get("cached",False),"failed":kw.get("failed",False)}
        result=retrieve(store,key=CACHE_KEY,name="Cache pubblica ENTSOG",url=URL,parse=validated,
            ttl=TTL,attempts=1,timeout=(3,10),max_bytes=MAX_BYTES,diagnostics=True)
        record.update(outcome="failed" if result["failed"] else "received",
                      entries=install(store,result["text"],network,now,source=URL))
        if result["failed"]:record.update(refresh_diagnostic_fields(result))
    except (OSError,ValueError,TypeError,KeyError,RuntimeError) as error:
        record.update(acquisition_diagnostic_fields(error))
    store.cache(JOURNAL,now.isoformat(),json.dumps(record,separators=(",",":")))
