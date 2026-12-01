from datetime import date,datetime,timedelta,timezone
import json

import pandas as pd
import pytest

from gasops_app.agsi_flow_audit import audit,audit_window
from gasops_app.operational_sources import parse_agsi
from gasops_app.source_health import session_health

NOW=datetime(2026,11,28,21,tzinfo=timezone.utc)
DAY=date(2026,11,27)


@pytest.mark.parametrize("w,i,n,state,reverse",[
    (928.10,0.27,927.83,"consistent",False),
    (100.02,0.01,100.00,"consistent",False),
    (100.025,0.01,100.00,"consistent",False), # exact mathematical boundary
    (100.0251,0.01,100.00,"discrepancy",False),
    (100.03,0.01,100.00,"discrepancy",False),
    (100.04,0.01,100.00,"discrepancy",False),
    (100.05,0.01,100.00,"discrepancy",False),
    (100.06,0.01,100.00,"discrepancy",False),
    (100.07,0.01,100.00,"discrepancy",False),
    (7,8,-1,"consistent",False),
    (7,8,1,"discrepancy",True),
    (0,0,0,"consistent",False),
    (7,8,None,"net_missing",False),
    (None,8,-1,"gross_missing",False),
    (float("nan"),8,-1,"gross_missing",False),
])
def test_consistency(w,i,n,state,reverse):
    row=audit({"withdrawal_gwh_d":w,"injection_gwh_d":i,"net_withdrawal_gwh_d":n,"status":"C"})
    assert row["consistency"]==state and row["opposite_sign_matches"] is reverse
    if state=="gross_missing":assert row["calculated_net_gwh_d"] is None
    if state=="net_missing":assert row["residual_gwh_d"] is None
    json.dumps(row,allow_nan=False)


def test_no_data_does_not_become_zero():
    row=audit({"withdrawal_gwh_d":0,"injection_gwh_d":0,"net_withdrawal_gwh_d":0,"status":"N"})
    assert row["consistency"]=="no_data"
    assert row["withdrawal_gwh_d"] is None


def test_parse_keeps_provider_values_and_explicit_review():
    def item(day,w,i,n,status="C"):
        return {"code":"IT","gasDayStart":day.isoformat(),"status":status,"gasInStorage":"168.8964",
                "withdrawal":w,"injection":i,"netWithdrawal":n}
    result=parse_agsi(json.dumps({"last_page":1,"data":[
        item(DAY-timedelta(days=2),"100.02","0.01","100"),
        item(DAY-timedelta(days=1),"7","8",None),
        item(DAY,"928,10","0,27","-927,83"),
    ]}),NOW,scope="IT")
    frame=result["frame"]
    assert frame.consistency.tolist()==["consistent","net_missing","discrepancy"]
    assert frame.flow_review.tolist()==[False,False,True]
    assert frame.iloc[-1].net_withdrawal_gwh_d==-927.83
    assert frame.iloc[-1].calculated_net_gwh_d==927.83
    assert frame.iloc[-1].opposite_sign_matches
    source=next(r for r in session_health({"AGSI+_IT":{"result":result}},NOW) if r["source"]=="GIE · AGSI+")
    report=source["flow_consistency_audit"]
    assert report["expected"]==14 and report["checked"]==2
    assert report["counts"]=={"consistent":1,"discrepancy":1,"net_missing":1,"not_received":11}
    assert report["opposite_sign_candidates"]==1
    assert report["rows"][-1]["retrieved_at"]==NOW.isoformat()
    assert report["rows"][-1]["publication_status"]=="C"
    assert source["metric_coverage"]["withdrawal"]["confirmed"]==2
    json.dumps(report,allow_nan=False)


def test_window_rejects_future_vintage_conflicts_and_wrong_scope():
    old=DAY-timedelta(days=1)
    row={"gas_day":old,"status":"C","withdrawal_gwh_d":7,"injection_gwh_d":8,"net_withdrawal_gwh_d":-1}
    frame=pd.DataFrame([row,{**row,"net_withdrawal_gwh_d":1},{**row,"gas_day":DAY}])
    result={"scope":"IT","frame":frame,"acquired":NOW,"acquired_by_day":{DAY:NOW+timedelta(seconds=1)}}
    report=audit_window(result,[old,DAY],NOW)
    assert report["counts"]=={"conflicting_records":1,"invalid_vintage":1}
    assert report["checked"]==0 and all("withdrawal_gwh_d" not in x for x in report["rows"])
    assert audit_window({**result,"scope":"EU"},[old,DAY],NOW)["counts"]=={"not_received":2}


