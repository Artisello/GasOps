"""Commit-bound dependency evidence; missing or partial scans fail closed."""
import argparse
from datetime import datetime,timezone
from hashlib import sha256
import json
from pathlib import Path
import re


def canonical(name):
    if not isinstance(name,str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*",name):
        raise ValueError("Invalid package name")
    return re.sub(r"[-_.]+","-",name).lower()


def inventory(rows):
    if not isinstance(rows,list) or not rows:
        raise ValueError("Missing inventory")
    out={}
    for row in rows:
        name=canonical(row["name"])
        version=row["version"]
        if not isinstance(version,str) or not version or name in out:
            raise ValueError("Invalid or duplicate package")
        out[name]=version
    return out


def evaluate(resolved,audit,exit_code):
    result={"status":"incomplete","resolved_packages":0,"audited_packages":0,
            "vulnerable_packages":0,"advisories":0,"raw_advisory_count":0,"findings":[],"coverage_complete":False}
    try:
        expected=inventory(resolved)
        result["resolved_packages"]=len(expected)
        dependencies=audit["dependencies"]
        if not isinstance(dependencies,list):raise ValueError("Invalid dependencies")
        checked={}
        findings=[]
        raw_count=0
        skipped=False
        seen=set()
        for row in dependencies:
            name=canonical(row["name"])
            if name in seen:raise ValueError("Duplicate audit package")
            seen.add(name)
            if "skip_reason" in row:
                skipped=True
                continue
            version=row["version"]
            if not isinstance(version,str) or not version:raise ValueError("Invalid audit inventory")
            vulns=row["vulns"]
            if not isinstance(vulns,list):raise ValueError("Invalid advisory list")
            checked[name]=version
            ids={}
            for v in vulns:
                identifier=v["id"]
                fixes=v["fix_versions"]
                if not isinstance(identifier,str) or not identifier or not isinstance(fixes,list) or not all(isinstance(x,str) for x in fixes):
                    raise ValueError("Invalid advisory")
                raw_count+=1
                ids.setdefault(identifier,set()).update(fixes)
            findings.extend({"package":name,"version":version,"id":identifier,"fix_versions":sorted(fixes)}
                            for identifier,fixes in sorted(ids.items()))
        result.update(audited_packages=len(checked),vulnerable_packages=len({v["package"] for v in findings}),
                      advisories=len(findings),raw_advisory_count=raw_count,findings=findings)
        if skipped or checked!=expected:return result
        result["coverage_complete"]=True
        if exit_code==0 and not findings:result["status"]="passed"
        elif exit_code==1 and findings:result["status"]="vulnerabilities"
    except (ValueError,TypeError,KeyError,AttributeError):
        pass
    return result


def read_json(path):
    try:return json.loads(path.read_text())
    except (OSError,ValueError):return None


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sha",required=True)
    args=parser.parse_args()
    if not re.fullmatch(r"[a-f0-9]{40}",args.sha):parser.error("Invalid checkout SHA")
    resolved=Path("security-resolved.json")
    audit=Path("dependency-audit.json")
    try:code=int(Path("security-scan-exit.txt").read_text().strip())
    except (OSError,ValueError):code=None
    evidence=evaluate(read_json(resolved),read_json(audit),code)
    evidence.update(schema_version=1,checkout_sha=args.sha,checked_at=datetime.now(timezone.utc).isoformat(),
                    auditor="pip-audit 2.10.1",scan_exit_code=code,
                    inventory_sha256=sha256(resolved.read_bytes()).hexdigest() if resolved.is_file() else None,
                    audit_sha256=sha256(audit.read_bytes()).hexdigest() if audit.is_file() else None,
                    operational_certification=False)
    Path("security-acceptance.json").write_text(json.dumps(evidence,indent=2)+"\n")
    print(json.dumps({k:v for k,v in evidence.items() if k!="findings"},indent=2))
    return 0 if evidence["status"]=="passed" else 1


if __name__=="__main__":
    raise SystemExit(main())
