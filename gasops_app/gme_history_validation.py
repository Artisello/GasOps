"""Private local validation: no values, product identifiers, or credentials in report."""
from collections import defaultdict
from datetime import date,timedelta
from decimal import Decimal
from . import gme_market as g,gme_history as h
from .gas_calendar import closed_gas_day

MIN_CHANGES=500
MIN_COVERAGE=.8
REPAIR_COOLDOWN=timedelta(hours=12)


def validate(history,kind,segment,now):
    if now.utcoffset() is None:raise ValueError("Timezone required")
    cutoff=closed_gas_day(now)
    first=max(g.FIRST_DAY,cutoff-timedelta(days=h.TARGET_DAYS-1))
    fields=("Price",) if kind=="igi" else ("WeightedAveragePrice","MaxPurchaseSRGPrice","MinSaleSRGPrice")
    records=defaultdict(list);requested=set();invalid=ambiguous=windows=0
    eligible_windows=[]
    for key,item in history.items():
        if key[:2]!=(kind,segment):continue
        windows+=1
        try:
            if key!=(item["kind"],item["segment"],item["first"],item["last"]) or item["origin"]!="api" or item["acquired"].utcoffset() is None or item["acquired"]>now:
                raise ValueError("Invalid provenance")
            g.validate_window(kind,segment,item["first"],item["last"],closed_gas_day(item["acquired"]))
            if len(item["rows"])>1000:raise ValueError("Window too large")
            parsed={}
            for row in item["rows"]:
                day=date.fromisoformat(row["FlowDate"])
                identity=tuple(row.get(d) for d in g.DATASETS[kind].dimensions)
                if not item["first"]<=day<=item["last"] or any(not isinstance(x,str) or not x.strip() for x in identity):
                    raise ValueError("Invalid identity")
                cell=(day,identity)
                values=tuple(row.get(f) for f in fields)
                if cell in parsed or any(v is not None and (not isinstance(v,Decimal) or not v.is_finite()) for v in values):
                    raise ValueError("Invalid measures or duplicate")
                parsed[cell]=values
            if item.get("ambiguous"):
                ambiguous+=1
                eligible_windows.append((key,item["acquired"],True))
                continue
        except (ValueError,TypeError,KeyError,AttributeError):
            invalid+=1
            continue
        eligible_windows.append((key,item["acquired"],False))
        a=max(first,item["first"]);b=min(cutoff,item["last"])
        if a<=b:requested.update(a+timedelta(days=i) for i in range((b-a).days+1))
        for cell,values in parsed.items():
            if a<=cell[0]<=b:records[cell].append((item["acquired"],values))
    groups=defaultdict(lambda:{f:set() for f in fields})
    conflicts=0
    overlapping=changed=unchanged=0
    primary_days=set();conflict_days=set()
    for (day,identity),versions in records.items():
        group=groups[identity]
        newest=max(v[0] for v in versions)
        unique={v[1] for v in versions if v[0]==newest}
        if len({v[0] for v in versions})>1:
            overlapping+=1
            if len({v[1] for v in versions})>1:changed+=1
            else:unchanged+=1
        if len(unique)!=1:
            conflicts+=1;conflict_days.add(day);continue
        if next(iter(unique))[0] is not None:primary_days.add(day)
        for f,v in zip(fields,next(iter(unique)),strict=True):
            if v is not None:group[f].add(day)
    expected=(cutoff-first).days+1
    rows=[]
    for i,(_,group) in enumerate(sorted(groups.items(),key=lambda x:repr(x[0])),1):
        for f,days in group.items():
            pairs=sum(d-timedelta(days=1) in days for d in days)
            eligible=kind=="igi" and pairs>=MIN_CHANGES and pairs>=MIN_COVERAGE*(expected-1) and not (invalid or ambiguous or conflicts)
            rows.append({"series":i,"field":f,"observed_days":len(days),"expected_days":expected,
                         "missing_days":expected-len(days),"consecutive_changes":pairs,
                         "expected_changes":expected-1,"evt_sample_gate":eligible if kind=="igi" else None})
    missing_primary=requested-primary_days
    repairs=[]
    for key,acquired,ambiguous_window in sorted(eligible_windows,key=lambda x:(x[0][3],x[0][2]),reverse=True):
        a,b=max(first,key[2]),min(cutoff,key[3])
        if a>b:continue
        gaps=sum(a<=d<=b for d in missing_primary)
        conflicts_in_window=sum(a<=d<=b for d in conflict_days)
        if ambiguous_window or gaps or conflicts_in_window:
            repairs.append({"first":str(key[2]),"last":str(key[3]),"acquired":acquired.isoformat(),
                            "missing_primary_days":gaps,"conflicting_days":conflicts_in_window,
                            "ambiguous_window":ambiguous_window})
    return {"version":1,"kind":kind,"as_of":now.isoformat(),"expected_days":expected,"requested_days":len(requested),
            "windows":windows,"invalid_windows":invalid,"ambiguous_windows":ambiguous,"conflicting_identities":conflicts,
            "series":rows,"requested_days_without_primary_price":len(missing_primary),
            "retained_overlap":{"different_acquisition_cells":overlapping,"changed_cells":changed,"unchanged_cells":unchanged},
            "repair_candidates":repairs,"status":"review" if invalid or ambiguous or conflicts else "insufficient" if not rows or len(requested)<expected or any(r["missing_days"] for r in rows) else "complete",
            "historical_vintages_verified":False,"operational_certification":False,
            "limitation":"Only local latest-copy coverage. Sample gate is not EVT fit validation or risk backtesting."}


def next_repair(audit,kind,segment,now,attempts):
    """Retry one existing exact window, never evict history via narrow queries.

    No automatic retries. Missing primary price does not prove a publication
    error; optional SRG extrema may legitimately be absent.
    """
    if now.utcoffset() is None:raise ValueError("Timezone required")
    from datetime import datetime
    for candidate in audit["repair_candidates"]:
        key=(kind,segment,date.fromisoformat(candidate["first"]),date.fromisoformat(candidate["last"]))
        acquired=datetime.fromisoformat(candidate["acquired"])
        tried=attempts.get(key)
        latest=max(acquired,tried) if tried is not None else acquired
        if latest<=now and now-latest>=REPAIR_COOLDOWN:
            return key
    return None
