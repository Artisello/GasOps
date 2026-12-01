import json
from datetime import datetime,timezone

import pytest

from gasops_app import llm,provider_resilience as resilience
from gasops_app.ai_attribution import KEY,record_run,attempts_label
from gasops_app.models import Agent,Result,Citation,Run,Origin,Kind
from gasops_app.supervisor import ModelUnavailable
from gasops_app.ai_response import InvalidSynthesis

PRIMARY=llm.LLMConfig("openai/gpt-oss-120b","https://api.groq.com/openai/v1","primary-key")
ROUTER=llm.LLMConfig(llm.OPENROUTER_MODEL,llm.OPENROUTER_URL,"router-key")
NOW=datetime(2026,11,29,12,tzinfo=timezone.utc)
GOOD=json.dumps({"interpretation":"Consumo 100 GWh.","references":["A1"]})
BAD=json.dumps({"interpretation":"Consumo 100 GWh.","references":["S99"]})

@pytest.fixture(autouse=True)
def reset(monkeypatch):
    monkeypatch.setattr(resilience,"_state",resilience.OrderedDict())

def run():
    report=Run(question="Sintesi",source=Origin(name="Fixture",kind=Kind.HISTORICAL,grain="daily",fields=("demand_gwh",),description="fixture",retrieved_at=NOW),
               input_sha256="fixture",assumptions={})
    report.results[Agent.MARKET]=Result(agent=Agent.MARKET,summary="Consumo 100 GWh",evidence=[Citation(document="Fixture",evidence="100 GWh")])
    return report

class Response:
    status_code=200
    headers={}
    def __init__(self,content,finish=None):self.content=content;self.finish=finish
    def __enter__(self):return self
    def __exit__(self,*args):pass
    def iter_content(self,**kwargs):
        yield json.dumps({"choices":[{"finish_reason":self.finish,"message":{"content":self.content}}],"usage":{"cost":0}}).encode()

@pytest.mark.parametrize("bad,finish,code",[(BAD,None,"references"),("not-json",None,"format"),("","length","length")])
def test_rejected_primary_uses_authorized_alternate_once(monkeypatch,bad,finish,code):
    seen=[];reserved=[]
    def post(url,**kwargs):
        seen.append((url,kwargs["json"]))
        return Response(bad,finish) if url==PRIMARY.endpoint else Response(GOOD)
    monkeypatch.setattr(llm.requests,"post",post)
    reasoner=llm.CompatibleReasoner(PRIMARY,reserve=lambda:reserved.append(1) or True,fallback=ROUTER,free_only=True)
    report=run()
    report.interpretation,report.interpretation_sources=reasoner.summarize(report)
    report.mode="LLM-assisted"
    record_run(report,reasoner)
    assert [url for url,_ in seen]==[PRIMARY.endpoint,ROUTER.endpoint]
    assert len(reserved)==2 and reasoner.calls==2
    assert llm.REPAIR_HINTS[code] in seen[-1][1]["messages"][-1]["content"]
    assert seen[-1][1]["provider"]["max_price"]["completion"]==0
    trace=report.assumptions[KEY]
    assert trace["attempts"][0]["outcome"]=="rejected"
    assert trace["attempts"][0]["validation_code"]==code
    assert trace["accepted"]["provider"]=="OpenRouter"
    assert "sintesi respinta" in attempts_label(report)
    assert reasoner.usage_summary()["validation_switches"]==1

def test_second_invalid_never_accepted(monkeypatch):
    calls=[]
    monkeypatch.setattr(llm.requests,"post",lambda url,**kw:calls.append(url) or Response(BAD))
    reasoner=llm.CompatibleReasoner(PRIMARY,reserve=lambda:True,fallback=ROUTER,free_only=True)
    report=run()
    with pytest.raises(InvalidSynthesis):reasoner.summarize(report)
    report.mode="Deterministic fallback"
    record_run(report,reasoner)
    assert report.assumptions[KEY]["accepted"] is None
    assert [r["outcome"] for r in report.assumptions[KEY]["attempts"]]==["rejected","rejected"]
    assert len(calls)==2 and reasoner.last_sections==[]

def test_no_alternate_repairs_same_provider(monkeypatch):
    calls=[]
    monkeypatch.setattr(llm.requests,"post",lambda url,**kw:calls.append(url) or Response(BAD if len(calls)==1 else GOOD))
    reasoner=llm.CompatibleReasoner(PRIMARY,reserve=lambda:True)
    assert reasoner.summarize(run())[0]=="Consumo 100 GWh."
    assert calls==[PRIMARY.endpoint,PRIMARY.endpoint]
    assert reasoner.usage_summary()["validation_rejections"]==1

