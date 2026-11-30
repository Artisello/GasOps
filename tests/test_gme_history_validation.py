from datetime import datetime,timedelta,timezone
from decimal import Decimal
from gasops_app import gme_history as h
from gasops_app.gme_history_validation import validate
from gasops_app.gas_calendar import closed_gas_day

NOW=datetime(2026,11,30,12,tzinfo=timezone.utc)
DAY=closed_gas_day(NOW)

def item(first,last,rows):
    return {"kind":"igi","segment":"IGI","first":first,"last":last,"rows":rows,"origin":"api","acquired":NOW}

def row(day,value="81.5"):
    return {"FlowDate":str(day),"Product":"fixture","Price":Decimal(value)}

def test_complete_original_days_and_sample_gate():
    archive={}
    for _,_,first,last in h.windows(DAY,"igi","IGI"):
        rows=[row(first+timedelta(days=i)) for i in range((last-first).days+1)]
        archive=h.retain(archive,item(first,last,rows),NOW)
    r=validate(archive,"igi","IGI",NOW)
    assert r["status"]=="complete" and r["requested_days"]==558
    assert r["series"][0]["consecutive_changes"]==557 and r["series"][0]["evt_sample_gate"]
    assert "fixture" not in repr(r) and "81.5" not in repr(r)
    assert not r["historical_vintages_verified"] and not r["operational_certification"]

def test_requested_window_is_not_observed_coverage():
    first=DAY-timedelta(days=3)
    archive=h.retain({},item(first,DAY,[row(first),row(DAY-timedelta(days=1)),row(DAY)]),NOW)
    r=validate(archive,"igi","IGI",NOW)
    assert r["requested_days"]==4 and r["series"][0]["observed_days"]==3
    assert r["series"][0]["consecutive_changes"]==1 and not r["series"][0]["evt_sample_gate"]

def test_same_window_same_time_conflict_not_chosen():
    archive=h.retain({},item(DAY,DAY,[row(DAY)]),NOW)
    archive=h.retain(archive,item(DAY,DAY,[row(DAY,"90")]),NOW)
    r=validate(archive,"igi","IGI",NOW)
    assert r["status"]=="review" and r["ambiguous_windows"]==1 and not r["series"]
    assert h.price_movements(archive,"IGI","fixture",DAY)[0]==[]

def test_duplicate_or_future_window_not_admitted_to_validation():
    archive={("igi","IGI",DAY,DAY):item(DAY,DAY,[row(DAY),row(DAY)])}
    r=validate(archive,"igi","IGI",NOW)
    assert r["invalid_windows"]==1 and not r["series"]
    archive[("igi","IGI",DAY,DAY)]={**item(DAY,DAY,[row(DAY)]),"acquired":NOW+timedelta(seconds=1)}
    assert validate(archive,"igi","IGI",NOW)["invalid_windows"]==1


def test_repair_exact_window_and_cooldown_without_inventing_prices():
    from gasops_app.gme_history_validation import next_repair
    first=DAY-timedelta(days=3)
    archive=h.retain({},item(first,DAY,[row(first),row(DAY)]),NOW)
    later=NOW+timedelta(hours=12)
    audit=validate(archive,"igi","IGI",later)
    key=("igi","IGI",first,DAY)
    assert audit["requested_days_without_primary_price"]==2
    assert next_repair(audit,"igi","IGI",NOW,{}) is None
    assert next_repair(audit,"igi","IGI",later,{})==key
    assert next_repair(audit,"igi","IGI",later,{key:later}) is None
    assert audit["series"][0]["consecutive_changes"]==0


def test_empty_window_can_be_rechecked_without_extending_archive():
    from gasops_app.gme_history_validation import next_repair
    first=DAY-timedelta(days=2)
    archive=h.retain({},item(first,DAY,[]),NOW)
    later=NOW+timedelta(hours=12)
    audit=validate(archive,"igi","IGI",later)
    key=("igi","IGI",first,DAY)
    assert audit["requested_days_without_primary_price"]==3
    assert next_repair(audit,"igi","IGI",later,{})==key
    assert len(archive)==1


def test_retained_overlap_distinguishes_changed_and_unchanged_cells():
    prior=DAY-timedelta(days=1)
    archive=h.retain({},item(prior,DAY,[row(prior,"80"),row(DAY,"90")]),NOW)
    later=NOW+timedelta(minutes=1)
    archive=h.retain(archive,{**item(prior-timedelta(days=1),DAY,[row(prior,"80"),row(DAY,"91")]),"acquired":later},later)
    r=validate(archive,"igi","IGI",later)
    assert r["retained_overlap"]=={"different_acquisition_cells":2,"changed_cells":1,"unchanged_cells":1}
    assert r["conflicting_identities"]==0
    assert h.price_movements(archive,"IGI","fixture",DAY)[0]==[11.]
    assert "fixture" not in repr(r) and "91.0" not in repr(r)


def test_same_time_ambiguous_window_can_be_rechecked():
    from gasops_app.gme_history_validation import next_repair
    archive=h.retain({},item(DAY,DAY,[row(DAY)]),NOW)
    archive=h.retain(archive,item(DAY,DAY,[row(DAY,"90")]),NOW)
    later=NOW+timedelta(hours=12)
    audit=validate(archive,"igi","IGI",later)
    assert audit["status"]=="review"
    assert next_repair(audit,"igi","IGI",later,{})==("igi","IGI",DAY,DAY)


def test_missing_optional_extrema_do_not_trigger_primary_repair():
    from gasops_app.gme_history_validation import next_repair
    data={**item(DAY,DAY,[{"FlowDate":str(DAY),"WeightedAveragePrice":Decimal("80"),
                             "MaxPurchaseSRGPrice":None,"MinSaleSRGPrice":None}]),"kind":"prices","segment":"GAS"}
    archive=h.retain({},data,NOW)
    later=NOW+timedelta(hours=12)
    audit=validate(archive,"prices","GAS",later)
    assert audit["requested_days_without_primary_price"]==0
    assert next_repair(audit,"prices","GAS",later,{}) is None
