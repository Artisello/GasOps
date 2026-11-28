from datetime import date
import json

import pytest

from gasops_app import provider_resilience as r
from gasops_app.llm import CompatibleReasoner,LLMConfig
from gasops_app.models import Agent,Result,Citation
from gasops_app.supervisor import ModelUnavailable


CONFIG=LLMConfig("openai/gpt-oss-120b","https://api.groq.com/openai/v1","test-resilience-key")
OTHER=LLMConfig(CONFIG.model,CONFIG.base_url,"other-resilience-key")
RESULT=Result(agent=Agent.MARKET,summary="Consumo 100 GWh",evidence=[Citation(document="Fixture",evidence="100 GWh")])
GOOD=json.dumps({"interpretation":"Consumo 100 GWh.","references":["market_intelligence"]})


@pytest.fixture(autouse=True)
def reset(monkeypatch):
    monkeypatch.setattr(r,"_state",r.OrderedDict())


@pytest.mark.parametrize("value,seconds",[("2m59.56s",180),("7.66s",8),("2",2),
    ("1h2m3s",3723),("NaN",None),("-1",None),("bad",None),("999999",86400)])
def test_header_duration(value,seconds):
    assert r.duration(value)==seconds


def test_cooldown_shared_without_extra_request_or_reservation(monkeypatch):
    now=[100.]
    monkeypatch.setattr(r,"monotonic",lambda:now[0])
    calls=[];reservations=[]
    class Response:
        status_code=429
        headers={"Retry-After":"120","x-ratelimit-remaining-tokens":"0",
                 "x-ratelimit-reset-tokens":"45s"}
        def __enter__(self):return self
        def __exit__(self,*args):pass
    def post(*args,**kwargs):
        calls.append(True)
        return Response()
    def reserve():
        reservations.append(True)
        return True
    monkeypatch.setattr("gasops_app.llm.requests.post",post)
    for _ in range(2):
        model=CompatibleReasoner(CONFIG,reserve=reserve)
        with pytest.raises(ModelUnavailable,match="Pausa Groq"):
            model.interpret("Consumo?",{Agent.MARKET:RESULT})
    assert len(calls)==len(reservations)==1 and model.calls==0
    assert model.usage_summary()["provider_blocked"]==1
    assert not r.snapshot(OTHER)
    now[0]=220.
    assert r.snapshot(CONFIG)["cooldown_seconds"]==0


def test_success_does_not_cancel_known_cooldown():
    r.observe(CONFIG,429,{"retry-after":"20"},now=100)
    r.observe(CONFIG,200,{"x-ratelimit-remaining-tokens":"100"},now=101)
    assert r.snapshot(CONFIG,now=102)["cooldown_seconds"]==18


def test_zero_budget_from_success_and_unknown_retry():
    r.observe(CONFIG,200,{"x-ratelimit-remaining-requests":"0","x-ratelimit-reset-requests":"2h"},now=100)
    assert r.snapshot(CONFIG,now=100)["cooldown_seconds"]==7200
    r.observe(OTHER,429,{"retry-after":"untrusted secret"},now=100)
    assert r.snapshot(OTHER,now=100)["cooldown_seconds"]==60
    assert "secret" not in repr(r.snapshot(OTHER,now=100))


def test_cache_exact_evidence_only_and_isolated(monkeypatch):
    cache=r.SynthesisCache()
    calls=[]
    def chat(self,*args,**kwargs):
        calls.append(True)
        return {"content":GOOD}
    monkeypatch.setattr(CompatibleReasoner,"_chat",chat)
    def ask(cache,question="Consumo?",config=CONFIG):
        model=CompatibleReasoner(config,synthesis_cache=cache)
        result=model.interpret(question,{Agent.MARKET:RESULT},as_of=date(2026,11,28))
        return model,result
    first,answer=ask(cache)
    second,repeated=ask(cache)
    assert repeated==answer and len(calls)==1
    assert second.usage_summary()["synthesis_cache_hits"]==1 and second.calls==0
    ask(cache,"Altro quesito?")
    ask(cache,config=OTHER)
    ask(r.SynthesisCache())
    assert len(calls)==4


def test_invalid_synthesis_not_cached(monkeypatch):
    cache=r.SynthesisCache()
    calls=[]
    def chat(self,*args,**kwargs):
        calls.append(True)
        return {"content":"not-json"}
    monkeypatch.setattr(CompatibleReasoner,"_chat",chat)
    for _ in range(2):
        model=CompatibleReasoner(CONFIG,synthesis_cache=cache)
        with pytest.raises(ModelUnavailable):
            model.interpret("Consumo?",{Agent.MARKET:RESULT})
    assert len(calls)==2 and not cache.items


def test_cache_ttl_and_limit():
    cache=r.SynthesisCache()
    for i in range(9):cache.put(str(i),GOOD,now=100)
    assert len(cache.items)==8 and cache.get("0",now=101) is None
    assert cache.get("8",now=399)==GOOD and cache.get("8",now=400) is None


def test_narrow_summary_budget(monkeypatch):
    from gasops_app.llm import SYNTHESIS_SYSTEM
    bodies=[]
    class Response:
        status_code=200
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def iter_content(self,**kwargs):
            yield json.dumps({"choices":[{"message":{"content":GOOD}}]}).encode()
    def post(*args,**kwargs):
        bodies.append(kwargs["json"])
        return Response()
    monkeypatch.setattr("gasops_app.llm.requests.post",post)
    model=CompatibleReasoner(CONFIG)
    model._chat([{"role":"system","content":SYNTHESIS_SYSTEM},
                 {"role":"user","content":"Rispondi in 2–4 frasi:\n{\"verified_tool_results\":{}}"}])
    assert bodies[0]["max_completion_tokens"]==1536
    assert model.usage_summary()["completion_budget"]==1536
