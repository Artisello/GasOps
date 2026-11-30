"""Offline source recovery review, not live certification or provider verification."""
import argparse
from collections import Counter
from datetime import datetime,timezone
import json
from pathlib import Path
from .p4_acceptance import read_snapshot,stamp,identity
from .p7_source_acceptance import audit,SOURCES,require


def source_rows(snapshot):
    at=stamp(snapshot["captured_at"])
    output={}
    for name in SOURCES:
        rows=[r for r in snapshot["source_health"] if r.get("source")==name]
        require(len(rows)==1,"Missing or duplicate core source: "+name)
        r=rows[0]
        n,d=r["valid"],r["expected"]
        require(type(n) is int and type(d) is int and 0<=n<=d,"Invalid coverage: "+name)
        acquired=stamp(r["acquired"]) if r.get("acquired") else None
        attempted=stamp(r["attempt"]) if r.get("attempt") else None
        require(not acquired or acquired<=at,"Future acquisition: "+name)
        require(not attempted or attempted<=at,"Future attempt: "+name)
        status=r["status"]
        if status=="Copertura verificata":
            require(n==d and d>0 and acquired is not None,"Unsupported verified coverage: "+name)
        classification=("verified_coverage" if status=="Copertura verificata" else
                        "disabled" if status=="Disattivato" else
                        "unavailable" if not n else "review")
        output[name]={"scope":r["scope"],"valid":n,"expected":d,"classification":classification,
                      "latest":r.get("latest"),"acquired":r.get("acquired"),"attempt":r.get("attempt"),
                      "attempt_basis":r.get("attempt_basis"),"attempt_outcome":r.get("attempt_outcome"),
                      "attempt_http_status":r.get("attempt_http_status"),"status":status}
    return output


def review(before,after,before_priorities,after_priorities,now):
    base=audit(before,before_priorities,now)
    current=audit(after,after_priorities,now)
    first,second=stamp(base["captured_at"]),stamp(current["captured_at"])
    require(second>first,"Newer capture required")
    old,new=source_rows(before),source_rows(after)
    changes=[]
    for name in SOURCES:
        a,b=old[name],new[name]
        same_scope=a["scope"]==b["scope"]
        comparable=same_scope and a["expected"]==b["expected"] and b["expected"]>0
        acquired_after=bool(b["acquired"] and stamp(b["acquired"])>first)
        attempted_after=bool(b["attempt"] and stamp(b["attempt"])>first)
        evidence=("new_acquisition" if acquired_after else "new_attempt_only" if attempted_after else "no_new_evidence")
        changes.append({"source":name,"before":a,"after":b,"same_scope":same_scope,
                        "same_denominator":comparable,"coverage_count_delta":b["valid"]-a["valid"] if comparable else None,
                        "same_gas_day":base["gas_day"]==current["gas_day"],
                        "evidence":evidence,"observations_recovered":same_scope and a["valid"]==0 and b["valid"]>0 and acquired_after})
    return {"version":1,"baseline_capture":base["captured_at"],"current_capture":current["captured_at"],
            "baseline_counts":dict(Counter(r["classification"] for r in old.values())),
            "current_counts":dict(Counter(r["classification"] for r in new.values())),
            "sources":changes,"source_scope":"ten monitored core series; other modules in paired snapshot audit",
            "baseline_pair":base,"current_pair":current,"gme_private_history_checked":False,
            "deployment_attested":False,"operational_certification":False,
            "limitation":"Counts compare diagnostic windows, not paired observation-level accuracy. Different gas days or windows are not causal evidence. No live provider authentication, private GME data, or deployment identity verified."}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--sha",required=True)
    for k in ("baseline-snapshot","baseline-priorities","snapshot","priorities","output"):
        p.add_argument("--"+k,required=True,type=Path)
    a=p.parse_args();identity(a.sha)
    before,bs=read_snapshot(a.baseline_snapshot);bp,bps=read_snapshot(a.baseline_priorities)
    after,cs=read_snapshot(a.snapshot);cp,cps=read_snapshot(a.priorities)
    result=review(before,after,bp,cp,datetime.now(timezone.utc))
    result.update(evaluator_commit=a.sha,baseline_snapshot_sha256=bs,baseline_priorities_sha256=bps,
                  current_snapshot_sha256=cs,current_priorities_sha256=cps)
    with a.output.open("x",encoding="utf-8") as f:json.dump(result,f,ensure_ascii=False,indent=2,allow_nan=False)
    return 0


if __name__=="__main__":raise SystemExit(main())
