from datetime import datetime,timezone
from copy import deepcopy
from scripts.p5_acceptance import evaluate

SHA="a"*40
NOW=datetime(2026,11,29,12,tzinfo=timezone.utc)
RELEASE={"tested_commit":SHA,"scope":"offline_ci_only","offline_passed":True,
         "gates":dict.fromkeys(("commit_identity","dependency_compatibility","assistant_fixture","pytest","structural_readiness"),True),
         "pytest":{"passed":1428,"failures":0,"errors":0}}
SECURITY={"checkout_sha":SHA,"status":"passed","coverage_complete":True,"resolved_packages":64,"audited_packages":64,
          "advisories":0,"findings":[],"scan_exit_code":0,"checked_at":NOW.isoformat()}
BACKTEST={"tested_commit":SHA,"scope":"retrospective_revised_public_archive","benchmark_passed":True}
DOCS={"release":RELEASE,"security":SECURITY,"backtest":BACKTEST}

def test_offline_pass_never_certifies_live():
    r=evaluate(SHA,DOCS,NOW)
    assert r["engineering_passed"] and not r["operational_certification"]
    assert r["live_acceptance"]=="not_certified" and r["jarvis"]["status"]=="blocked"
    assert r["gates"]["snapshot_pair"]["status"]=="not_evidenced"

def test_other_commit_and_partial_scan_fail():
    for changes in ({"checkout_sha":"b"*40},{"audited_packages":63},{"advisories":1},{"checked_at":"2026-11-01T00:00:00+00:00"}):
        r=evaluate(SHA,{**DOCS,"security":{**SECURITY,**changes}},NOW)
        assert not r["engineering_passed"]

def test_mixed_snapshot_is_invalid():
    s={"snapshot_id":"c"*64,"captured_at":NOW.isoformat(),"snapshot_scope":"live_cache","gas_day":"2026-11-28","source_coverage":{"valid":7,"expected":9}}
    q={**s,"snapshot_id":"d"*64}
    r=evaluate(SHA,{**DOCS,"status":s,"quality":q},NOW)
    assert r["gates"]["snapshot_pair"]["status"]=="invalid_evidence"
    assert r["gates"]["balance"]["status"]=="not_evidenced"

def test_inconsistent_quality_is_invalid():
    s={"snapshot_id":"c"*64,"captured_at":NOW.isoformat(),"snapshot_scope":"live_cache","gas_day":"2026-11-28","source_coverage":{"valid":7,"expected":9},"attention":[{"category":"quality","id":"a"}]}
    r=evaluate(SHA,{**DOCS,"status":s,"quality":{**s,"evidence":[]}},NOW)
    assert r["gates"]["snapshot_pair"]["status"]=="invalid_evidence"

def test_cached_ai_not_live_and_failed_ai_not_accepted():
    accepted={"provider":"Groq","outcome":"cache","sent":False,"http_status":None}
    a={"finished_at":NOW.isoformat(),"validated_at":NOW.isoformat(),"mode":"LLM-assisted","interpretation":"fixture","assumptions":{"ai_provider_trace_v1":{"accepted":accepted,"attempts":[accepted]}}}
    assert evaluate(SHA,{"ai":a},NOW)["gates"]["ai"]["status"]=="review"
    accepted.update(outcome="response",sent=True,http_status=200)
    assert evaluate(SHA,{"ai":a},NOW)["gates"]["ai"]["status"]=="passed"
    a["mode"]="Deterministic fallback"
    assert evaluate(SHA,{"ai":a},NOW)["gates"]["ai"]["status"]=="review"

def test_no_forecast_sample_never_passes():
    from gasops_app.forecast_ledger import HORIZONS
    rows=[{"series":s,"horizon":h,"vintage":"first","n":0} for s,g in (("SRG","daily"),("IT","monthly")) for h in HORIZONS[g]]
    assert evaluate(SHA,{"forecast":{"as_of":NOW.isoformat(),"scores":rows}},NOW)["gates"]["forecast"]["status"]=="review"
