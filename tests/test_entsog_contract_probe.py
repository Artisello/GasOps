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


def test_tarvisio_browser_evidence_preserves_zero_and_provisional_status():
    from datetime import datetime, timezone
    from decimal import Decimal
    from types import SimpleNamespace
    from gasops_app.italian_network_sources import parse_point_page, pagination_evidence
    day=date(2026,11,28)
    binding=SimpleNamespace(point_direction=p.TARVISIO,infrastructure_id="INET_BP_89")
    item={"id":"1Physical Flowday2026-11-282026-11-29IT-TSO-0001ITP-00040entrykWh/d",
          "dataSet":1,"indicator":"Physical Flow","periodType":"day",
          "periodFrom":"2026-11-28T06:00:00+01:00","periodTo":"2026-11-29T06:00:00+01:00",
          "operatorKey":"IT-TSO-0001","pointKey":"ITP-00040","directionKey":"entry",
          "unit":"kWh/d","value":0,"lastUpdateDateTime":"2026-11-29T11:04:49+01:00",
          "flowStatus":"Provisional","isNA":None}
    meta={"limit":20,"offset":0,"count":1,"total":2,"timezone":"CET"}
    a=json.dumps({"meta":{**meta,"query":{"timeZone":"CET"}},"operationaldatas":[item]})
    b=json.dumps({"meta":{**meta,"query":{"timeZone":"WET"}},"operationaldatas":[item]})
    x,y=(p.summarize(raw.encode(),"operationaldatas") for raw in (a,b))
    assert x["projection_sha256"]==y["projection_sha256"]
    assert x["response_timezone"]==y["response_timezone"]=="CET"
    page=parse_point_page(a,binding,day,day,datetime(2026,12,1,10,tzinfo=timezone.utc))
    row,=page["records"]
    assert row.value==Decimal(0) and row.gas_day==day
    assert row.publication_status=="Provisional"
    assert pagination_evidence({0:page})["status"]=="short_page_total_mismatch"
    assert p.summarize(b'{"message":"No result found"}',"operationaldatas")["schema"]=="provider_no_result"


def test_probe_stops_after_two_transport_failures(monkeypatch,tmp_path):
    import sys
    out=tmp_path/"probe.json"
    monkeypatch.setattr(sys,"argv",["probe","--day","2020-01-01","--output",str(out)])
    monkeypatch.setattr(p.time,"sleep",lambda _:None)
    monkeypatch.setattr(p,"probe",lambda label,endpoint,params,**kw:{"case":label,"transport_error":"TimeoutError"})
    p.main()
    report=json.loads(out.read_text())
    assert report["attempted"]==2 and report["planned"]==9
    assert report["http_responses"]==0
    assert report["stopped_reason"]=="consecutive_transport_failures"
    assert report["qualification_changed"] is False
