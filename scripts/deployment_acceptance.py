"""Validate one matched deployment evidence export without provider calls."""
import argparse
from datetime import date,datetime,timedelta,timezone
import json
from pathlib import Path
from .p7_source_acceptance import audit_bundle,require,stamp
from .p4_acceptance import read_snapshot
from gasops_app.operational_snapshot import digest
from gasops_app.italian_network import load_network_assets,verified_bindings


def audit(payload,now):
    require(type(payload.get("version")) is int and payload["version"]==1,"Unknown deployment schema")
    require(payload.get("capture_digest")==digest({k:v for k,v in payload.items() if k!="capture_digest"}),"Capture digest mismatch")
    require(payload.get("operational_certification") is False,"Unsupported certification")
    result=audit_bundle(payload["acceptance"],now)
    day=date.fromisoformat(result["gas_day"])
    at=stamp(result["captured_at"])
    cache=payload["cache_audit"]
    require(stamp(cache["checked_at"])==at and cache["last"]==str(day),"Cache audit capture mismatch")
    for artifact in (cache,payload["piombino"]):
        if "snapshot_id" in artifact:
            snapshot=payload["acceptance"]["snapshot"]
            require(all(artifact.get(k)==snapshot[k] for k in ("snapshot_id","captured_at","snapshot_scope")),
                    "Artifact snapshot mismatch")
    first=date.fromisoformat(cache["first"])
    require(day-timedelta(days=13)<=first<=day,"Unexpected cache audit horizon")
    expected={str(first+timedelta(days=i)) for i in range((day-first).days+1)}
    bindings={b.point_direction for b in verified_bindings(load_network_assets())}
    rows=cache["points"]
    require(len(rows)==len(bindings) and {r["point_direction"] for r in rows}==bindings,"Point scope mismatch")
    projected=journal_gap=0
    for r in rows:
        def days(key):
            values=r[key]
            require(isinstance(values,list) and len(values)==len(set(values)) and set(values)<=expected,"Invalid day coverage")
            return set(values)
        observed=days("projected_days")
        recorded=days("journal_observed_days")
        require(r["expected_days"]==len(expected)
                and days("missing_projected_days")==expected-observed
                and days("journal_observed_not_projected")==recorded-observed,"Inconsistent point coverage")
        projected+=len(observed)
        journal_gap+=len(recorded-observed)
    total=len(expected)*len(bindings)
    require(cache["expected"]==total and cache["projected"]==projected
            and cache["journal_observed_not_projected"]==journal_gap,"Inconsistent total coverage")
    p=payload["piombino"]
    q=p["quantities"]
    if q is not None:
        require(q["gas_day"]==str(day) and stamp(q["acquired"])<=at
                and q["event_coverage_certified"] is False and q["outage_certified"] is False,"Invalid Piombino evidence")
        require(q["numeric_records"]==sum(r["state"]=="numeric" and r["value_gwh_d"] is not None for r in q["records"]),"Invalid quantity count")
    result["entsog_cache"]={"projected":projected,"expected":total,
                           "full_14_day_numeric_grid":len(expected)==14 and projected==total,
                           "journal_observed_not_projected":journal_gap}
    result["piombino"]={"response_available":q is not None,"numeric_records":q["numeric_records"] if q else None,
                        "event_http_status":(p["event_attempt"] or {}).get("http_status"),
                        "event_coverage_certified":False}
    result["inventory_gaps"]={r["source"]:r.get("coverage_gaps")
        for r in payload["acceptance"]["snapshot"]["source_health"] if r["source"] in ("GIE · AGSI+","GIE · ALSI")}
    result["capture_integrity_passed"]=True
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    payload,sha=read_snapshot(args.bundle)
    report=audit(payload,datetime.now(timezone.utc))
    report["input_sha256"]=sha
    with args.output.open("x",encoding="utf-8") as file:
        json.dump(report,file,indent=2,ensure_ascii=False,allow_nan=False)
    print("Capture integrity passed; provider authenticity and operational certification not established.")


if __name__=="__main__":
    main()
