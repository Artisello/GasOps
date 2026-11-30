"""Read-only, bounded public cache projection for source-health diagnostics.

Not a provider refresh, not a new persistent store, and not operational evidence
for a different day. No authenticated electricity or private data is persisted.
"""
from datetime import date,datetime,timedelta
import json
import sqlite3

from .data import ROME
from .gas_calendar import closed_gas_day
from .live_sources import BUNDLES,validated_inspection
from .public_data import SourceUnavailable,cached_only

PRICE_STATE="health_arera_cache_v1"
HYDRATED="health_hydrated_sources_v1"
PRICE_BUNDLE="health_arera_prior_bundle_v1"
ERRORS=(ValueError,TypeError,KeyError,AttributeError,IndexError,ArithmeticError,OSError,sqlite3.Error,SourceUnavailable)


def _raw(store,key,now,limit):
    entry=store.cached_bounded(key,max_bytes=limit)
    if not entry:return None
    at=datetime.fromisoformat(entry[0])
    if at.utcoffset() is None or at>now or not isinstance(entry[1],str):return None
    return entry[1],at


def _newer(candidate,previous,now):
    if previous is None or previous.retrieved_at>now:return True
    # Prefer the latest observation period over a newly downloaded old slice.
    return (candidate.latest_period or "",candidate.retrieved_at)>(previous.latest_period or "",previous.retrieved_at)


def _daily_rank(bundle,now,inspections):
    from .quality import inspect
    if bundle.origin.retrieved_at>now:return (date.min,0,now)
    end=closed_gas_day(now)
    checked=inspections.get(id(bundle))
    if checked is None:
        checked=inspect(bundle,now)
        inspections[id(bundle)]=checked
    frame=checked.usable
    values=frame.loc[str(end-timedelta(days=13)):str(end),"demand_gwh"].dropna()
    return (values.index[-1].date() if not values.empty else date.min,len(values),bundle.origin.retrieved_at)


def _weather_rank(item,kind,now):
    """Rank actual complete target days; never merge different forecast vintages."""
    import math
    at=item.get("acquired")
    if at is None or at.utcoffset() is None or at>now:return None
    today=now.astimezone(ROME).date()
    first,last=(today-timedelta(days=20),today-timedelta(days=7)) if kind=="era5" else (today+timedelta(days=1),today+timedelta(days=7))
    frame=item["frame"].loc[str(first):str(last)]
    if frame.index.has_duplicates:return None
    valid=[d.date() for d,r in frame.iterrows()
           if math.isfinite(float(r.temperature_c)) and math.isfinite(float(r.hdd))]
    if not valid:return None
    usable=not item.get("failed") and (kind!="forecast" or now-at<=timedelta(hours=12))
    return (usable,len(valid),max(valid),at)


def _weather(store,kind,now):
    from .weather_gas import hourly_weather
    today=now.astimezone(ROME).date()
    prefix=f"weather-gas-v2-{kind}-"
    expected=(today-timedelta(days=20),today-timedelta(days=7)) if kind=="era5" else (today+timedelta(days=1),today+timedelta(days=7))
    best=None;rank=None;budget=4_000_000
    # Exact known prefix and bounded metadata search; no arbitrary cache keys.
    for key,_,size in store.cached_entries(prefix,limit=8):
        try:
            suffix=key[len(prefix):]
            if len(suffix)!=21 or suffix[10]!="-":continue
            first,last=date.fromisoformat(suffix[:10]),date.fromisoformat(suffix[11:])
            if not 0<=(last-first).days<=366 or last<expected[0] or first>expected[1] or size>min(2_000_000,budget):continue
            raw=_raw(store,key,now,min(2_000_000,budget))
            if raw is None:continue
            text,at=raw
            budget-=len(text.encode("utf-8"))
            if kind=="era5" and last>at.astimezone(ROME).date()-timedelta(days=7):continue
            frame,at,cached,failed=hourly_weather(text,at,first=first,last=last,cached=True)
            item={"frame":frame,"acquired":at,"cached":cached,"failed":failed}
            candidate=_weather_rank(item,kind,now)
            if candidate is not None and (rank is None or candidate>rank):
                best,rank=item,candidate
        except ERRORS:
            continue
    return best


