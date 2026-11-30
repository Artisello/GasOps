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


def test_new_briefing_acquires_both_datasets_once(monkeypatch):
    from concurrent.futures import Future
    from gasops_app import gme_market_page as page
    from types import SimpleNamespace
    state={}
    monkeypatch.setattr(page,"st",SimpleNamespace(session_state=state))
    monkeypatch.setattr(page,"_briefing_auto_allowed",lambda:True)
    monkeypatch.setattr(page,"network_allowed",lambda:True)
    monkeypatch.setattr(page,"utc_now",lambda:NOW)
    cache={}
    monkeypatch.setattr(page,"_session_cache",lambda:cache)
    monkeypatch.setattr(page,"_save",lambda item:cache.update({(item["kind"],item["segment"]):item}))
    calls=[]
    def submit(window,cutoff):
        calls.append(window)
        kind,segment,first,last=window
        assert last==DAY and cutoff==DAY
        item={**fixture()[(kind,segment)],"first":first,"last":last}
        future=Future()
        future.set_result(item)
        return future
    monkeypatch.setattr(page,"_submit",submit)
    assert page._acquire_briefing_prices(DAY,clock=lambda:NOW)=="checked"
    assert [w[0] for w in calls]==["igi","prices"]
    assert page._acquire_briefing_prices(DAY,clock=lambda:NOW)=="checked"
    assert len(calls)==2
    assert all(r["value"] is not None for r in project(cache,{},DAY,NOW)["rows"])


@pytest.mark.parametrize("authorized,network",[(False,True),(True,False)])
def test_briefing_does_not_acquire_outside_private_network_policy(monkeypatch,authorized,network):
    from gasops_app import gme_market_page as page
    from types import SimpleNamespace
    state={}
    monkeypatch.setattr(page,"st",SimpleNamespace(session_state=state))
    monkeypatch.setattr(page,"_briefing_auto_allowed",lambda:authorized)
    monkeypatch.setattr(page,"network_allowed",lambda:network)
    monkeypatch.setattr(page,"_submit",lambda *a:pytest.fail("Unexpected GME request"))
    assert page._acquire_briefing_prices(DAY,clock=lambda:NOW)=="disabled"
    assert state=={}


def test_pending_briefing_does_not_duplicate_request(monkeypatch):
    from concurrent.futures import Future
    from gasops_app import gme_market_page as page
    from types import SimpleNamespace
    state={}
    monkeypatch.setattr(page,"st",SimpleNamespace(session_state=state))
    monkeypatch.setattr(page,"_briefing_auto_allowed",lambda:True)
    monkeypatch.setattr(page,"network_allowed",lambda:True)
    monkeypatch.setattr(page,"_session_cache",lambda:{})
    calls=[]
    future=Future()
    monkeypatch.setattr(page,"_submit",lambda window,cutoff:calls.append(window) or future)
    monkeypatch.setattr(page,"wait",lambda jobs,timeout:(set(),set(jobs)))
    assert page._acquire_briefing_prices(DAY,clock=lambda:NOW)=="pending"
    assert state[page.REFRESH_STATE]["working"][1] is future
    assert page._acquire_briefing_prices(DAY,clock=lambda:NOW)=="busy"
    assert len(calls)==1


def test_briefing_stops_after_provider_error(monkeypatch):
    from concurrent.futures import Future
    from gasops_app import gme_market_page as page
    from types import SimpleNamespace
    state={}
    monkeypatch.setattr(page,"st",SimpleNamespace(session_state=state))
    monkeypatch.setattr(page,"_briefing_auto_allowed",lambda:True)
    monkeypatch.setattr(page,"network_allowed",lambda:True)
    monkeypatch.setattr(page,"_session_cache",lambda:{})
    calls=[]
    def submit(window,cutoff):
        calls.append(window)
        f=Future()
        f.set_exception(ValueError("Quota GME in pausa."))
        return f
    monkeypatch.setattr(page,"_submit",submit)
    assert page._acquire_briefing_prices(DAY,clock=lambda:NOW)=="failed"
    assert len(calls)==1
    assert "working" not in state[page.REFRESH_STATE]
