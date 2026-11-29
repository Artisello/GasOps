from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
import pytest

from gasops_app.cross_source import PairContract, compare, review, CANDIDATES
from gasops_app.gas_calendar import closed_gas_day
from gasops_app.system_status import Measure, Coverage

NOW=datetime(2026,11,29,12,tzinfo=timezone.utc)
DAY=closed_gas_day(NOW)


def contract():
    # Entirely synthetic contract; not a provider endorsement.
    return PairContract("fixture","fixture","A","B","boundary A","boundary B",
        scope_reference="synthetic exact boundary",interval_reference="synthetic identical gas-day convention",
        independence_reference="synthetic distinct observations",left_origin="meter A",right_origin="meter B",
        tolerance=D("0.1"),tolerance_reference="synthetic absolute threshold")


def measure(side,value="10"):
    return Measure(D(value),"GWh/d",DAY,side,"fixture",retrieved_at=NOW-timedelta(hours=1),
        scope="boundary "+side,status="observed",freshness="fresh",coverage=Coverage(1,1),
        evidence_ids=("fixture-"+side,))


@pytest.mark.parametrize("value,state,delta",[
    ("10","agreement","0"),("10.1","agreement","-0.1"),("10.2","discrepancy","-0.2"),
])
def test_documented_comparable_pair(value,state,delta):
    row=compare(contract(),measure("A"),measure("B",value),DAY,NOW)
    assert row["state"]==state and row["delta"]==delta and not row["reasons"]


@pytest.mark.parametrize("changes,reason",[
    ({"scope_reference":""},"scope_equivalence_unverified"),
    ({"interval_reference":""},"interval_equivalence_unverified"),
    ({"independence_reference":""},"independence_unverified"),
    ({"right_origin":"meter A"},"independence_unverified"),
    ({"right_source":"A"},"independence_unverified"),
    ({"tolerance":None},"tolerance_unverified"),
    ({"tolerance":D("-1")},"tolerance_unverified"),
    ({"tolerance_reference":""},"tolerance_unverified"),
])
def test_missing_contract_blocks_even_identical_values(changes,reason):
    row=compare(replace(contract(),**changes),measure("A"),measure("B"),DAY,NOW)
    assert row["state"]=="not_comparable" and row["delta"] is None and reason in row["reasons"]


@pytest.mark.parametrize("changes,reason",[
    ({"scope":"different"},"right_identity"),({"unit":"GWh"},"right_wrong_unit"),
    ({"gas_day":DAY-timedelta(days=1)},"right_day"),({"freshness":"stale"},"right_quality"),
    ({"coverage":Coverage(1,2)},"right_quality"),({"value":None},"right_missing"),
    ({"value":D("NaN")},"right_invalid_value"),
    ({"observed_at":NOW},"right_chronology"),
    ({"evidence_ids":()},"right_evidence_id_missing"),
    ({"evidence_ids":("fixture-A",)},"shared_evidence"),
])
def test_bad_input_never_produces_delta(changes,reason):
    row=compare(contract(),measure("A"),replace(measure("B"),**changes),DAY,NOW)
    assert row["state"]=="not_comparable" and row["delta"] is None and reason in row["reasons"]


def test_live_candidates_never_infer_equivalence_even_with_equal_numbers():
    pairs={}
    for c in CANDIDATES:
        pairs[c.key]=(replace(measure("A"),source_id=c.left_source,scope=c.left_scope),
                      replace(measure("B"),source_id=c.right_source,scope=c.right_scope))
    data=review(DAY,NOW,pairs)
    assert data["counts"]=={"agreement":0,"discrepancy":0,"not_comparable":3}
    assert not data["national_balance_reconciled"]
    assert all(r["delta"] is None and "scope_equivalence_unverified" in r["reasons"] for r in data["rows"])
