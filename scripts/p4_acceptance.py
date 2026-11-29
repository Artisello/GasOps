"""P4.9: retrospective public-data benchmark and private snapshot acceptance.

No provider requests, credentials, LLM calls, production writes or certification.
"""
import argparse
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
import re
from statistics import mean

BLOCKER="Snam Jarvis APIs unavailable: customer-only access; no authorized credentials."
BALANCE_IDS={"imports","lng","withdrawal","production","conventional","power","exports","injection","linepack"}
MAX_BYTES=12_000_000


def identity(sha):
    if not isinstance(sha,str) or not re.fullmatch(r"[a-f0-9]{40}",sha):
        raise ValueError("Exact commit SHA required")
    return sha


def read_snapshot(path):
    with Path(path).open("rb") as f:
        raw=f.read(MAX_BYTES+1)
    if len(raw)>MAX_BYTES:raise ValueError("Snapshot too large")
    obj=json.loads(raw)
    if not isinstance(obj,dict):raise ValueError("Invalid snapshot")
    return obj,sha256(raw).hexdigest()


def stamp(value):
    dt=datetime.fromisoformat(value)
    if dt.utcoffset() is None:raise ValueError("Timezone required")
    return dt


def counts(row):
    a,b=row["valid"],row["expected"]
    if type(a) is not int or type(b) is not int or not 0<=a<=b:
        raise ValueError("Invalid coverage")
    return {"valid":a,"expected":b}


def audit_snapshot(snapshot,sha,captured,now):
    """Audit reported evidence, not authenticity or independent provider success."""
    from gasops_app.gas_calendar import closed_gas_day
    identity(sha)
    if captured.utcoffset() is None or now.utcoffset() is None or captured>now:
        raise ValueError("Invalid capture time")
    day=date.fromisoformat(snapshot["gas_day"])
    balance=counts(snapshot["source_coverage"])
    event=counts(snapshot["event_coverage"])
    diag=snapshot["balance_diagnostics"]
    rows=diag["components"]
    if (not isinstance(rows,list) or len(rows)!=9 or {r["id"] for r in rows}!=BALANCE_IDS
        or any(r["state"] not in ("qualified","review","missing") for r in rows)):
        raise ValueError("Invalid balance diagnostics")
    qualified=sum(r["state"]=="qualified" for r in rows)
    available=sum(r["state"]!="missing" for r in rows)
    if (balance!={"valid":available,"expected":9} or
        any(type(diag[k]) is not int for k in ("available","qualified","expected")) or
        (diag["available"],diag["qualified"],diag["expected"])!=(available,qualified,9)):
        raise ValueError("Inconsistent balance coverage")
    if type(snapshot["reconcilable"]) is not bool:raise ValueError("Invalid reconciliation flag")
    if snapshot["reconcilable"]:raise ValueError("Unexpected reconciliation claim; Jarvis unavailable")
    health={}
    for name in ("Terna · generazione termica","Terna · fabbisogno","ENTSOG · prelievi","GIE · AGSI+","GIE · ALSI"):
        matches=[r for r in snapshot["source_health"] if r["source"]==name]
        if len(matches)>1:raise ValueError("Ambiguous source")
        if not matches:
            health[name]={"status":"not_evidenced"}
            continue
        r=matches[0]
        c=counts(r)
        acquired=stamp(r["acquired"]) if r.get("acquired") else None
        if acquired and acquired>captured:raise ValueError("Future acquisition")
        # No copying free text, credentials, provider IDs, values or raw payloads.
        full=c["expected"]>0 and c["valid"]==c["expected"]
        status="reported_complete" if full and acquired and r.get("status")=="Copertura verificata" else "review"
        if not c["valid"]:status="unavailable"
        health[name]={**c,"status":status,"acquired":acquired.isoformat() if acquired else None}
    gates={"recent_capture":now-captured<=timedelta(hours=24),
           "latest_closed_gas_day":day==closed_gas_day(captured),
           "reported_balance_components_complete":qualified==9,
           "reported_event_points_complete":event["expected"]>0 and event["valid"]==event["expected"],
           "reported_selected_sources_complete":all(r["status"]=="reported_complete" for r in health.values())}
    return {"schema_version":1,"scope":"operator_export_review_only","declared_deployed_commit":sha,
            "captured_at":captured.isoformat(),"gas_day":str(day),"gates":gates,
            "balance":{"available":available,"qualified":qualified,"expected":9,"reconcilable":False},
            "events":event,"sources":health,"jarvis":{"status":"blocked","reason":BLOCKER},
            "independent_live_verification":False,"operational_certification":False}


def benchmark(sha):
    """Same model implementations, fixed archive window; revised data, not live vintages."""
    from gasops_app.data import jrc_archive
    from gasops_app.quality import inspect
    from gasops_app.forecast import MODELS,forecast,compare,choose,AUTOMATIC
    from dataclasses import asdict
    identity(sha)
    bundle=jrc_archive()
    series=inspect(bundle,datetime.now(timezone.utc)).usable["demand_gwh"].iloc[-730:]
    from gasops_app.horizon_validation import audit as horizon_audit
    models={m:forecast(series,"daily",m,include_horizons=True) for m in MODELS}
    horizon_evidence=horizon_audit(series,"daily",models)
    scores=compare(models)
    selected=choose(models,scores,AUTOMATIC)
    validation=selected.selection_validation
    trace=validation.get("trace",[])
    # Gate evaluates reproducibility and causal ordering, not a demanded MAE win.
    evaluated=(validation.get("status")=="evaluated" and len(trace)>=12
        and len(trace)==validation.get("test_n")
        and all(r["selection_to"]<=r["train_end"]<r["period"] for r in trace)
        and len({r["period"] for r in trace})==len(trace)
        and isfinite(validation["test_mae"]) and isfinite(validation["baseline_test_mae"]))
    return {"schema_version":1,"scope":"retrospective_revised_public_archive","tested_commit":sha,
            "source":"JRC ENaGaD Italy v1.1","source_url":bundle.origin.url,"input_sha256":bundle.fingerprint,
            "unit":"GWh/gas day","from":str(series.index[0].date()),"to":str(series.index[-1].date()),
            "observations":int(series.notna().sum()),"candidate_models":list(MODELS),
            "scored_models":{m:asdict(s) for m,s in scores.items()},
            "unscored_models":[m for m in MODELS if m not in scores],
            "selected":selected.model,"policy":validation,"benchmark_passed":evaluated,
            "horizon_evidence":horizon_evidence,
            "prospective_verified":False,"operational_certification":False,
            "jarvis":{"status":"blocked","reason":BLOCKER}}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sha",required=True)
    parser.add_argument("--snapshot",type=Path)
    parser.add_argument("--captured-at")
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    if args.snapshot:
        if not args.captured_at:parser.error("--captured-at required for operator export")
        snapshot,digest=read_snapshot(args.snapshot)
        report=audit_snapshot(snapshot,args.sha,stamp(args.captured_at),datetime.now(timezone.utc))
        report["snapshot_sha256"]=digest
    else:
        if args.captured_at:parser.error("--captured-at requires --snapshot")
        report=benchmark(args.sha)
    with args.output.open("x",encoding="utf-8") as f:
        json.dump(report,f,indent=2,allow_nan=False)
        f.write("\n")
    print("P4.9:",report["scope"])
    return int(not report["benchmark_passed"]) if not args.snapshot else 0


if __name__=="__main__":
    raise SystemExit(main())
