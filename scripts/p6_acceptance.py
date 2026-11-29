"""Offline P6 workflow checks and independently reviewed private pilot metrics.

No network, provider credentials, raw imported market values or AI.
"""
import argparse
from datetime import datetime,timedelta,timezone
from decimal import Decimal
import json
from pathlib import Path
from statistics import median
from math import isfinite
from .p4_acceptance import identity,read_snapshot,stamp,counts
from gasops_app.early_warning import D1_IDS,screen
from gasops_app.gas_calendar import closed_gas_day

RULES=set(D1_IDS)|{"withdrawal"}
STATES={"normal","watch","high","unknown"}
TRUTH={"review_required","no_review_required","indeterminate"}
TASKS={"briefing","aggregate_exception","nomination_comparison","revision_review"}
LIMIT=("Reviewer-declared labels and timings; not independent provider verification, "
       "physical outage prediction, actual Snam adoption or operational certification.")

def ratio(n,d):return n/d if d else None

def assess(snapshot,review,digest):
    """One capture per gas day; explicit labels for all seven rule opportunities."""
    if snapshot.get("snapshot_scope")!="live_cache":raise ValueError("Live-cache export required")
    captured=stamp(snapshot["captured_at"])
    day=closed_gas_day(captured).isoformat()
    sid=snapshot["snapshot_id"]
    if (snapshot["gas_day"]!=day or not isinstance(sid,str) or len(sid)!=64
        or any(c not in "0123456789abcdef" for c in sid)
        or review.get("snapshot_id")!=sid or review.get("snapshot_sha256")!=digest
        or review.get("independent_labels") is not True):
        raise ValueError("Snapshot identity, latest closed day or independent review missing")
    if review.get("label_basis") not in ("contemporaneous_public_evidence","revised_public_evidence"):
        raise ValueError("Review basis required")
    rows=snapshot["early_warning"]["rows"]
    if len(rows)!=len(RULES) or {r["id"] for r in rows}!=RULES:
        raise ValueError("Incomplete or duplicate screening rules")
    labels=review["labels"]
    if not isinstance(labels,dict) or set(labels)!=RULES or any(v not in TRUTH for v in labels.values()):
        raise ValueError("Explicit label required for every rule, including indeterminate")
    c=dict(tp=0,fp=0,tn=0,fn=0,abstained_positive=0,abstained_negative=0,unlabelled=0,evaluated=0)
    for r in rows:
        state=r["state"];label=labels[r["id"]]
        if state not in STATES or r["gas_day"]!=day:raise ValueError("Invalid screening state or day")
        if state=="unknown" and r["score"] is not None:raise ValueError("Unknown has a score")
        if state!="unknown":
            if r["score"] is None:raise ValueError("Evaluated row lacks score")
            c["evaluated"]+=1
        if label=="indeterminate":c["unlabelled"]+=1;continue
        pos=label=="review_required"
        if state=="unknown":c["abstained_positive" if pos else "abstained_negative"]+=1
        elif state in ("watch","high"):c["tp" if pos else "fp"]+=1
        else:c["fn" if pos else "tn"]+=1
    balance=counts(snapshot["source_coverage"]);events=counts(snapshot["event_coverage"])
    diag=snapshot["balance_diagnostics"]
    q=diag["qualified"]
    if type(q) is not int or not 0<=q<=balance["valid"] or diag["expected"]!=balance["expected"]:
        raise ValueError("Invalid qualified coverage")
    pairs=[];seen=set()
    for p in review.get("pairs",[]):
        task=p["task"]
        if task not in TASKS or task in seen or p.get("same_evidence") is not True:
            raise ValueError("Unique supported paired task with same evidence required")
        seen.add(task)
        if p.get("order") not in ("manual_first","igor_first"):raise ValueError("Task order required")
        for key in ("manual_correct","igor_correct"):
            if type(p[key]) is not bool:raise ValueError("Explicit correctness required")
        for key in ("manual_seconds","igor_seconds"):
            v=p[key]
            if type(v) not in (int,float) or not isfinite(v) or not 0<v<=86400:
                raise ValueError("Invalid measured time")
        pairs.append({k:p[k] for k in ("task","order","manual_correct","igor_correct","manual_seconds","igor_seconds")})
    return {"gas_day":day,"snapshot_id":sid,"snapshot_sha256":digest,"label_basis":review["label_basis"],
            "counts":c,"balance":{"qualified":q,**balance},"events":events,"pairs":pairs}

