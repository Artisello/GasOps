from datetime import date
import json

from scripts import entsog_contract_probe as p


def test_probe_cases_are_bounded_and_compare_same_scope():
    cases={label:(endpoint,params) for label,endpoint,params in p.cases(date(2026,11,28))}
    assert len(cases)==9
    for a,b in (("tarvisio_cet","tarvisio_wet"),("srg_cet","srg_wet")):
        endpoint,left=cases[a]
        other,right=cases[b]
        assert endpoint==other=="operationaldatas"
        assert {**left,"timeZone":"WET"}==right
        assert left["limit"]==20
    assert cases["tarvisio_nomination"][1]["indicator"]=="Nomination"
    assert cases["piombino_interruptions"][1]["pointKey"]=="LNG-00069"


def test_projection_keeps_publication_and_count_discrepancy():
    row={"pointKey":"ITP-00040","value":123,"flowStatus":"Provisional",
         "periodFrom":"2026-11-28T05:00:00Z","periodTo":"2026-11-29T05:00:00Z",
         "lastUpdateDateTime":"2026-11-29T08:00:00Z"}
    data={"meta":{"count":1,"total":2,"offset":0,"limit":20},"operationalData":[row]}
    a=p.summarize(json.dumps(data).encode(),"operationaldatas")
    assert a["received"]==1 and a["meta"]["total"]==2
    assert a["records"][0]["flowStatus"]=="Provisional"
    assert a["records"][0]["periodFrom"]==row["periodFrom"]
    result=p.compare({"a":{**a,"http_status":200},"b":{**a,"http_status":200}},"a","b")
    assert result["same_projection"] is True
    assert p.compare({"a":{**a,"http_status":404},"b":{**a,"http_status":200}},"a","b")["same_projection"] is None


def test_invalid_and_empty_responses_are_distinct():
    assert p.summarize(b"not JSON","operationaldatas")["schema"]=="non_json"
    assert p.summarize(b'{"error":"not found"}',"operationaldatas")["schema"]=="no_recognized_array"
    empty=p.summarize(b'{"meta":{"count":0,"total":0},"operationalData":[]}',"operationaldatas")
    assert empty["schema"]=="records" and empty["received"]==0