def test_shared_quota_still_blocks_repair(monkeypatch):
    calls=[];budget=iter((True,False))
    monkeypatch.setattr(llm.requests,"post",lambda url,**kw:calls.append(url) or Response(BAD))
    reasoner=llm.CompatibleReasoner(PRIMARY,reserve=lambda:next(budget),fallback=ROUTER,free_only=True)
    with pytest.raises(ModelUnavailable,match="Quota interna"):reasoner.summarize(run())
    assert calls==[PRIMARY.endpoint] and reasoner.calls==1


def test_essential_rejected_without_fallback_avoids_second_groq_request(monkeypatch):
    calls=[]
    def post(url,**kwargs):
        calls.append(kwargs["json"])
        return Response(BAD)
    monkeypatch.setattr(llm.requests,"post",post)
    report=run()
    report.assumptions.update(full_briefing=True,essential_briefing=True)
    model=llm.CompatibleReasoner(PRIMARY,reserve=lambda:True)
    with pytest.raises(InvalidSynthesis,match="Seconda richiesta"):
        model.summarize(report)
    assert len(calls)==1 and model.calls==1
    assert calls[0]["max_completion_tokens"]==2048
    assert "ESSENTIAL_BRIEFING_V1" in calls[0]["messages"][-1]["content"]
    assert model.usage_summary()["configured_fallbacks"]==0
    assert model.usage_summary()["same_provider_repair_skipped"]==1
    assert model.last_sections==[]


def test_essential_rejected_still_switches_to_authorized_free_provider(monkeypatch):
    calls=[]
    def post(url,**kwargs):
        calls.append((url,kwargs["json"]))
        return Response(BAD if url==PRIMARY.endpoint else GOOD)
    monkeypatch.setattr(llm.requests,"post",post)
    report=run()
    report.assumptions.update(full_briefing=True,essential_briefing=True)
    model=llm.CompatibleReasoner(PRIMARY,reserve=lambda:True,fallback=ROUTER,free_only=True)
    assert model.summarize(report)[0]=="Consumo 100 GWh."
    assert [url for url,_ in calls]==[PRIMARY.endpoint,ROUTER.endpoint]
    assert calls[1][1]["max_tokens"]==1024
    assert calls[1][1]["provider"]["max_price"]["completion"]==0
    assert model.usage_summary()["configured_fallbacks"]==1
    assert model.usage_summary()["validation_switches"]==1


def test_essential_prompt_smaller_without_removing_evidence(monkeypatch):
    calls=[]
    monkeypatch.setattr(llm.requests,"post",lambda url,**kw:calls.append(kw["json"]) or Response(GOOD))
    for essential in (False,True):
        report=run()
        report.assumptions.update(full_briefing=True,essential_briefing=essential)
        model=llm.CompatibleReasoner(PRIMARY,reserve=lambda:True)
        assert model.summarize(report)[0]=="Consumo 100 GWh."
    old,new=[b["messages"][-1]["content"] for b in calls]
    assert len(new)<len(old)
    assert json.loads("{"+new.split("\n{",1)[1])==json.loads("{"+old.split("\n{",1)[1])
    assert [b["max_completion_tokens"] for b in calls]==[3072,2048]

@pytest.mark.parametrize("text,refs,reason,check",[
    ("CMEM,m: 40 €/MWh.",["src:ACER · GNL"],"source_not_cited",None),
    ("CMEM,m: 40 €/MWh.",["src:ARERA · CMEM,m"],"price_binding_mismatch","value_mismatch"),
    ("CMEM,m: 34,12 €/MWh. Periodo 2026-09.",["src:ARERA · CMEM,m"],None,None),
    ("CMEM,m: 34,12 €/MWh nel mese 2026-09.",["src:ARERA · CMEM,m"],"price_binding_mismatch","period_mismatch"),
    ("Prelievi SRG: 100 GWh/d il 2026-11-27.",["src:ENTSOG · SRG"],"metric_binding_mismatch","period_mismatch"),
    ("Prelievi SRG: 200 GWh/d.",["src:ENTSOG · SRG"],"metric_binding_mismatch","value_mismatch"),
    ("Prezzo elettrico: 34,12 €/MWh.",["src:ARERA · CMEM,m"],"electricity_price_unavailable",None),
])
def test_controlled_semantic_rejection_evidence(text,refs,reason,check):
    from gasops_app.ai_response import verify_measurements
    from gasops_app import assistant_sources as s
    public={s.PRICE:{"status":"available","period":"2026-10-01","value":34.12,"unit":"€/MWh"},
            s.DAILY:{"status":"available","period":"2026-11-28","values":{"demand_gwh":100},"grain":"giorno gas"},
            s.ACER:{"status":"available","values":{"eu":{"status":"available","value":40,"period":"2026-11-28"}}}}
    sections=[{"id":"summary","text":text,"references":refs}]
    if reason is None:
        verify_measurements(sections,{},public)
        return
    with pytest.raises(InvalidSynthesis) as error:
        verify_measurements(sections,{},public)
    detail=error.value.detail
    assert detail["reason"]==reason and detail["section"]=="summary"
    assert "text" not in detail and text not in str(detail)
    if check:assert detail["observation_checks"][0]["status"]==check


