from copy import deepcopy
from datetime import datetime,timezone
import json
import pytest
from scripts.p6_acceptance import assess,summarize,benchmark,RULES
from gasops_app.gas_calendar import closed_gas_day

SHA="a"*40
DIGEST="b"*64
NOW=datetime(2026,11,29,12,tzinfo=timezone.utc)
DAY=closed_gas_day(NOW).isoformat()

def fixture():
    states=dict(zip(sorted(RULES),("high","watch","normal","normal","unknown","unknown","watch")))
    labels=dict(zip(sorted(RULES),("review_required","no_review_required","review_required","no_review_required",
                                  "review_required","no_review_required","indeterminate")))
    s={"gas_day":DAY,"snapshot_scope":"live_cache","snapshot_id":"c"*64,"captured_at":NOW.isoformat(),
       "early_warning":{"rows":[{"id":k,"gas_day":DAY,"state":v,"score":None if v=="unknown" else "1"} for k,v in states.items()]},
       "source_coverage":{"valid":7,"expected":9},"balance_diagnostics":{"qualified":2,"expected":9},
       "event_coverage":{"valid":15,"expected":16}}
    r={"snapshot_id":s["snapshot_id"],"snapshot_sha256":DIGEST,"independent_labels":True,
       "label_basis":"revised_public_evidence","labels":labels,"pairs":[
       {"task":"briefing","order":"manual_first","same_evidence":True,"manual_correct":True,
        "igor_correct":True,"manual_seconds":180,"igor_seconds":60},
       {"task":"revision_review","order":"igor_first","same_evidence":True,"manual_correct":True,
        "igor_correct":False,"manual_seconds":120,"igor_seconds":10}]}
    return s,r

def test_independent_labels_abstentions_and_paired_correctness():
    s,r=fixture();result=summarize([assess(s,r,DIGEST)],SHA)
    c=result["screening"]["revised_public_evidence"]
    assert c["precision"]==.5 and c["recall_including_abstentions"]==pytest.approx(1/3)
    assert c["screening_coverage"]==pytest.approx(5/7) and c["label_coverage"]==pytest.approx(6/7)
    assert c["abstained_positive"]==c["abstained_negative"]==1
    assert result["paired_tasks"]["median_saved_seconds_both_correct"]==120
    assert result["paired_tasks"]["both_correct"]==1 and result["paired_tasks"]["igor_correct"]==1
    assert result["screening"]["contemporaneous_public_evidence"]["precision"] is None
    assert not result["operational_certification"]
    json.dumps(result,allow_nan=False)

@pytest.mark.parametrize("change",["digest","missing_label","independence","wrong_scope","duplicate_rule","bad_time","wrong_day"])
def test_invalid_review_rejected(change):
    s,r=fixture()
    if change=="digest":r["snapshot_sha256"]="x"
    elif change=="missing_label":r["labels"].pop(next(iter(RULES)))
    elif change=="independence":r["independent_labels"]=False
    elif change=="wrong_scope":s["snapshot_scope"]="bundled_archive"
    elif change=="duplicate_rule":s["early_warning"]["rows"].append(s["early_warning"]["rows"][0])
    elif change=="bad_time":r["pairs"][0]["igor_seconds"]=0
    elif change=="wrong_day":s["gas_day"]="2026-01-01"
    with pytest.raises(ValueError):assess(s,r,DIGEST)

def test_duplicate_day_and_empty_summary():
    s,r=fixture();a=assess(s,r,DIGEST)
    with pytest.raises(ValueError):summarize([a,a],SHA)
    report=summarize([],SHA)
    assert report["paired_tasks"]["median_saved_seconds_both_correct"] is None
    assert report["balance_qualified_coverage"] is None

def test_real_local_workflow_fixture():
    result=benchmark(SHA)
    assert result["passed"] and result["passed_count"]==result["total"]==11
    assert result["pilot_metrics"] is None and not result["operational_certification"]
