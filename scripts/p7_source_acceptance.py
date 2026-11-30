"""P7.2.10: offline paired operator-export audit, never live certification."""
import argparse
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import re
from .p4_acceptance import BALANCE_IDS,counts,read_snapshot,stamp,identity
from gasops_app.system_status import Measure, Coverage, BalanceComponent
from gasops_app.measure_qualification import classify
from gasops_app.unit_period import REPORT_UNITS
from gasops_app.physical_balance import diagnostics
from gasops_app.missing_evidence import build as missing_evidence
from gasops_app.source_health import CORE_SOURCES,core_source_review
from types import SimpleNamespace

STATES={"normal","watch","high","unknown"}
REV_STATES={"conflict","missing","value_changed","status_changed","new","republished","unknown","unchanged"}
BASES={"Nomination","Renomination"}
SOURCES=CORE_SOURCES


def require(ok, message):
    if not ok:raise ValueError(message)


def numeric(value):
    try:v=Decimal(str(value))
    except (InvalidOperation,ValueError,TypeError):raise ValueError("Invalid measurement") from None
    require(v.is_finite(),"Nonfinite measurement")
    return v


def unique(rows,keys):
    require(isinstance(rows,list),"Rows required")
    require(len({tuple(r[k] for k in keys) for r in rows})==len(rows),"Duplicate row identity")


def state_counts(rows,declared,allowed):
    require(set(declared)==allowed and all(type(n) is int and n>=0 for n in declared.values()),"Invalid state counts")
    actual=Counter(r["state"] for r in rows)
    require(set(actual)<=allowed and all(actual[k]==v for k,v in declared.items()),"State count mismatch")


def decode_measure(m):
    """Decode only normalized export fields; no provider data access."""
    try:
        c=counts(m["coverage"])
        return Measure(numeric(m["value"]) if m["value"] is not None else None,
            m["unit"],date.fromisoformat(m["gas_day"]),m["source_id"],m["source"],
            stamp(m["observed_at"]) if m["observed_at"] is not None else None,
            stamp(m["retrieved_at"]) if m["retrieved_at"] is not None else None,
            m["status"],m["freshness"],Coverage(c["valid"],c["expected"]),m["scope"],
            tuple(m["warnings"]),tuple(m["evidence_ids"]))
    except (KeyError,TypeError,AttributeError,ValueError) as error:
        raise ValueError("Invalid normalized measure") from error


def qualified_contract(s,day,at):
    """Versioned checks; consistency with exported evidence, not authenticity."""
    target=date.fromisoformat(day)
    components=[BalanceComponent(r["id"],r["label"],r["side"],decode_measure(r["measure"]))
                for r in s["components"]]
    require(diagnostics(components,target,now=at)==s["balance_diagnostics"],
            "Versioned balance diagnostics mismatch")
    keys={"entry":"entry_flow_observed","lng":"lng_sendout","storage":"storage_level","demand":"demand_actual"}
    expected={key:classify(decode_measure(s[field]),target,at,REPORT_UNITS[key]) for key,field in keys.items()}
    require(s.get("indicator_qualifications")==expected,"Indicator qualification mismatch")
    require(isinstance(s.get("snapshot_policy_id"),str) and
            re.fullmatch(r"[a-f0-9]{64}",s["snapshot_policy_id"]),"Policy identity missing")
    cross=s.get("cross_source_reconciliation") or {}
    require(cross.get("gas_day")==day and stamp(cross["as_of"])==at
            and cross.get("national_balance_reconciled") is False,"Cross-source capture or scope mismatch")
    rows=cross["rows"]
    unique(rows,("id",))
    require({r["id"] for r in rows}=={"lng","withdrawal","injection"},"Cross-source candidate scope mismatch")
    require(all(r["state"]=="not_comparable" and r["delta"] is None and r["reasons"] for r in rows)
            and cross["counts"]=={"agreement":0,"discrepancy":0,"not_comparable":3},
            "Unsupported cross-source comparison")
    status=SimpleNamespace(gas_day=target,early_warning=s["early_warning"],
            programmed_actual=s["programmed_actual"],revision_reconciliation=s["revision_reconciliation"])
    require(s["operational_priorities"].get("missing_evidence")==missing_evidence(status),
            "Missing-evidence triage mismatch")