def summarize(days,sha):
    identity(sha)
    if len({d["gas_day"] for d in days})!=len(days):raise ValueError("One preselected capture per gas day required")
    keys=("tp","fp","tn","fn","abstained_positive","abstained_negative","unlabelled","evaluated")
    # Do not pool prospective and retrospective labels.
    cohorts={}
    for basis in ("contemporaneous_public_evidence","revised_public_evidence"):
        subset=[d for d in days if d["label_basis"]==basis]
        c={k:sum(d["counts"][k] for d in subset) for k in keys}
        n=len(subset)*len(RULES)
        cohorts[basis]={"days":len(subset),"rule_opportunities":n,**c,
            "screening_coverage":ratio(c["evaluated"],n),"label_coverage":ratio(n-c["unlabelled"],n),
            "precision":ratio(c["tp"],c["tp"]+c["fp"]),
            "recall_including_abstentions":ratio(c["tp"],c["tp"]+c["fn"]+c["abstained_positive"]),
            "false_positive_rate_evaluated_negatives":ratio(c["fp"],c["fp"]+c["tn"])}
    def timings(pairs):
        both=[p for p in pairs if p["manual_correct"] and p["igor_correct"]]
        return {"pairs":len(pairs),"manual_correct":sum(p["manual_correct"] for p in pairs),
                "igor_correct":sum(p["igor_correct"] for p in pairs),"both_correct":len(both),
                "median_saved_seconds_both_correct":median(p["manual_seconds"]-p["igor_seconds"] for p in both) if both else None,
                "median_relative_saving_both_correct":median(1-p["igor_seconds"]/p["manual_seconds"] for p in both) if both else None}
    pairs=[p for d in days for p in d["pairs"]]
    return {"version":1,"scope":"reviewer_declared_pilot","evaluation_commit":sha,"days":len(days),
            "screening":cohorts,"paired_tasks":timings(pairs),
            "by_task":{k:timings([p for p in pairs if p["task"]==k]) for k in sorted(TASKS)},
            "by_order":{k:timings([p for p in pairs if p["order"]==k]) for k in ("manual_first","igor_first")},
            "briefing_pairs_under_120_seconds":sum(p["task"]=="briefing" and p["igor_correct"] and p["igor_seconds"]<120 for p in pairs),
            "balance_qualified_coverage":ratio(sum(d["balance"]["qualified"] for d in days),sum(d["balance"]["expected"] for d in days)),
            "event_coverage":ratio(sum(d["events"]["valid"] for d in days),sum(d["events"]["expected"] for d in days)),
            "captures":[{k:d[k] for k in ("gas_day","snapshot_id","snapshot_sha256","label_basis")} for d in days],
            "limitation":LIMIT,"operational_certification":False}

