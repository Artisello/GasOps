"""Private offline review of P5 deployment evidence. Never certify live operation."""
import argparse
from datetime import datetime,timedelta,timezone
from hashlib import sha256
import json
from pathlib import Path
import re
from .p4_acceptance import audit_snapshot,identity,stamp,read_snapshot,BLOCKER

MAX_AGE=timedelta(hours=24)
ENGINEERING=("release","security","backtest")
LIVE=("snapshot_pair","balance","events","source_health","terna","ai","forecast")
MANUAL=("deployment_access","deployment_storage","production_restore","provider_terms_and_free_accounts","deployed_dependency_inventory","browser_session_isolation")
HEX=re.compile(r"[a-f0-9]{64}")


def evaluate(sha,documents,now):
    identity(sha)
    if now.utcoffset() is None:raise ValueError("Timezone required")
    gates={}
    def gate(key,fn):
        try:
            item=fn()
            gates[key]=item if isinstance(item,dict) else {"status":"passed" if item else "review"}
        except (ValueError,TypeError,KeyError,AttributeError,ArithmeticError):
            gates[key]={"status":"invalid_evidence"}
    def present(key,fn):
        if key not in documents:return {"status":"not_evidenced"}
        return fn(documents[key])
    def recent(value):
        return timedelta(0)<=now-stamp(value)<=MAX_AGE
    def exact(obj,key):
        return obj[key]==sha
    def count(value):
        if type(value) is not int or value<0:raise ValueError("Invalid count")
        return value
    def release(r):
        required={"commit_identity","dependency_compatibility","assistant_fixture","pytest","structural_readiness"}
        return exact(r,"tested_commit") and r["scope"]=="offline_ci_only" and r["offline_passed"] is True and required<=r["gates"].keys() and all(v is True for v in r["gates"].values()) and count(r["pytest"]["passed"])>0 and count(r["pytest"]["failures"])==count(r["pytest"]["errors"])==0
    def security(r):
        return exact(r,"checkout_sha") and r["status"]=="passed" and r["coverage_complete"] is True and count(r["resolved_packages"])==count(r["audited_packages"])>0 and count(r["advisories"])==0 and not r["findings"] and r["scan_exit_code"]==0 and timedelta(0)<=now-stamp(r["checked_at"])<=timedelta(days=7)
    def backtest(r):
        return exact(r,"tested_commit") and r["scope"]=="retrospective_revised_public_archive" and r["benchmark_passed"] is True
    for key,fn in (("release",release),("security",security),("backtest",backtest)):
        gate(key,lambda key=key,fn=fn:present(key,fn))
    def pair():
        if not {"status","quality"}<=documents.keys():return {"status":"not_evidenced"}
        s,q=documents["status"],documents["quality"]
        keys=("snapshot_id","captured_at","snapshot_scope","gas_day","source_coverage")
        if not HEX.fullmatch(s["snapshot_id"]) or any(s[k]!=q[k] for k in keys):
            return {"status":"invalid_evidence"}
        expected=[r for r in s["attention"] if r["category"]=="quality"]
        if q["evidence"]!=expected:return {"status":"invalid_evidence"}
        if s["snapshot_scope"]!="live_cache" or not recent(s["captured_at"]):return {"status":"review"}
        audit=audit_snapshot(s,sha,stamp(s["captured_at"]),now)
        return {"status":"passed" if audit["gates"]["latest_closed_gas_day"] else "review","gas_day":audit["gas_day"]}
    gate("snapshot_pair",pair)
    def snapshot_gate(key):
        if gates["snapshot_pair"]["status"]!="passed":return {"status":"not_evidenced","reason":"matching recent live snapshot pair required"}
        s=documents["status"]
        r=audit_snapshot(s,sha,stamp(s["captured_at"]),now)
        if key=="balance":
            return {"status":"blocked","available":r["balance"]["available"],"qualified":r["balance"]["qualified"],"expected":9,"reconcilable":False,"reason":"Jarvis unauthorized; physical reconciliation not certified"}
        if key=="events":
            e=s["event_monitoring"]
            full=r["gates"]["reported_event_points_complete"] and e["status"]=="complete_mapped_scope" and e["iip_status"]=="complete" and count(e["unresolved"])==0 and e["active_event_count"] is None
            return {"status":"passed" if full else "review","valid":r["events"]["valid"],"expected":r["events"]["expected"],"scope":"mapped points only"}
        return {"status":"passed" if r["gates"]["reported_selected_sources_complete"] else "review","sources":{k:v["status"] for k,v in r["sources"].items()}}
    for key in ("balance","events","source_health"):
        gate(key,lambda key=key:snapshot_gate(key))
    def terna(t):
        names={"Actual Generation","Total Load"}
        ok=recent(t["checked_at"]) and t["coverage_passed"] is True and t["oauth"]["status"]=="acquired" and set(t["services"])==names and all(count(v["valid"])==count(v["expected"])==14 and v["http_status"]==200 and v["outcome"] in ("acquired","partial") and v["missing_days"]==[] for v in t["services"].values())
        return {"status":"passed" if ok else "review","services":{k:{"valid":count(t["services"][k]["valid"]),"expected":count(t["services"][k]["expected"])} for k in sorted(names)}}
    gate("terna",lambda:present("terna",terna))
    def ai(r):
        trace=r["assumptions"]["ai_provider_trace_v1"]
        accepted=trace["accepted"]
        if not recent(r["finished_at"]) or r["mode"]!="LLM-assisted" or not r["interpretation"] or not r["validated_at"] or not accepted:return {"status":"review"}
        # A cached synthesis is not a live provider check.
        ok=(accepted in trace["attempts"] and accepted["outcome"]=="response" and accepted["sent"] is True and accepted["http_status"]==200 and accepted["provider"] in ("Groq","OpenRouter","Gemini","Ollama locale"))
        return {"status":"passed" if ok else "review","provider":accepted["provider"] if accepted["provider"] in ("Groq","OpenRouter","Gemini","Ollama locale") else "other","scope":"one accepted synthesis; not general accuracy or account billing"}
    gate("ai",lambda:present("ai",ai))
    def forecast(r):
        from gasops_app.forecast_ledger import HORIZONS
        required={(s,h) for s,g in (("SRG","daily"),("IT","monthly")) for h in HORIZONS[g]}
        rows=[x for x in r["scores"] if x["vintage"]=="first"]
        pairs={(x["series"],x["horizon"]):count(x["n"]) for x in rows}
        if len(pairs)!=len(rows) or set(pairs)!=required:return {"status":"invalid_evidence"}
        # Aggregate diagnostic sample is reported, not proof of accuracy.
        ok=recent(r["as_of"]) and all(n>=30 for n in pairs.values())
        return {"status":"passed" if ok else "review","sample_counts":{f"{s}:{h}":n for (s,h),n in sorted(pairs.items())},"scope":"reported prospective sample size only"}
    gate("forecast",lambda:present("forecast",forecast))
    for k in MANUAL:gates[k]={"status":"not_independently_verified"}
    return {"schema_version":1,"declared_deployed_commit":sha,"reviewed_at":now.isoformat(),
            "scope":"private operator evidence review, no independent attestation",
            "engineering_passed":all(gates[k]["status"]=="passed" for k in ENGINEERING),
            "gates":gates,"jarvis":{"status":"blocked","reason":BLOCKER},
            "live_acceptance":"not_certified","operational_certification":False}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sha",required=True)
    for name in (*ENGINEERING,"status","quality","terna","ai","forecast"):
        parser.add_argument("--"+name,type=Path)
    parser.add_argument("--output",required=True,type=Path)
    args=parser.parse_args()
    documents={};digests={};invalid=[]
    for name in (*ENGINEERING,"status","quality","terna","ai","forecast"):
        path=getattr(args,name)
        if path is not None:
            try:documents[name],digests[name]=read_snapshot(path)
            except (OSError,ValueError,TypeError):invalid.append(name)
    result=evaluate(args.sha,documents,datetime.now(timezone.utc))
    result["input_sha256"]=digests
    result["unreadable_inputs"]=invalid
    if invalid:result["engineering_passed"]=False
    with args.output.open("x",encoding="utf-8") as file:
        json.dump(result,file,indent=2,allow_nan=False)
        file.write("\n")
    print("P5 evidence review:", "engineering evidence passed" if result["engineering_passed"] else "engineering evidence incomplete or failed", "; live not certified")
    return 0 if result["engineering_passed"] else 1


if __name__=="__main__":
    raise SystemExit(main())
