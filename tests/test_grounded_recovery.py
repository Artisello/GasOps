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


@pytest.mark.parametrize("lng,accepted",[("83,55",True),("1,97",False)])
def test_economical_briefing_checks_each_acer_quote_with_one_request(monkeypatch,lng,accepted):
    from gasops_app.assistant_sources import ACER
    calls=[];reserved=[];cache=resilience.SynthesisCache()
    text=f"Prezzo GNL UE: {lng} €/MWh il 04/12/2026 e differenziale GNL–TTF: 1,97 €/MWh il 03/12/2026."
    response=json.dumps({"sections":[{"id":"risk","text":text,"references":["S1"]}]})
    monkeypatch.setattr(llm.requests,"post",lambda *a,**kw:calls.append(kw["json"]) or Response(response))
    report=run()
    report.assumptions.update(full_briefing=True,essential_briefing=True,public_operational_context={
        ACER:{"status":"available","unit":"€/MWh","values":{
            "eu":{"status":"available","value":83.55,"period":"2026-12-04"},
            "benchmark":{"status":"available","value":1.97,"period":"2026-12-03"}}}})
    model=llm.CompatibleReasoner(PRIMARY,reserve=lambda:reserved.append(True) or True,
                               synthesis_cache=cache,economical=True)
    if accepted:
        narrative,_=model.summarize(report)
        assert text in narrative and report.ai_sections[0]["references"]==["src:"+ACER]
        assert len(cache.items)==1 and model.validation_rejections==0
    else:
        with pytest.raises(InvalidSynthesis,match="Seconda richiesta"):model.summarize(report)
        assert not cache.items and not model.last_sections
        assert model.validation_rejections==model.same_provider_repair_skipped==1
    assert len(calls)==len(reserved)==model.calls==1
    assert calls[0]["max_completion_tokens"]==1536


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


def test_full_observation_rejection_repairs_once_with_scoped_references(monkeypatch):
    calls=[]
    def post(url,**kwargs):
        calls.append(kwargs["json"])
        return Response(OBS_BAD if len(calls)==1 else OBS_GOOD)
    monkeypatch.setattr(llm.requests,"post",post)
    report=observation_report()
    report.assumptions['essential_briefing']=False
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
    report=observation_report();report.assumptions['essential_briefing']=False
    with pytest.raises(InvalidSynthesis):model.summarize(report)
    assert len(calls)==2 and model.last_sections==[]


def test_observation_repair_respects_internal_budget(monkeypatch):
    calls=[]
    budget=iter((True,False))
    monkeypatch.setattr(llm.requests,"post",lambda *a,**kw:calls.append(1) or Response(OBS_BAD))
    model=llm.CompatibleReasoner(PRIMARY,reserve=lambda:next(budget))
    report=observation_report();report.assumptions['essential_briefing']=False
    with pytest.raises(ModelUnavailable,match="Quota interna"):model.summarize(report)
    assert len(calls)==1


def test_essential_observation_rejection_never_repeats_remote_request(monkeypatch):
    calls=[]
    def post(*args,**kw):
        calls.append(kw['json'])
        if len(calls)>1:pytest.fail('A repair would consume quota and reproduce the reported 429')
        return Response(OBS_BAD)
    monkeypatch.setattr(llm.requests,'post',post)
    model=llm.CompatibleReasoner(PRIMARY,reserve=lambda:True)
    report=observation_report()
    with pytest.raises(InvalidSynthesis,match='Seconda richiesta'):
        model.summarize(report)
    record_run(report,model)
    assert len(calls)==1 and model.last_sections==[]
    assert model.usage_summary()['same_provider_repair_skipped']==1
    assert report.assumptions[KEY]['attempts'][0]['validation_code']=='observation'
    assert report.assumptions[KEY]['accepted'] is None


def forecast_report(period,grain='monthly'):
    report=run()
    report.source=report.source.model_copy(update={'grain':grain})
    report.assumptions.update(full_briefing=True,essential_briefing=True,briefing_gas_day='2026-12-01')
    report.results[Agent.FORECAST]=Result(agent=Agent.FORECAST,
        summary='Previsione 69.470,9 GWh. Scarto tra disponibilità contabile e consumo osservato: 0 GWh. Residuo osservato: -2.560,3 GWh.',
        values={'forecast':{'model':'Seasonal naive','points':[{'period':period,'estimate':69470.8625,
                'lower_80':66668.9935,'upper_80':75666.6887}]}},
        evidence=[Citation(document='Fonte osservata di partenza',evidence='Serie storica del modello.')])
    return report


def synthesis_input(body):
    return json.loads('{'+body['messages'][-1]['content'].split('\n{',1)[1])


