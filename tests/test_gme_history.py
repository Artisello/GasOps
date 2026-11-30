from datetime import date,datetime,timedelta,timezone
from decimal import Decimal as D

from gasops_app import gme_history as h

NOW=datetime(2026,11,30,12,tzinfo=timezone.utc)
DAY=date(2026,11,29)

def item(first,last,rows,*,kind="igi",segment="IGI",acquired=NOW,origin="api"):
    return {"first":first,"last":last,"rows":rows,"kind":kind,"segment":segment,
            "acquired":acquired,"origin":origin}

def row(day,value,product="IG Index"):
    return {"FlowDate":str(day),"Product":product,"Price":D(value) if value is not None else None}

def test_recover_one_window_and_keep_empty_coverage_distinct():
    w=h.next_window({},"igi","IGI",DAY)
    assert w[3]==DAY and (w[3]-w[2]).days==30
    a=h.retain({},item(w[2],w[3],[row(DAY,"81.5")]),NOW)
    e=h.evidence(a,"igi","IGI",DAY)
    assert e["requested"]==31 and e["coverage"][0]["Price"]==1
    w2=h.next_window(a,"igi","IGI",DAY)
    assert w2[3]==w[2]-timedelta(days=1)
    a=h.retain(a,item(w2[2],w2[3],[]),NOW)
    assert h.evidence(a,"igi","IGI",DAY)["requested"]==62
    assert h.evidence(a,"igi","IGI",DAY)["coverage"][0]["Price"]==1

def test_empty_or_older_edition_cannot_erase_same_window():
    a=h.retain({},item(DAY,DAY,[row(DAY,"90")]),NOW)
    assert h.retain(a,item(DAY,DAY,[],acquired=NOW+timedelta(minutes=1)),NOW+timedelta(minutes=1))==a
    assert h.retain(a,item(DAY,DAY,[row(DAY,"80")],acquired=NOW-timedelta(minutes=1)),NOW)==a
    assert h.retain(a,item(DAY,DAY,[row(DAY,"80")],origin="manual"),NOW)==a

def test_movements_across_windows_without_bridging_or_mixing():
    a={}
    for offset,value in [(0,"100"),(1,"98"),(3,"95"),(4,"90")]:
        d=DAY-timedelta(days=offset)
        a=h.retain(a,item(d,d,[row(d,value),row(d,"999","Other")]),NOW)
    changes,expected=h.price_movements(a,"IGI","IG Index",DAY)
    assert changes==[5.,2.] and expected==557

def test_same_acquisition_conflict_between_windows_withheld():
    prior=DAY-timedelta(days=1)
    a=h.retain({},item(prior,DAY,[row(prior,"80"),row(DAY,"90")]),NOW)
    a=h.retain(a,item(DAY,DAY,[row(DAY,"91")]),NOW)
    assert h.price_movements(a,"IGI","IG Index",DAY)[0]==[]
    assert h.evidence(a,"igi","IGI",DAY)["conflicting_days"]==1

def test_bounded_history_and_no_future_copy():
    a={}
    for i in range(30):
        d=DAY-timedelta(days=i)
        a=h.retain(a,item(d,d,[row(d,"80")]),NOW)
    assert len(a)==h.MAX_WINDOWS
    assert h.retain(a,item(DAY,DAY,[row(DAY,"90")],acquired=NOW+timedelta(seconds=1)),NOW)==a

def test_srg_price_field_coverage_independent():
    a=h.retain({},item(DAY,DAY,[{"FlowDate":str(DAY),"WeightedAveragePrice":D("85"),
        "MaxPurchaseSRGPrice":D("90"),"MinSaleSRGPrice":None}],kind="prices",segment="GAS"),NOW)
    e=h.evidence(a,"prices","GAS",DAY)
    assert e["coverage"][0]["MinSaleSRGPrice"]==0
    assert e["coverage"][0]["WeightedAveragePrice"]==1
