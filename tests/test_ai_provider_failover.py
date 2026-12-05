import json
import pytest
import requests

from gasops_app.llm import CompatibleReasoner,LLMConfig,fallback_configuration
from gasops_app import provider_resilience as r
from gasops_app.models import Agent,Result,Citation
from gasops_app.supervisor import ModelUnavailable

PRIMARY=LLMConfig("openai/gpt-oss-120b","https://api.groq.com/openai/v1","primary-key")
SECOND=LLMConfig("backup-model","https://secondary.example/v1","backup-key")
RESULT=Result(agent=Agent.MARKET,summary="Consumo 100 GWh",evidence=[Citation(document="Fixture",evidence="100 GWh")])
GOOD=json.dumps({"interpretation":"Consumo 100 GWh.","references":["market_intelligence"]})

@pytest.fixture(autouse=True)
def reset(monkeypatch):
    monkeypatch.setattr(r,"_state",r.OrderedDict())

class Response:
    def __init__(self,status,content=GOOD):
        self.status_code=status
        self.headers={"Retry-After":"120"} if status==429 else {}
        self.content=content
    def __enter__(self):return self
    def __exit__(self,*args):pass
    def iter_content(self,**kwargs):
        yield json.dumps({"choices":[{"message":{"content":self.content}}]}).encode()

@pytest.mark.parametrize("failure",[429,503,"timeout","connection","cooldown"])
def test_failover_preserves_evidence_and_reservation(monkeypatch,failure):
    calls=[];reservations=[]
    if failure=="cooldown":r.observe(PRIMARY,429,{"Retry-After":"120"})
    def post(url,**kwargs):
        calls.append((url,kwargs))
        if url==PRIMARY.endpoint:
            if failure=="timeout":raise requests.Timeout()
            if failure=="connection":raise requests.ConnectionError()
            return Response(failure)
        return Response(200)
    monkeypatch.setattr("gasops_app.llm.requests.post",post)
    reasoner=CompatibleReasoner(PRIMARY,reserve=lambda:reservations.append(True) or True,fallback=SECOND)
    result=reasoner.interpret("Consumo?",{Agent.MARKET:RESULT})
    assert "100 GWh" in result[0]
    assert len(calls)==len(reservations)==(1 if failure=="cooldown" else 2)
    assert calls[-1][0]==SECOND.endpoint and calls[-1][1]["headers"]["Authorization"]=="Bearer backup-key"
    assert calls[-1][1]["json"]["model"]==SECOND.model
    if len(calls)==2:
        assert calls[0][1]["json"]["messages"]==calls[1][1]["json"]["messages"]
        assert calls[0][1]["headers"]["Authorization"]=="Bearer primary-key"
    assert reasoner.label==SECOND.model and reasoner.config==PRIMARY
    assert reasoner.usage_summary()["fallback_attempts"]==1

@pytest.mark.parametrize("status",[400,401,403,404,402])
def test_permanent_error_never_switches(monkeypatch,status):
    calls=[]
    monkeypatch.setattr("gasops_app.llm.requests.post",lambda url,**kw:calls.append(url) or Response(status))
    reasoner=CompatibleReasoner(PRIMARY,reserve=lambda:True,fallback=SECOND)
    with pytest.raises(ModelUnavailable):reasoner.interpret("Consumo?",{Agent.MARKET:RESULT})
    assert calls==[PRIMARY.endpoint]

def test_budget_denial_stops_both(monkeypatch):
    monkeypatch.setattr("gasops_app.llm.requests.post",lambda *a,**kw:pytest.fail("Unexpected network"))
    reasoner=CompatibleReasoner(PRIMARY,reserve=lambda:False,fallback=SECOND)
    with pytest.raises(ModelUnavailable,match="Quota interna"):reasoner.interpret("Consumo?",{Agent.MARKET:RESULT})
    assert reasoner.calls==0

def test_second_provider_also_limited_and_no_more_calls(monkeypatch):
    calls=[]
    monkeypatch.setattr("gasops_app.llm.requests.post",lambda url,**kw:calls.append(url) or Response(429))
    reasoner=CompatibleReasoner(PRIMARY,reserve=lambda:True,fallback=SECOND)
    for _ in range(2):
        with pytest.raises(ModelUnavailable):reasoner.interpret("Consumo?",{Agent.MARKET:RESULT})
    assert calls==[PRIMARY.endpoint,SECOND.endpoint]
    assert r.snapshot(SECOND)["cooldown_seconds"]>0

def test_invalid_fallback_synthesis_not_accepted(monkeypatch):
    monkeypatch.setattr("gasops_app.llm.requests.post",lambda url,**kw:Response(503) if url==PRIMARY.endpoint else Response(200,"not-json"))
    reasoner=CompatibleReasoner(PRIMARY,reserve=lambda:True,fallback=SECOND,synthesis_cache=r.SynthesisCache())
    with pytest.raises(ModelUnavailable):reasoner.interpret("Consumo?",{Agent.MARKET:RESULT})
    assert not reasoner.synthesis_cache.items

def test_no_failover_for_other_tasks(monkeypatch):
    calls=[]
    monkeypatch.setattr("gasops_app.llm.requests.post",lambda url,**kw:calls.append(url) or Response(503))
    reasoner=CompatibleReasoner(PRIMARY,reserve=lambda:True,fallback=SECOND)
    with pytest.raises(ModelUnavailable):reasoner.select_public_sources("Gas?")
    assert calls==[PRIMARY.endpoint]

def test_configuration_explicit_cost_and_distinct_credentials(monkeypatch):
    for name in ("GASOPS_LLM_FALLBACK_ENABLED","GASOPS_ALLOW_PAID_LLM"):
        monkeypatch.delenv(name,raising=False)
    assert fallback_configuration(PRIMARY,{}) is None
    settings={"GASOPS_LLM_FALLBACK_ENABLED":"true","GASOPS_ALLOW_PAID_LLM":"true",
              "GASOPS_LLM_FALLBACK_URL":SECOND.base_url,"GASOPS_LLM_FALLBACK_MODEL":SECOND.model,
              "GASOPS_LLM_FALLBACK_API_KEY":SECOND.api_key}
    assert fallback_configuration(PRIMARY,settings)==SECOND
    for changes in ({"GASOPS_ALLOW_PAID_LLM":"false"},{"GASOPS_LLM_FALLBACK_URL":PRIMARY.base_url},
                    {"GASOPS_LLM_FALLBACK_API_KEY":PRIMARY.api_key},{"GASOPS_LLM_FALLBACK_API_KEY":"gsk_wrong"},
                    {"GASOPS_LLM_FALLBACK_URL":"http://secondary.example/v1"}):
        with pytest.raises(ValueError):fallback_configuration(PRIMARY,{**settings,**changes})