def test_raw_decimal_lexemes_comma_and_json_number_preserved():
    text='{"last_page":1,"data":[{"code":"IT","gasDayStart":"2026-11-27","status":"C","withdrawal":100.0200,"injection":"0,01","netWithdrawal":"100.00"}]}'
    result=parse_agsi(text,NOW,scope="IT")
    row=result["frame"].iloc[0]
    assert row["withdrawal_gwh_d_published_decimal"]=="100.0200"
    assert row["injection_gwh_d_published_decimal"]=="0.01"
    assert row["net_withdrawal_gwh_d_published_decimal"]=="100.00"
    assert row["precision_basis"]=="source_decimal"
    assert row["rounding_assessment"]=="compatible_with_final_nearest_rounding"
    assert row["residual_gwh_d"]==0.01 and not row["flow_review"]
    diag=audit_window(result,[DAY],NOW)
    assert diag["rows"][0]["precision_basis"]=="source_decimal"
    assert diag["tolerance_gwh_d"]==0.015
    json.dumps(diag,allow_nan=False)


def test_old_tolerance_band_is_visible_but_no_longer_qualified():
    text='{"last_page":1,"data":[{"code":"IT","gasDayStart":"2026-11-27","status":"C","withdrawal":"100.03","injection":"0.01","netWithdrawal":"100.00"}]}'
    result=parse_agsi(text,NOW,scope="IT")
    assert result["frame"].iloc[0]["flow_review"]
    diag=audit_window(result,[DAY],NOW)
    assert diag["legacy_pass_now_review"]==1
    assert diag["rows"][0]["rounding_assessment"]=="outside_final_nearest_rounding_bound"


def test_inconsistent_original_decimal_does_not_pass():
    row=audit({"withdrawal_gwh_d":100,"withdrawal_gwh_d_published_decimal":"101",
               "injection_gwh_d":1,"net_withdrawal_gwh_d":99,"status":"C"})
    assert row["consistency"]=="precision_conflict" and row["precision_basis"]=="conflict"


def test_legacy_normalized_precision_is_not_original_provenance():
    row=audit({"withdrawal_gwh_d":100,"injection_gwh_d":1,"net_withdrawal_gwh_d":99,"status":"C"})
    assert row["precision_basis"]=="normalized_decimal" and row["rounding_assessment"]=="exact"


@pytest.mark.parametrize("w,i,n,assessment,state",[
    ("688","103.76","584.3","compatible","discrepancy"),
    ("100.0","0.10","100.0","compatible","discrepancy"),
    ("100.0","0.11","100.0","outside_bound","discrepancy"),
    ("100.02","0.01","100.00","off_hypothesized_grid","consistent"),
    ("100.0","0.00","100.0","compatible","consistent"),
])
def test_conditional_mixed_grid_does_not_change_qualification(w,i,n,assessment,state):
    fields=("withdrawal_gwh_d","injection_gwh_d","net_withdrawal_gwh_d")
    row={"status":"C"}
    for key,value in zip(fields,(w,i,n),strict=True):
        row[key]=float(value)
        row[key+"_published_decimal"]=value
    result=audit(row)
    assert result["mixed_grid_assessment"]==assessment
    assert result["consistency"]==state
    assert result["tolerance_gwh_d"]==0.015
    assert result["mixed_grid_conditional_bound_gwh_d"]==0.105
    json.dumps(result,allow_nan=False)


def test_agsi_audit_exports_rounding_hypothesis_without_qualifying_discrepancy():
    raw=json.dumps({"last_page":1,"data":[{"code":"IT","gasDayStart":str(DAY),"status":"C",
        "withdrawal":"688","injection":"103.76","netWithdrawal":"584.3"}]})
    parsed=parse_agsi(raw,NOW,scope="IT")
    assert parsed["frame"].iloc[0]["flow_review"]
    report=audit_window(parsed,[DAY],NOW)
    row=report["rows"][0]
    assert row["residual_decimal_gwh_d"]=="-0.06"
    assert row["mixed_grid_assessment"]=="compatible"
    assert report["counts"]=={"discrepancy":1}
    profile=report["precision_profile"]
    assert profile["mixed_grid_hypothesis"]["discrepancies_compatible"]==1
    assert not profile["provider_rounding_verified"] and not profile["qualification_changed"]


