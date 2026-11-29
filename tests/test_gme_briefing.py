from datetime import date,datetime,timedelta,timezone
from decimal import Decimal as D
from copy import deepcopy
import pytest
from gasops_app.gme_briefing import project,remember,STATE
from gasops_app.gas_calendar import closed_gas_day

NOW=datetime(2026,11,29,12,tzinfo=timezone.utc)
DAY=closed_gas_day(NOW)

def fixture():
    def item(kind,segment,field,value,previous,**dimensions):
        return {"kind":kind,"segment":segment,"origin":"api","first":DAY-timedelta(days=2),"last":DAY,
                "acquired":NOW-timedelta(minutes=20),"rows":[
                    {"FlowDate":str(DAY-timedelta(days=1)),field:D(previous),**dimensions},
                    {"FlowDate":str(DAY),field:D(value),**dimensions}]}
    return {("igi","IGI"):item("igi","IGI","Price","96","93.5",Product="IG Index"),
            ("prices","GAS"):item("prices","GAS","WeightedAveragePrice","95.146","94.391")}

def test_exact_day_and_d1_separate_price_indicators():
    rows=project(fixture(),{},DAY,NOW)["rows"]
    assert [r["value"] for r in rows]==[D("96"),D("95.146")]
    assert rows[0]["change"]==("↑ +2,500 €/MWh (+2,67%) · D−1","up")
    assert rows[1]["change"]==("↑ +0,755 €/MWh (+0,80%) · D−1","up")
    assert all(r["status"]=="available" for r in rows)

@pytest.mark.parametrize("defect",["wrong_product","missing_day","ambiguous","manual","future"])
def test_no_substitution_or_future_copy(defect):
    c=fixture();item=c[("igi","IGI")]
    if defect=="wrong_product":item["rows"][0]["Product"]="Other"
    elif defect=="missing_day":item["rows"].pop()
    elif defect=="ambiguous":item["rows"].append({**item["rows"][-1],"Product":"Other","Price":None})
    elif defect=="manual":item["origin"]="manual"
    elif defect=="future":item["acquired"]=NOW+timedelta(seconds=1)
    row=project(c,{},DAY,NOW)["rows"][0]
    if defect=="wrong_product":
        assert row["value"]==D("96") and row["change"][0]=="D−1 non disponibile"
    else:
        assert row["value"] is None and row["change"] is None

def test_age_and_failed_refresh_are_not_fresh():
    c=fixture();item=c[("igi","IGI")]
    item["acquired"]=NOW-timedelta(hours=2)
    attempts={("prices","GAS",DAY-timedelta(days=2),DAY):(NOW-timedelta(minutes=1),"raw private diagnostic")}
    rows=project(c,attempts,DAY,NOW)["rows"]
    assert [r["status"] for r in rows]==["stale","stale"]
    assert "raw private diagnostic" not in repr(rows)

def test_history_immutable_and_requires_authorization():
    c=fixture();state={}
    original=remember(state,"id",c,{},DAY,NOW,fresh=True,authorized=True)
    c[("igi","IGI")]["rows"][-1]["Price"]=D("999")
    again=remember(state,"id",c,{},DAY,NOW,fresh=True,authorized=True)
    assert again==original and again["rows"][0]["value"]==D("96")
    assert remember(state,"old",c,{},DAY,NOW,authorized=True) is None
    assert remember(state,"id",c,{},DAY,NOW,authorized=False) is None
    assert STATE not in state

def test_no_open_gas_day():
    with pytest.raises(ValueError):project(fixture(),{},DAY+timedelta(days=1),NOW)
