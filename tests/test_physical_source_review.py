from datetime import date,timedelta
from copy import deepcopy
import pandas as pd
import pytest
from gasops_app.gas_calendar import gas_day_bounds
from gasops_app.physical_source_review import production_review,native_review,review,PRODUCTION_POINT,CANDIDATE,NATIVE

DAY=date(2026,11,26)
START,STOP=gas_day_bounds(DAY)
NOW=STOP+timedelta(hours=5)

def candidate():
    return {"point":PRODUCTION_POINT,"national_qualified":False,"first":str(DAY),"last":str(DAY),
            "acquired":(STOP+timedelta(hours=1)).isoformat(),"cached":False,"failed":False,
            "pagination_verified":True,"payload_sha256":"a"*64,
            "rows":[{"gas_day":str(DAY),"value_gwh_d":"0","publication_class":"confirmed",
                     "published_at":STOP.isoformat(),"source_id":"fixture","reason":"candidate_only"}]}

def native():
    common={"family":"operativi_giornalieri","gas_day":str(DAY),"edition":"G-1 · consuntivo",
            "metric":"Line Pack di rete effettivo/dichiarato","unit":"MWh","value":"500000",
            "sheet":"08","row":60,"slot":"08 | AGGIORNAMENTO ore: 08","sha256":"b"*64,"file":"fixture.xlsx"}
    return pd.DataFrame([common,{**common,"edition":"G · stima","metric":"SBILANCIAMENTO ATTESO DEL SISTEMA",
                                 "row":61,"value":"-1000"},
                         {**common,"gas_day":str(DAY-timedelta(days=1))},
                         {**common,"edition":"G+1 · previsione"},
                         {**common,"unit":"Sm3"}])

def test_reported_zero_not_national_production():
    r=production_review(candidate(),DAY,NOW)
    assert r["state"]=="documentary" and r["value_gwh_d"]=="0"
    assert not r["national_qualified"] and not r["flags"]

@pytest.mark.parametrize("bad",["point","future","wrong_day","duplicate","unknown","digest","negative"])
def test_invalid_production_withheld(bad):
    c=candidate()
    if bad=="point":c["point"]="other"
    elif bad=="future":c["acquired"]=(NOW+timedelta(seconds=1)).isoformat()
    elif bad=="wrong_day":c["first"]=str(DAY+timedelta(days=1))
    elif bad=="duplicate":c["rows"]*=2
    elif bad=="unknown":c["rows"][0]["publication_class"]="unknown"
    elif bad=="digest":c["payload_sha256"]=""
    elif bad=="negative":c["rows"][0]["value_gwh_d"]="-1"
    r=production_review(c,DAY,NOW)
    assert r["value_gwh_d"] is None and not r["national_qualified"]

def test_provisional_and_failed_cached_remain_documentary():
    c=candidate();c.update(failed=True,cached=True,pagination_verified=False)
    c["rows"][0]["publication_class"]="provisional"
    r=production_review(c,DAY,NOW+timedelta(hours=12))
    assert set(r["flags"])=={"refresh_failed","pagination_unverified","stale","provisional"}
    assert not r["national_qualified"]

def test_native_exact_day_no_projection_or_physical_delta():
    r=review({CANDIDATE:candidate(),NATIVE:{"frame":native()}},DAY,NOW)
    assert r["native"]["matches"]==2
    values={x["kind"]:x["value_gwh"] for x in r["native"]["rows"]}
    assert values=={"linepack_reported":"500","expected_imbalance":"-1"}
    assert r["native"]["physical_delta_gwh"] is None
    assert not r["native"]["national_qualified"]

def test_native_duplicate_conflicting_identity_not_selected():
    frame=native();row=frame.iloc[0].to_dict();row["value"]="123"
    frame=pd.concat([frame,pd.DataFrame([row])],ignore_index=True)
    assert native_review(frame,DAY)["state"]=="conflicting_rows"

def test_no_native_or_candidate_not_zero():
    r=review({},DAY,NOW)
    assert r["production"]["value_gwh_d"] is None and not r["native"]["rows"]
    assert r["native"]["physical_delta_gwh"] is None
