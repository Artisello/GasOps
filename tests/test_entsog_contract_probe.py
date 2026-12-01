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


def test_srg_browser_sample_has_complete_numeric_coverage_not_final_publications():
    from datetime import datetime, timezone
    from gasops_app.entsog import parse_month, FIELDS
    from gasops_app.entsog_confirmation import sector_state
    day=date(2026,11,28)
    rows=[]
    for point,value in (("DIS-00005",1206518609),("FNC-00005",315381021),("FNC-00006",536534435)):
        rows.append({"operatorKey":"IT-TSO-0001","pointKey":point,"directionKey":"exit",
                     "indicator":"Physical Flow","periodType":"day","unit":"kWh/d","value":value,
                     "periodFrom":"2026-11-28T06:00:00+01:00","periodTo":"2026-11-29T06:00:00+01:00",
                     "lastUpdateDateTime":"2026-11-29T11:04:49+01:00","flowStatus":"Provisional","isNA":None})
    result=parse_month({"meta":{"count":3,"total":6,"offset":0,"limit":20},"operationaldatas":rows},
                       day,day,datetime(2026,12,1,10,tzinfo=timezone.utc))
    assert all(result.values[(day,field)] is not None for field in FIELDS)
    assert abs(sum(result.values.values())-2058.434065)<1e-9
    assert result.metadata_warning and sector_state(result,day)=="revision_scope_unverified"
    assert set(result.publications.values())=={"provisional"}


def test_operational_srg_uses_extended_read_timeout(monkeypatch):
    from datetime import datetime, timezone
    from gasops_app import entsog
    kwargs={}
    def capture(*args,**kw):
        kwargs.update(kw)
    monkeypatch.setattr(entsog,"retrieve",capture)
    day=date(2026,11,28)
    entsog.load_range(None,day,day,now=datetime(2026,12,1,10,tzinfo=timezone.utc))
    assert kwargs["timeout"]==(5,65)
    assert kwargs["attempts"]==1


def test_point_and_interruption_read_timeouts(monkeypatch):
    from datetime import datetime, timezone
    from types import SimpleNamespace
    import pytest
    from gasops_app import italian_network_sources as sources, italian_network_events as events
    from gasops_app.public_data import SourceUnavailable
    calls=[]
    def capture(*args,**kw):
        calls.append(kw["timeout"])
        raise SourceUnavailable("fixture",code="timeout")
    monkeypatch.setattr(sources,"retrieve",capture)
    monkeypatch.setattr(events,"retrieve",capture)
    binding=SimpleNamespace(point_direction=p.TARVISIO,infrastructure_id="INET_BP_89",
                            operator_id="IT-TSO-0001",external_id="ITP-00040",direction="entry")
    day=date(2026,11,28)
    with pytest.raises(SourceUnavailable):
        sources.load_point(None,binding,day,day,now=datetime(2026,12,1,10,tzinfo=timezone.utc))
    with pytest.raises(SourceUnavailable):
        events.load_interruptions(None,binding,day,day)
    assert calls==[(5,65),(5,65)]


def test_programme_cases_are_explicit_and_bounded():
    from scripts import entsog_contract_probe as p
    from datetime import date
    day=date(2026,11,28)
    cases=p.programme_cases(day)
    assert len(cases)==4 and len(p.cases(day))==9
    assert {params["indicator"] for _,_,params in cases}=={"Nomination","Renomination"}
    assert len({params["pointDirection"] for _,_,params in cases})==2
    assert all(endpoint=="operationaldatas" and params["from"]==params["to"]==str(day)
               and params["offset"]==0 and params["limit"]==20 for _,endpoint,params in cases)


def test_interruption_probe_keeps_event_and_indicator_queries_separate():
    from scripts import entsog_contract_probe as p
    from datetime import date,timedelta
    day=date(2026,11,28)
    cases=p.interruption_cases(day)
    assert len(cases)==3 and len(p.cases(day))==9
    assert [endpoint for _,endpoint,_ in cases]==["interruptions","interruptions","operationaldatas"]
    assert cases[0][2]["from"]==str(day-timedelta(days=1))
    assert cases[1][2]["pointKey"]=="LNG-00082"
    assert cases[2][2]["pointDirection"]=="IT-TSO-0001LNG-00069entry"
    assert cases[2][2]["from"]==cases[2][2]["to"]==str(day)
    assert cases[2][2]["indicator"].split(",")==["Firm Interruption Planned - Interrupted","Firm Interruption Unplanned - Interrupted"]


def test_interruption_probe_keeps_event_identity_and_quantity():
    from scripts import entsog_contract_probe as p
    import json
    sample={"meta":{"count":1,"total":1},"interruptions":[{"id":"fixture","pointKey":"LNG-00069","unit":"kWh/d","value":0,"interruptionType":"Planned"}]}
    evidence=p.summarize(json.dumps(sample).encode(),"interruptions")
    assert evidence["received"]==1 and evidence["records"][0]["id"]=="fixture"
    assert evidence["records"][0]["value"]==0 and evidence["records"][0]["interruptionType"]=="Planned"


def test_bulk_flow_probe_covers_exact_224_cells_without_default_expansion():
    from scripts import entsog_contract_probe as p
    from datetime import date
    day=date(2026,11,29)
    cases=p.bulk_flow_cases(day)
    assert len(cases)==2 and len(p.cases(day))==9
    points=[point for _,_,params in cases for point in params["pointDirection"].split(",")]
    assert len(points)==len(set(points))==16
    assert all(params["from"]=="2026-11-16" and params["to"]==str(day)
               and params["indicator"]=="Physical Flow" for _,_,params in cases)
    assert sum(p.bulk_coverage([],params)["expected"] for _,_,params in cases)==224


def test_bulk_numeric_candidates_distinguish_zero_na_and_conflict():
    from scripts import entsog_contract_probe as p
    from datetime import date
    params=p.bulk_flow_cases(date(2026,11,29))[0][2]
    base={"operatorKey":"IT-TSO-0001","pointKey":"ITP-00008","directionKey":"entry",
          "periodFrom":"2026-11-29T06:00:00+01:00","periodTo":"2026-11-30T06:00:00+01:00",
          "periodType":"day","indicator":"Physical Flow","unit":"kWh/d","value":0}
    assert p.bulk_coverage([base,dict(base),{**base,"value":2,"isNA":True}],params)["numeric_candidates"]==1
    conflict=p.bulk_coverage([base,{**base,"value":2}],params)
    assert conflict["numeric_candidates"]==0 and conflict["conflicting_cells"]==1
    assert not conflict["qualified"]
