import pytest
from scripts.security_acceptance import evaluate

RESOLVED=[{"name":"Example_Package","version":"1.0"},{"name":"pip","version":"2.0"}]
CLEAN={"dependencies":[{"name":"example-package","version":"1.0","vulns":[]},
                       {"name":"pip","version":"2.0","vulns":[]}]}

def test_clean_exact_inventory():
    r=evaluate(RESOLVED,CLEAN,0)
    assert r["status"]=="passed" and r["coverage_complete"] and r["audited_packages"]==2

def test_advisory_preserved_with_fix_versions():
    audit={"dependencies":[{**CLEAN["dependencies"][0],"vulns":[{"id":"GHSA-fixture","fix_versions":["1.1"]}]},CLEAN["dependencies"][1]]}
    r=evaluate(RESOLVED,audit,1)
    assert r["status"]=="vulnerabilities" and r["vulnerable_packages"]==1
    assert r["findings"][0]["fix_versions"]==["1.1"]
    assert evaluate(RESOLVED,audit,0)["status"]=="incomplete"

@pytest.mark.parametrize("audit,code",[
    (None,0),(CLEAN,1),(CLEAN,None),({"dependencies":[]},0),
    ({"dependencies":[CLEAN["dependencies"][0]]},0),
    ({"dependencies":[CLEAN["dependencies"][0],{"name":"pip","skip_reason":"unavailable"}]},0),
    ({"dependencies":[CLEAN["dependencies"][0],{**CLEAN["dependencies"][1],"version":"3.0"}]},0),
    ({"dependencies":[*CLEAN["dependencies"],CLEAN["dependencies"][0]]},0),
])
def test_partial_or_inconsistent_scan_never_passes(audit,code):
    assert evaluate(RESOLVED,audit,code)["status"]=="incomplete"


def test_duplicate_provider_advisory_is_counted_once_and_remains_blocking():
    row={**CLEAN["dependencies"][1],"vulns":[
        {"id":"PYSEC-fixture","fix_versions":["26.2"]},
        {"id":"PYSEC-fixture","fix_versions":["26.2.0"]},
        {"id":"PYSEC-other","fix_versions":["26.1"]}]}
    audit={"dependencies":[CLEAN["dependencies"][0],row]}
    result=evaluate(RESOLVED,audit,1)
    assert result["status"]=="vulnerabilities"
    assert result["coverage_complete"] and result["audited_packages"]==2
    assert result["raw_advisory_count"]==3 and result["advisories"]==2
    assert result["vulnerable_packages"]==1
    assert next(f for f in result["findings"] if f["id"]=="PYSEC-fixture")["fix_versions"]==["26.2","26.2.0"]
    assert evaluate(RESOLVED,audit,0)["status"]=="incomplete"


def test_skipped_duplicate_package_does_not_hide_incomplete_scan():
    audit={"dependencies":[*CLEAN["dependencies"],{"name":"pip","skip_reason":"unavailable"}]}
    assert evaluate(RESOLVED,audit,0)["status"]=="incomplete"