def test_legacy_or_conflicting_decimals_cannot_support_mixed_grid_hypothesis():
    row={"withdrawal_gwh_d":688,"injection_gwh_d":103.76,"net_withdrawal_gwh_d":584.3,"status":"C"}
    assert audit(row)["mixed_grid_assessment"]=="not_assessed"
    row.update(withdrawal_gwh_d_published_decimal="689",injection_gwh_d_published_decimal="103.76",
               net_withdrawal_gwh_d_published_decimal="584.3")
    assert audit(row)["mixed_grid_assessment"]=="not_assessed"
    assert audit(row)["consistency"]=="precision_conflict"


def national_with_children():
    return {"code":"IT","gasDayStart":str(DAY),"status":"C","coveredCapacity":"100.00",
            "withdrawal":"694.30","injection":"77.62","netWithdrawal":"616.70",
            "children":[{"code":"operator-a","gasDayStart":str(DAY),"status":"C",
                         "withdrawal":"500.00","injection":"50.00","netWithdrawal":"450.00"},
                        {"code":"operator-b","gasDayStart":str(DAY),"status":"E",
                         "withdrawal":"194.30","injection":"27.62","netWithdrawal":"166.68"}]}


def test_child_comparison_localizes_residual_without_requalifying():
    item=national_with_children()
    parsed=parse_agsi(json.dumps({"last_page":1,"data":[item]}),NOW,scope="IT")
    report=audit_window(parsed,[DAY],NOW)
    row=report["rows"][0]
    evidence=row["aggregation_evidence"]
    from decimal import Decimal as D
    assert evidence["state"]=="documentary_comparison"
    assert evidence["children_received"]==evidence["children_usable"]==2
    assert evidence["children_estimated"]==1
    assert D(evidence["parent_residual_gwh_d"])==D("-0.02")
    assert D(evidence["children_residual_gwh_d"])==0
    assert D(evidence["aggregation_residual_gwh_d"])==D("-0.02")
    assert not evidence["within_conditional_field_bounds"]
    assert row["consistency"]=="discrepancy"
    assert not evidence["provider_aggregation_verified"] and not evidence["qualification_changed"]
    assert report["documentation"]["version"]=="v013"
    assert parsed["frame"].iloc[0]["flow_review"]
    json.dumps(report,allow_nan=False)


@pytest.mark.parametrize("defect,state",[
    ("missing","children_not_returned"),
    ("duplicate","child_identity_or_day_unverified"),
    ("other_day","child_identity_or_day_unverified"),
    ("no_data","quantities_incomplete"),
    ("missing_net","quantities_incomplete"),
    ("oversize","children_invalid_or_over_limit"),
])
def test_child_comparison_never_invents_coverage(defect,state):
    from gasops_app.agsi_flow_audit import aggregation_evidence
    item=national_with_children()
    if defect=="missing":item.pop("children")
    elif defect=="duplicate":item["children"][1]["code"]=item["children"][0]["code"]
    elif defect=="other_day":item["children"][1]["gasDayStart"]=str(DAY-timedelta(days=1))
    elif defect=="no_data":item["children"][1]["status"]="N"
    elif defect=="missing_net":item["children"][1].pop("netWithdrawal")
    elif defect=="oversize":item["children"]*=65
    result=aggregation_evidence(item)
    assert result["state"]==state
    assert "child_sums_gwh_d" not in result
    assert not result["provider_aggregation_verified"] and not result["qualification_changed"]


def test_nested_virtual_groups_are_not_double_counted():
    from gasops_app.agsi_flow_audit import aggregation_evidence
    item=national_with_children()
    item["children"][0]["children"]=[dict(item["children"][0],code="facility")]
    result=aggregation_evidence(item)
    assert result["children_received"]==2
    from decimal import Decimal
    assert Decimal(result["child_sums_gwh_d"]["withdrawal_gwh_d"])==Decimal("694.30")
