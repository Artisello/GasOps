from pathlib import Path
import json

import pytest

from scripts.release_acceptance import acceptance,REQUIRED_READINESS

SHA="a"*40


@pytest.fixture
def inputs(tmp_path):
    p=tmp_path/"pytest.xml"
    a=tmp_path/"assistant.json"
    r=tmp_path/"readiness.json"
    p.write_text('<testsuites><testsuite tests="4" failures="0" errors="0" skipped="1"/></testsuites>')
    a.write_text(json.dumps({"mode":"offline_fixture","passed":20,"total":20,"failed":0,
                            "cases":[{"id":str(i),"passed":True,"private":"never copy"} for i in range(20)]}))
    r.write_text(json.dumps({"passed":True,"checks":[{"check":c,"passed":True} for c in sorted(REQUIRED_READINESS)]}))
    return p,a,r


def test_release_acceptance_separates_offline_from_production(inputs):
    report=acceptance(SHA,dict.fromkeys(("pip","assistant","pytest","readiness"),"success"),*inputs)
    assert report["offline_passed"] and report["tested_commit"]==SHA
    assert report["pytest"]["passed"]==3 and report["pytest"]["skipped"]==1
    assert report["assistant"]=={"passed":20,"total":20}
    assert report["structural"]=={"passed":8,"total":8}
    assert not report["operational_certification"]
    assert set(report["external_checks"].values())=={"not_verified"}
    assert "never copy" not in json.dumps(report)


@pytest.mark.parametrize("defect",["missing_xml","failed_test","all_skipped","live_assistant",
    "short_benchmark","duplicate_case","missing_readiness","failed_step","invalid_sha","malformed_json"])
def test_acceptance_fails_closed(inputs,defect):
    p,a,r=inputs
    sha=SHA
    outcomes=dict.fromkeys(("pip","assistant","pytest","readiness"),"success")
    if defect=="missing_xml":p.unlink()
    elif defect=="failed_test":p.write_text('<testsuite tests="4" failures="1" errors="0" skipped="0"/>')
    elif defect=="all_skipped":p.write_text('<testsuite tests="4" failures="0" errors="0" skipped="4"/>')
    elif defect=="live_assistant":
        data=json.loads(a.read_text());data["mode"]="live_inference_fixture_data";a.write_text(json.dumps(data))
    elif defect=="short_benchmark":
        data=json.loads(a.read_text());data["cases"].pop();data.update(passed=19,total=19);a.write_text(json.dumps(data))
    elif defect=="duplicate_case":
        data=json.loads(a.read_text());data["cases"][1]["id"]=data["cases"][0]["id"];a.write_text(json.dumps(data))
    elif defect=="missing_readiness":
        data=json.loads(r.read_text());data["checks"].pop();r.write_text(json.dumps(data))
    elif defect=="failed_step":outcomes["pytest"]="failure"
    elif defect=="invalid_sha":sha="main"
    elif defect=="malformed_json":a.write_text("invalid")
    result=acceptance(sha,outcomes,*inputs)
    assert not result["offline_passed"]
    assert not result["operational_certification"]