def audit(s,p,now):
    """Validate internal consistency of a live-cache export pair at original capture."""
    require(now.utcoffset() is not None,"Timezone required")
    at=stamp(s["captured_at"]); day=s["gas_day"]
    date.fromisoformat(day)
    require(at<=now and day<=s["last_completed_gas_day"],"Future capture or open gas day")
    sid=s["snapshot_id"]
    require(isinstance(sid,str) and re.fullmatch(r"[a-f0-9]{64}",sid),"Snapshot ID required")
    require(s["snapshot_scope"]==p["snapshot_scope"]=="live_cache" and p["snapshot_id"]==sid
            and p["gas_day"]==day and stamp(p["as_of"])==at,"Unmatched export pair")
    embedded={k:v for k,v in p.items() if k not in ("snapshot_id","snapshot_scope")}
    require(embedded==s["operational_priorities"],"Priority contents differ")
    unique(p["rows"],("id",))
    refs=[r["ref"] for g in p["rows"] for r in g["signals"]]
    require(p["groups"]==len(p["rows"]) and p["signals"]==len(refs)
            and all(g["signal_count"]==len(g["signals"]) for g in p["rows"]),"Priority count mismatch")
    schema=s.get("qualification_schema")
    require(schema is None or type(schema) is int and schema==1,"Unknown qualification schema")
    if schema==1:qualified_contract(s,day,at)
    balance=counts(s["source_coverage"]); events=counts(s["event_coverage"])
    diag=s["balance_diagnostics"]; components=s["components"]; rows=diag["components"]
    unique(components,("id",));unique(rows,("id",))
    require({r["id"] for r in rows}=={r["id"] for r in components}==BALANCE_IDS,"Balance scope mismatch")
    by_id={r["id"]:r["measure"] for r in components};actual=Counter()
    for r in rows:
        m=by_id[r["id"]];c=counts(m["coverage"])
        require(m["gas_day"]==day and r["gas_day"]==day,"Wrong component day")
        if m["retrieved_at"]:require(stamp(m["retrieved_at"])<=at,"Future component acquisition")
        if m["value"] is not None:numeric(m["value"])
        qualified=(m["value"] is not None and m["status"] in ("observed","historical")
                   and m["freshness"]=="fresh" and c["expected"]>0 and c["valid"]==c["expected"])
        expected=r["state"] if schema==1 else "missing" if m["value"] is None else "qualified" if qualified else "review"
        require(r["state"]==expected,"Balance qualification mismatch")
        actual[expected]+=1
    available=actual["qualified"]+actual["review"]
    require(balance=={"valid":available,"expected":9}
            and diag["available"]==available and diag["qualified"]==actual["qualified"]
            and diag["expected"]==9 and diag["review"]==actual["review"] and diag["missing"]==actual["missing"],"Balance counts mismatch")
    require(s["reconcilable"] is False,"Unsupported physical reconciliation")
    ev=s["event_monitoring"]
    require(events=={"valid":ev["entsog_complete"],"expected":ev["entsog_expected"]},"Event count mismatch")
    require(ev["active_event_count"] is None,"Unsupported total active event count")
    for section in ("early_warning","programmed_actual","revision_reconciliation","storage_intelligence"):
        d=s[section]
        require(d["gas_day"]==day and stamp(d["as_of"])==at,"Mixed section capture")
    ew=s["early_warning"];unique(ew["rows"],("id",));state_counts(ew["rows"],ew["counts"],STATES)
    require(len(ew["rows"])==7 and all(r["gas_day"]==day and
            ((r["score"] is None)==(r["state"]=="unknown")) for r in ew["rows"]),"Screening score mismatch")
    prog=s["programmed_actual"];unique(prog["rows"],("point_direction","basis"))
    require(set(prog["counts"])==BASES and {r["basis"] for r in prog["rows"]}==BASES,"Program scope mismatch")
    preliminary={};qualified_pairs=0
    for basis in sorted(BASES):
        subset=[r for r in prog["rows"] if r["basis"]==basis]
        require(len(subset)==prog["point_directions"],"Program row count mismatch")
        state_counts(subset,prog["counts"][basis],STATES)
        preliminary[basis]=sum((r.get("preliminary") or {}).get("available") is True for r in subset)
        for r in subset:
            if r["state"]!="unknown":require(r["delta_pct"] is not None,"Qualified comparison lacks percentage")
            if r["delta_gwh_d"] is not None:
                require(numeric(r["actual"])-numeric(r["programmed"])==numeric(r["delta_gwh_d"]),"Program delta mismatch")
                qualified_pairs+=1
            q=r.get("preliminary") or {}
            if q.get("available") is True:
                require(r["state"]=="unknown" and r["delta_gwh_d"] is None and bool(q["flags"]),"Preliminary promoted")
                require(numeric(q["actual"])-numeric(q["programmed"])==numeric(q["delta_gwh_d"]),"Preliminary delta mismatch")
    if "preliminary_counts" in prog:require(prog["preliminary_counts"]==preliminary,"Preliminary counts mismatch")
    require(prog["commercial_imbalance"] is None,"Unsupported commercial imbalance")
    rev=s["revision_reconciliation"];unique(rev["rows"],("point_direction","indicator"))
    require(len(rev["rows"])==3*rev["point_directions"],"Revision row count mismatch")
    state_counts(rev["rows"],rev["counts"],REV_STATES)
    require(rev["compared"]==sum(v for k,v in rev["counts"].items() if k not in ("unknown","conflict"))
            and rev["complete_revision_history"] is False,"Revision count or scope mismatch")
    storage=s["storage_intelligence"]
    require(storage["linepack"]["physical_delta_gwh"] is None,"Unsupported physical linepack")
    health={}
    for name in SOURCES:
        matches=[r for r in s["source_health"] if r["source"]==name]
        require(len(matches)<=1,"Duplicate source summary")
        if matches:
            r=matches[0]
            if r.get("acquired"):require(stamp(r["acquired"])<=at,"Future source acquisition")
            health[name]=counts(r)
        else:health[name]=None
    markers={"preliminary_v2":prog["version"]==2 and "preliminary_counts" in prog,
             "event_target":ev.get("entsog_target_day")==day and ev.get("iip_historical_coverage_certified") is False,
             "indicator_scope":all("indicator_scope_blockers" in r for r in prog["rows"]),
             "revision_history":"persistent_history" in rev,
             "page_provenance":all("covering_copy_diagnostics" in r and
                    all("page_manifest" in c and "completed_at" in c for c in r["covering_copy_diagnostics"]) for r in prog["rows"])}
    return {"gas_day":day,"captured_at":at.isoformat(),"snapshot_id":sid,
            "latest_closed_day":day==s["last_completed_gas_day"],"recent_capture":now-at<=timedelta(hours=24),
            "balance":{"available":available,"qualified":actual["qualified"],"expected":9},
            "events":{**events,"attempted":ev["entsog_attempted"],"iip_window_covers_day":ev["iip_window_covers_gas_day"]},
            "screening":{"evaluated":len(ew["rows"])-ew["counts"]["unknown"],"expected":len(ew["rows"])},
            "programmed_actual":{"qualified_deltas":qualified_pairs,"preliminary":preliminary if markers["preliminary_v2"] else None,
                                 "expected":len(prog["rows"])},
            "revision":{"compared":rev["compared"],"expected":len(rev["rows"]),
                        "persistent_copies":rev.get("persistent_history",{}).get("copies")},
            "storage":{"net_days_qualified":storage["net_days_qualified"],"net_days_expected":storage["net_days_expected"]},
            "sources":health,"core_source_review":core_source_review(s["source_health"],at),"feature_markers":markers,"all_selected_markers_present":all(markers.values()),
            "qualification_schema":schema,"current_qualification_contract_checked":schema==1,
            "pair_integrity_passed":True,"independent_live_verification":False,
            "operational_certification":False}