def hydrate(state,store,now,*,inspections=None):
    """Return a shallow session projection; never mutate source state.

    Read only already acquired public evidence using production validators.
    Failure of one cache family cannot suppress another family.
    """
    if store is None:return state
    if inspections is None:inspections={}
    out=dict(state)
    try:
        from .monthly_recovery import journal as monthly_journal
        out["monthly_recovery"]=monthly_journal(store)
    except ERRORS:pass
    try:
        from .secondary_recovery import journal as secondary_journal
        out["secondary_recovery"]=secondary_journal(store)
    except ERRORS:pass
    bundles=dict(state.get(BUNDLES,{}))
    out[BUNDLES]=bundles
    out[PRICE_BUNDLE]=bundles.get("monthly")
    hydrated=set()
    with cached_only():
        try:
            from .eurostat import parse
            raw=_raw(store,"eurostat-nrg_cb_gasm-IT-bilancio-TJ_GCV",now,1_000_000)
            if raw:
                candidate=parse(json.loads(raw[0]),raw[1],cached=True,geo="IT")
                candidate_checks={}
                validated_inspection(candidate,now,"monthly",inspections=candidate_checks)
                prior=bundles.get("monthly")
                if _newer(candidate.origin,prior.origin if prior else None,now):
                    bundles["monthly"]=candidate
                    inspections.update(candidate_checks)
                    hydrated.add("monthly")
        except ERRORS:pass
        try:
            from .mensile import ARERA_CACHE,parse_arera
            raw=_raw(store,ARERA_CACHE,now,1_000_000)
            if raw:
                prices=parse_arera(*raw,cached=True)
                out[PRICE_STATE]=prices
                hydrated.add("arera")
        except ERRORS:pass
        try:
            from .entsog import load
            daily,_=load(store,now=now,months=2)
            candidate_checks={}
            validated_inspection(daily,now,"daily",inspections=candidate_checks)
            if daily.origin.retrieved_at>now:raise ValueError("Cache futura")
            prior=bundles.get("daily")
            if prior is None or _daily_rank(daily,now,candidate_checks)>_daily_rank(prior,now,inspections):
                bundles["daily"]=daily
                inspections.update(candidate_checks)
                hydrated.add("daily")
        except ERRORS:pass
        try:
            from .acer_market import CACHE_KEY,MAX_BYTES,parse_lng
            raw=_raw(store,CACHE_KEY,now,MAX_BYTES)
            item=parse_lng(*raw,cached=True) if raw else None
            prior=state.get("acer_lng_result_v1")
            if item and (prior is None or prior.acquired>now or item.acquired>prior.acquired):
                out["acer_lng_result_v1"]=item
                hydrated.add("acer")
        except ERRORS:pass
        for platform in ("AGSI+","ALSI"):
            key=platform+"_IT"
            saved=state.get(key,{})
            if saved.get("result") is not None:continue
            try:
                from .gas_data import cached_national_inventory
                item=cached_national_inventory(store,platform,now)
                if item:
                    out[key]={**saved,"result":{**item,"cached":True}}
                    hydrated.add(platform)
            except ERRORS:pass
        from .weather_source import STATE,enabled
        if enabled(state):
            weather=dict(state.get(STATE,{}))
            for kind in ("era5","forecast"):
                try:
                    item=_weather(store,kind,now)
                    prior=weather.get(kind)
                    old=_weather_rank(prior,kind,now) if prior else None
                    rank=_weather_rank(item,kind,now) if item else None
                    if rank is not None and (old is None or rank>old):
                        # Preserve a known later failed refresh: restoration is not reachability.
                        if prior and prior.get("failed"):
                            item={**item,"failed":True}
                        weather[kind]=item
                        hydrated.add(kind)
                except ERRORS:pass
            out[STATE]=weather
    out[HYDRATED]=hydrated
    return out
