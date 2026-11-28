from gasops_app.entsog_publication import classify,resolved,combine_status,summary,srg_class
import pytest


@pytest.mark.parametrize("indicator,status,expected",[
    ("Physical Flow"," Confirmed ","confirmed"),
    ("Allocation","Provisional","provisional"),
    ("Physical Flow",None,"missing"),
    ("Physical Flow","C","unknown"),
    ("Physical Flow","Final","unknown"),
    ("Physical Flow","Confirmed | Provisional","mixed"),
    ("Physical Flow","Confirmed | Non indicato","mixed"),
    ("Firm Technical","Non indicato","not_applicable"),
    ("Firm Booked",None,"not_applicable"),
    ("Firm Available","", "not_applicable"),
    ("Nomination",None,"not_applicable"),
    ("Renomination","", "not_applicable"),
    ("Interruptions","Actual","not_applicable"),
    ("unrecognized indicator","Confirmed","unknown"),
])
def test_indicator_specific_publication(indicator,status,expected):
    assert classify(indicator,status)==expected
    assert resolved(indicator,status)==(expected in ("confirmed","not_applicable"))


def test_summary_does_not_infer_confirmation_for_non_applicable():
    label,counts=summary(["not_applicable"]*14)
    assert label=="Non applicabile" and counts["confirmed"]==0 and counts["not_applicable"]==14
    assert summary(["confirmed","not_applicable"])[0]=="Confirmed"
    assert summary(["confirmed","missing"])[0]=="Non confermato"
    assert classify("Physical Flow",combine_status(["Confirmed","Provisional"]))=="mixed"
    assert srg_class("Confirmed")== "unknown"
    assert srg_class("publication_confirmed publication_provisional")=="unknown"