def test_rejection_trace_keeps_metadata_but_not_raw_response(monkeypatch):
    from gasops_app import assistant_sources as s
    report=run()
    report.assumptions["public_operational_context"]={
        s.PRICE:{"status":"available","period":"2026-10-01","value":34.12,"unit":"€/MWh"}}
    rejected=json.dumps({"interpretation":"CMEM,m: 99 €/MWh. PRIVATE_FIXTURE","references":["S1"]})
    monkeypatch.setattr(llm.requests,"post",lambda *a,**kw:Response(rejected))
    model=llm.CompatibleReasoner(PRIMARY,reserve=lambda:True)
    with pytest.raises(InvalidSynthesis):model.summarize(report)
    report.mode="Deterministic fallback"
    record_run(report,model)
    attempts=report.assumptions[KEY]["attempts"]
    assert attempts[0]["validation_detail"]["candidate_metrics"][0]["metric"]=="value"
    assert attempts[0]["validation_detail"]["observation_checks"][0]["period"]=="2026-10-01"
    assert "PRIVATE_FIXTURE" not in str(attempts)
    assert "primary-key" not in str(attempts)
    assert report.assumptions[KEY]["accepted"] is None


def observation_report():
    report=run()
    report.assumptions.update(full_briefing=True,essential_briefing=True,
        public_operational_context={"ALSI":{"status":"available","kind":"estimated","grain":"giorno gas",
          "gas_day":"2026-11-28","values":{"sendout_gwh_d":700}}})
    return report


OBS_BAD=json.dumps({"sections":[{"id":"summary","text":"Valore osservato: 700 GWh/d. PRIVATE_FIXTURE","references":["S1"]}]})
OBS_GOOD=json.dumps({"sections":[{"id":"summary","text":"Stima: 700 GWh/d.","references":["S1"]}]})


def test_essential_observation_rejection_repairs_once_with_scoped_references(monkeypatch):
    calls=[]
    def post(url,**kwargs):
        calls.append(kwargs["json"])
        return Response(OBS_BAD if len(calls)==1 else OBS_GOOD)
    monkeypatch.setattr(llm.requests,"post",post)
    report=observation_report()
    model=llm.CompatibleReasoner(PRIMARY,reserve=lambda:True)
    report.interpretation,report.interpretation_sources=model.summarize(report)
    report.mode="LLM-assisted"
    record_run(report,model)
    assert model.calls==2 and model.usage_summary()["validation_rejections"]==1
    assert "Stima: 700 GWh/d." in report.interpretation
    assert "S1=estimated" in calls[0]["messages"][-1]["content"]
    assert llm.REPAIR_HINTS["observation"] in calls[1]["messages"][-1]["content"]
    assert "Mantieni il formato sections" in calls[1]["messages"][-1]["content"]
    assert "PRIVATE_FIXTURE" not in str(calls[1])
    trace=report.assumptions[KEY]
    assert trace["attempts"][0]["validation_detail"]["reason"]=="nonobserved_claim"
    assert trace["attempts"][0]["validation_code"]=="observation"
    assert trace["accepted"]["provider"]=="Groq"


@pytest.mark.parametrize("second",[OBS_BAD,json.dumps({"interpretation":"Stima: 700 GWh/d.","references":["S1"]})])
def test_observation_repair_cannot_repeat_or_flatten_invalid_briefing(monkeypatch,second):
    calls=[]
    monkeypatch.setattr(llm.requests,"post",lambda *a,**kw:calls.append(1) or Response(OBS_BAD if len(calls)==1 else second))
    model=llm.CompatibleReasoner(PRIMARY,reserve=lambda:True)
    with pytest.raises(InvalidSynthesis):model.summarize(observation_report())
    assert len(calls)==2 and model.last_sections==[]


def test_observation_repair_respects_internal_budget(monkeypatch):
    calls=[]
    budget=iter((True,False))
    monkeypatch.setattr(llm.requests,"post",lambda *a,**kw:calls.append(1) or Response(OBS_BAD))
    model=llm.CompatibleReasoner(PRIMARY,reserve=lambda:next(budget))
    with pytest.raises(ModelUnavailable,match="Quota interna"):model.summarize(observation_report())
    assert len(calls)==1