@pytest.mark.parametrize('period,grain',[('2026-11-01','monthly'),('2026-11-30','daily')])
def test_essential_briefing_excludes_past_forecast_and_mixed_observed_diagnostics(monkeypatch,period,grain):
    calls=[];report=forecast_report(period,grain)
    original=report.results[Agent.FORECAST].model_dump()
    def post(url,**kw):
        body=kw['json'];calls.append(body);data=synthesis_input(body)
        item=data['verified_tool_results'][Agent.FORECAST.value]
        assert item['projection']['points']==[]
        assert 'consumo osservato' not in item['summary'] and '0 GWh' not in item['summary']
        assert item['projection']['kind']=='forecast'
        code=next(k for k,v in data['reference_ids'].items() if v==Agent.FORECAST.value)
        return Response(json.dumps({'sections':[{'id':'balancing','text':'Previsione del periodo operativo non disponibile.','references':[code]}]}))
    monkeypatch.setattr(llm.requests,'post',post)
    model=llm.CompatibleReasoner(PRIMARY,reserve=lambda:True)
    answer,_=model.summarize(report)
    assert 'non disponibile' in answer and len(calls)==1
    assert report.results[Agent.FORECAST].model_dump()==original
    assert model.usage_summary().get('validation_rejections',0)==0


@pytest.mark.parametrize('period,grain',[('2026-12-01','monthly'),('2026-12-02','daily')])
def test_essential_current_forecast_retains_numbers_units_and_projection_kind(monkeypatch,period,grain):
    report=forecast_report(period,grain)
    unit='GWh/mese' if grain=='monthly' else 'GWh/giorno gas'
    def post(url,**kw):
        data=synthesis_input(kw['json']);item=data['verified_tool_results'][Agent.FORECAST.value]
        assert item['projection']['points'][0]['period']==period
        assert item['projection']['unit']==unit
        code=next(k for k,v in data['reference_ids'].items() if v==Agent.FORECAST.value)
        return Response(json.dumps({'sections':[{'id':'balancing','text':f'Previsione per {period}: 69.470,9 {unit}.','references':[code]}]}))
    monkeypatch.setattr(llm.requests,'post',post)
    model=llm.CompatibleReasoner(PRIMARY,reserve=lambda:True)
    answer,_=model.summarize(report)
    assert 'Previsione' in answer and model.calls==1


def test_essential_current_forecast_still_cannot_be_promoted_to_observed(monkeypatch):
    report=forecast_report('2026-12-01')
    def post(url,**kw):
        data=synthesis_input(kw['json'])
        code=next(k for k,v in data['reference_ids'].items() if v==Agent.FORECAST.value)
        return Response(json.dumps({'sections':[{'id':'balancing','text':'Consumo osservato: 69.470,9 GWh/mese.','references':[code]}]}))
    monkeypatch.setattr(llm.requests,'post',post)
    model=llm.CompatibleReasoner(PRIMARY,reserve=lambda:True)
    with pytest.raises(InvalidSynthesis):model.summarize(report)
    assert model.calls==1 and model.last_sections==[]


def test_essential_observation_rejection_can_use_already_authorized_alternate(monkeypatch):
    calls=[]
    def post(url,**kw):
        calls.append(url)
        return Response(OBS_BAD if url==PRIMARY.endpoint else OBS_GOOD)
    monkeypatch.setattr(llm.requests,'post',post)
    model=llm.CompatibleReasoner(PRIMARY,reserve=lambda:True,fallback=ROUTER,free_only=True)
    answer,_=model.summarize(observation_report())
    assert 'Stima' in answer and calls==[PRIMARY.endpoint,ROUTER.endpoint]
    assert model.usage_summary().get('same_provider_repair_skipped',0)==0


@pytest.mark.parametrize('period,grain,question',[
    ('2026-11-21','daily','Previsione per il 21/11/2026'),
    ('2026-11-01','monthly','Bollettino per novembre 2026'),
])
def test_essential_explicit_historical_period_keeps_requested_projection(monkeypatch,period,grain,question):
    report=forecast_report(period,grain);report.question=question
    def post(url,**kw):
        data=synthesis_input(kw['json'])
        assert data['verified_tool_results'][Agent.FORECAST.value]['projection']['points'][0]['period']==period
        code=next(k for k,v in data['reference_ids'].items() if v==Agent.FORECAST.value)
        return Response(json.dumps({'sections':[{'id':'balancing','text':'Previsione del periodo richiesto, non un consuntivo.','references':[code]}]}))
    monkeypatch.setattr(llm.requests,'post',post)
    assert llm.CompatibleReasoner(PRIMARY,reserve=lambda:True).summarize(report)[0]