def audit_bundle(bundle,now):
    require(isinstance(bundle,dict) and type(bundle.get("version")) is int and bundle["version"]==1,
            "Unsupported matched bundle version")
    require(set(bundle)=={"version","snapshot","priorities"},"Unexpected bundle scope")
    require(isinstance(bundle["snapshot"],dict) and isinstance(bundle["priorities"],dict),
            "Invalid matched bundle")
    return audit(bundle["snapshot"],bundle["priorities"],now)


def compare(before,after):
    """Only same-day coverage comparison; no causal claim or pooled different dates."""
    require(before["gas_day"]==after["gas_day"] and stamp(before["captured_at"])<stamp(after["captured_at"]),
            "Comparison requires same gas day and later capture")
    result={}
    for section,key in (("balance","qualified"),("events","valid"),("screening","evaluated"),
                        ("programmed_actual","qualified_deltas"),("revision","compared")):
        a,b=before[section],after[section]
        require(a["expected"]==b["expected"],"Coverage denominator changed")
        same_rules=before.get("qualification_schema")==after.get("qualification_schema")
        result[section]={"before":a[key],"after":b[key],"expected":a["expected"],
                         "delta":None if section=="balance" and not same_rules else b[key]-a[key]}
        if section=="balance" and not same_rules:result[section]["reason"]="qualification_schema_changed"
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sha",required=True,help="Exact evaluator commit, not deployed-build attestation")
    parser.add_argument("--snapshot",type=Path)
    parser.add_argument("--priorities",type=Path)
    parser.add_argument("--bundle",type=Path,help="Single matched capture exported by the application")
    parser.add_argument("--baseline-snapshot",type=Path)
    parser.add_argument("--baseline-priorities",type=Path)
    parser.add_argument("--output",type=Path,required=True)
    a=parser.parse_args();identity(a.sha)
    require(bool(a.baseline_snapshot)==bool(a.baseline_priorities),"Supply both baseline files")
    require((bool(a.bundle) and not a.snapshot and not a.priorities) or
            (not a.bundle and bool(a.snapshot) and bool(a.priorities)),
            "Supply either one bundle or both snapshot and priorities")
    now=datetime.now(timezone.utc)
    def pair(s_path,p_path):
        s,sd=read_snapshot(s_path);p,pd=read_snapshot(p_path)
        return {**audit(s,p,now),"snapshot_sha256":sd,"priorities_sha256":pd}
    if a.bundle:
        bundle,bd=read_snapshot(a.bundle)
        current={**audit_bundle(bundle,now),"bundle_sha256":bd}
    else:current=pair(a.snapshot,a.priorities)
    report={"version":1,"evaluator_commit":a.sha,"scope":"operator_export_review_only",
            "current":current,"operational_certification":False,
            "limitation":"Matched export integrity and reported coverage only; no provider authenticity, deployed SHA or live acceptance attested."}
    if a.baseline_snapshot:
        report["baseline"]=pair(a.baseline_snapshot,a.baseline_priorities)
        report["same_day_comparison"]=compare(report["baseline"],report["current"])
    with a.output.open("x",encoding="utf-8") as out:
        json.dump(report,out,indent=2,ensure_ascii=False,allow_nan=False);out.write("\n")
    print("P7: pair integrity passed; operational certification not established")
    return 0


if __name__=="__main__":raise SystemExit(main())