def benchmark(sha):
    """Fixed synthetic inputs through the real screening, freeze and briefing."""
    identity(sha)
    from gasops_app.system_status import Measure,Coverage,build_status,StatusPolicy
    from gasops_app.italian_network import load_network_assets
    from gasops_app.operational_snapshot import freeze,state_export
    from gasops_app.operational_reporting import project
    from gasops_app.morning_briefing import build,markdown
    now=datetime(2026,11,29,12,tzinfo=timezone.utc)
    day=closed_gas_day(now);prev=day-timedelta(days=1)
    def m(d,v,**kw):
        fields=dict(value=Decimal(str(v)),unit="GWh/d",gas_day=d,source_id="fixture",source="fixture",
                    scope="fixture",status="historical",freshness="fresh",coverage=Coverage(1,1),
                    retrieved_at=now-timedelta(hours=1))
        fields.update(kw);return Measure(**fields)
    checks=[]
    def check(name,passed):checks.append({"id":name,"passed":bool(passed)})
    # Hand-calculated expected values, not labels generated by the detector.
    for name,value,expected,score in (("normal",110,"normal",10),("watch",85,"watch",-15),("high",130,"high",30)):
        r=next(r for r in screen(day,now,{"demand":m(day,value)},{"demand":m(prev,100)}, {})["rows"] if r["id"]=="demand")
        check("aggregate_"+name,r["state"]==expected and Decimal(r["score"])==score)
    r=next(r for r in screen(day,now,{"demand":m(day,130)},{"demand":m(prev,100,freshness="stale")}, {})["rows"] if r["id"]=="demand")
    check("stale_comparator_abstention",r["state"]=="unknown" and r["score"] is None)
    history={day-timedelta(days=i):m(day-timedelta(days=i),100) for i in range(1,8)}
    r=next(r for r in screen(day,now,{"withdrawal":m(day,160)}, {},history)["rows"] if r["id"]=="withdrawal")
    check("storage_ratio",r["state"]=="high" and Decimal(r["score"])==Decimal("1.6"))
    n=load_network_assets();policy=StatusPolicy()
    current=build_status(n,(),{},now,gas_day=day,policy=policy)
    previous=build_status(n,(),{},now,gas_day=prev,policy=policy)
    live=freeze(current,now,"live_cache",policy)
    projection=project(live,previous,now);brief=build(projection,now)
    check("snapshot_identity",brief["snapshot_id"]==live.snapshot_id==json.loads(state_export(live))["snapshot_id"])
    check("no_data_no_false_green",brief["balance"]["qualified"]==0 and brief["early_warning"]["unknown"]==7 and not brief["balance"]["reconcilable"])
    check("event_absence_not_inferred",brief["events"]["active_event_count"] is None)
    check("priorities_preserved",bool(brief["priorities"]) and len(brief["priorities"])<=5)
    check("archive_withheld",build(project(freeze(current,now,"bundled_archive",policy),previous,now),now) is None)
    check("local_briefing",bool(markdown(brief)) and "Prezzi GME esclusi" in markdown(brief))
    return {"version":1,"scope":"synthetic_workflow_only","tested_commit":sha,"checks":checks,
            "passed":all(c["passed"] for c in checks),"passed_count":sum(c["passed"] for c in checks),
            "total":len(checks),"pilot_metrics":None,"operational_certification":False}

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sha",required=True)
    parser.add_argument("--manifest",type=Path,help="Local JSON list of snapshot and review file paths")
    parser.add_argument("--output",type=Path,required=True)
    a=parser.parse_args()
    if a.manifest:
        entries=json.loads(a.manifest.read_text(encoding="utf-8"))
        if not isinstance(entries,list) or not 1<=len(entries)<=366:raise ValueError("Expected 1–366 captures")
        days=[]
        for e in entries:
            snapshot,digest=read_snapshot(a.manifest.parent/e["snapshot"])
            review,_=read_snapshot(a.manifest.parent/e["review"])
            days.append(assess(snapshot,review,digest))
        report=summarize(days,a.sha)
    else:report=benchmark(a.sha)
    with a.output.open("x",encoding="utf-8") as f:json.dump(report,f,indent=2,allow_nan=False);f.write("\n")
    print("P6:",report["scope"],"PASS" if report.get("passed") else "FAIL" if "passed" in report else "review metrics only")
    return int(not report["passed"]) if "passed" in report else 0

if __name__=="__main__":raise SystemExit(main())
