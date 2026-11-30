"""Session-only authorized GME history. No persistence, public exports or AI."""
from datetime import date,timedelta
from decimal import Decimal

from . import gme_market as g
from .gas_calendar import closed_gas_day

STATE="gme_private_history_v1"
MAX_WINDOWS=24
TARGET_DAYS=558
KINDS=("igi","prices")


def retain(history,item,now):
    if (item.get("origin")!="api" or item.get("kind") not in KINDS
        or item["acquired"].utcoffset() is None or item["acquired"]>now
        or len(item["rows"])>1000):return history
    g.validate_window(item["kind"],item["segment"],item["first"],item["last"],closed_gas_day(item["acquired"]))
    key=(item["kind"],item["segment"],item["first"],item["last"])
    old=history.get(key)
    if old and (old["acquired"]>item["acquired"] or
                old["rows"] and not item["rows"] and old["acquired"]!=item["acquired"]):return history
    # Same-window, same-time conflicting editions are not evidence of a price.
    if old and old["acquired"]==item["acquired"]:
        if old.get("ambiguous") or old["rows"]==item["rows"]:return history
        return {**history,key:{**old,"rows":(),"ambiguous":True}}
    updated={**history,key:item}
    keys=sorted((k for k in updated if k[:2]==key[:2]),key=lambda k:(k[3],updated[k]["acquired"]),reverse=True)
    for k in keys[MAX_WINDOWS:]:updated.pop(k)
    return updated


def windows(cutoff,kind,segment):
    first=max(g.FIRST_DAY,cutoff-timedelta(days=TARGET_DAYS-1))
    end=cutoff
    while end>=first:
        start=max(first,end-timedelta(days=g.MAX_DAYS-1))
        yield kind,segment,start,end
        end=start-timedelta(days=1)


def next_window(history,kind,segment,cutoff):
    """One explicit click requests at most one official window, not a bulk loop."""
    relevant=[v for k,v in history.items() if k[:2]==(kind,segment)]
    for w in windows(cutoff,kind,segment):
        covered=set()
        for v in relevant:
            a=max(w[2],v["first"]);b=min(w[3],v["last"])
            if a<=b:covered.update(a+timedelta(days=i) for i in range((b-a).days+1))
        if len(covered)<(w[3]-w[2]).days+1:return w
    return None


def evidence(history,kind,segment,cutoff):
    """Coverage by field and product; newest observed edition, not first publication.
    Missing measures and tied conflicting editions never turn into zero.
    """
    first=max(g.FIRST_DAY,cutoff-timedelta(days=TARGET_DAYS-1))
    relevant=[v for k,v in history.items() if k[:2]==(kind,segment)]
    requested=set();records={}
    spec=g.DATASETS[kind]
    fields=("Price",) if kind=="igi" else ("WeightedAveragePrice","MaxPurchaseSRGPrice","MinSaleSRGPrice")
    for item in relevant:
        a=max(first,item["first"]);b=min(cutoff,item["last"])
        if a<=b:requested.update(a+timedelta(days=i) for i in range((b-a).days+1))
        for row in item["rows"]:
            day=date.fromisoformat(row["FlowDate"])
            if not a<=day<=b:continue
            identity=tuple(row.get(d) for d in spec.dimensions)
            key=(day,identity)
            edition=(item["acquired"],tuple(row.get(f) for f in fields))
            records.setdefault(key,[]).append(edition)
    groups={}
    conflicts=0
    for (day,identity),versions in records.items():
        newest=max(v[0] for v in versions)
        values={v[1] for v in versions if v[0]==newest}
        counts=groups.setdefault(identity,{f:0 for f in fields})
        if len(values)!=1:
            conflicts+=1;continue
        for f,value in zip(fields,next(iter(values)),strict=True):
            if isinstance(value,Decimal) and value.is_finite():counts[f]+=1
    return {"first":first,"last":cutoff,"expected":(cutoff-first).days+1,
            "requested":len(requested),"windows":len(relevant),"conflicting_days":conflicts,
            "coverage":[{"scope":" · ".join(str(x) for x in identity) or segment,**counts}
                        for identity,counts in sorted(groups.items(),key=lambda x:repr(x[0]))]}


def dated_price_movements(history,segment,product,cutoff):
    """Retrospective latest observed copies, exact D−1, no synthetic vintage."""
    first=max(g.FIRST_DAY,cutoff-timedelta(days=TARGET_DAYS-1))
    by_day={}
    for key,item in history.items():
        if key[:2]!=("igi",segment):continue
        for row in item["rows"]:
            if row.get("Product")!=product:continue
            day=date.fromisoformat(row["FlowDate"])
            if not max(first,item["first"])<=day<=min(cutoff,item["last"]):continue
            by_day.setdefault(day,[]).append((item["acquired"],row.get("Price")))
    values={}
    for day,editions in by_day.items():
        stamp=max(x[0] for x in editions)
        unique={x[1] for x in editions if x[0]==stamp}
        if len(unique)!=1:continue
        v=next(iter(unique))
        if isinstance(v,Decimal) and v.is_finite():values[day]=v
    changes={d:float(values[d]-values[d-timedelta(days=1)]) for d in sorted(values)
             if d-timedelta(days=1) in values}
    return changes,(cutoff-first).days


def price_movements(history,segment,product,cutoff):
    changes,expected=dated_price_movements(history,segment,product,cutoff)
    return list(changes.values()),expected
