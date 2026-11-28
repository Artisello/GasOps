"""Produce a safe, commit-bound offline acceptance summary from CI evidence.

No network, secrets, raw test output, provider data or production certification.
"""
import argparse
import json
from pathlib import Path
import re
import xml.etree.ElementTree as ET

REQUIRED_READINESS={
    "jrc_public_archive","mase_historical_extract","acer_lng_extract",
    "acer_baf_editions","terna_annual_extract","italian_network_public_assets",
    "throwaway_sqlite_backup_restore","monitor_isolation_and_report",
}
EXTERNAL=("deployed_browser_and_session_isolation","authorized_live_provider_coverage",
          "live_inference_accuracy_and_latency","dependency_advisory_audit",
          "deployed_access_and_storage_policies","production_backup_restore",
          "independent_operational_acceptance")


def read_json(path):
    try:
        value=json.loads(Path(path).read_text(encoding="utf-8"))
        return value if isinstance(value,dict) else {}
    except (OSError,ValueError,TypeError):
        return {}


def pytest_counts(path):
    try:
        root=ET.parse(path).getroot()
        suites=[root] if root.tag=="testsuite" else list(root.findall("testsuite"))
        keys=("tests","failures","errors","skipped")
        counts={key:sum(int(s.attrib[key]) for s in suites) for key in keys}
        if not suites or any(v<0 for v in counts.values()):return None
        counts["passed"]=counts["tests"]-sum(counts[k] for k in ("failures","errors","skipped"))
        return counts if counts["passed"]>=0 else None
    except (OSError,ET.ParseError,ValueError,KeyError):
        return None


def acceptance(sha, outcomes, pytest_path, assistant_path, readiness_path):
    p=pytest_counts(pytest_path)
    a=read_json(assistant_path)
    r=read_json(readiness_path)
    cases=a.get("cases")
    checks=r.get("checks")
    def all_passed(items,key,minimum):
        return (isinstance(items,list) and len(items)>=minimum
                and all(isinstance(x,dict) and isinstance(x.get(key),str)
                        and x.get("passed") is True for x in items)
                and len({x[key] for x in items})==len(items))
    assistant_ok=(a.get("mode")=="offline_fixture" and all_passed(cases,"id",20)
                  and a.get("passed")==a.get("total")==len(cases) and a.get("failed")==0)
    readiness_ok=(r.get("passed") is True and all_passed(checks,"check",len(REQUIRED_READINESS))
                  and REQUIRED_READINESS<={x["check"] for x in checks})
    valid_sha=isinstance(sha,str) and re.fullmatch(r"[a-f0-9]{40}",sha) is not None
    def gate(key,valid=True):
        return outcomes.get(key)=="success" and bool(valid)
    gates={"commit_identity":valid_sha,"dependency_compatibility":gate("pip"),
           "assistant_fixture":gate("assistant",assistant_ok),
           "pytest":gate("pytest",p is not None and p["passed"]>0 and p["failures"]==p["errors"]==0),
           "structural_readiness":gate("readiness",readiness_ok)}
    return {"schema_version":1,"tested_commit":sha if valid_sha else None,
            "scope":"offline_ci_only","offline_passed":all(gates.values()),
            "gates":gates,"pytest":p,
            "assistant":{"passed":len(cases),"total":len(cases)} if assistant_ok else None,
            "structural":{"passed":len(checks),"total":len(checks)} if readiness_ok else None,
            "external_checks":{k:"not_verified" for k in EXTERNAL},
            "operational_certification":False}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sha",required=True)
    for name in ("pip","assistant","pytest","readiness"):
        parser.add_argument("--"+name,required=True)
    parser.add_argument("--pytest-file",default="pytest-results.xml")
    parser.add_argument("--assistant-file",default="assistant-evaluation.json")
    parser.add_argument("--readiness-file",default="readiness.json")
    parser.add_argument("--output",default="release-acceptance.json")
    args=parser.parse_args()
    report=acceptance(args.sha,{k:getattr(args,k) for k in ("pip","assistant","pytest","readiness")},
                      args.pytest_file,args.assistant_file,args.readiness_file)
    Path(args.output).write_text(json.dumps(report,indent=2,allow_nan=False)+"\n",encoding="utf-8")
    print("Offline release acceptance:", "PASS" if report["offline_passed"] else "FAIL")
    return int(not report["offline_passed"])


if __name__=="__main__":
    raise SystemExit(main())
