import json
import pytest
from gasops_app import llm,provider_resilience as r
from gasops_app.models import Agent,Result,Citation
from gasops_app.supervisor import ModelUnavailable

PRIMARY=llm.LLMConfig("openai/gpt-oss-120b","https://api.groq.com/openai/v1","primary-key")
GEMINI=llm.LLMConfig(llm.GEMINI_MODEL,llm.GEMINI_URL,"gemini-fixture")
ROUTER=llm.LLMConfig(llm.OPENROUTER_MODEL,llm.OPENROUTER_URL,"router-fixture")
RESULT=Result(agent=Agent.MARKET,summary="Consumo 100 GWh",evidence=[Citation(document="Fixture",evidence="100 GWh")])
SETTINGS={"GASOPS_LLM_FREE_ONLY":"true","GEMINI_API_KEY":GEMINI.api_key,"OPENROUTER_API_KEY":ROUTER.api_key,
          "GASOPS_GEMINI_SOLE_DEVELOPER_NO_BILLING":"true","GASOPS_OPENROUTER_NO_CREDITS":"true",
          "GASOPS_ALLOW_PAID_LLM":"false"}

@pytest.fixture(autouse=True)
def reset(monkeypatch):
    monkeypatch.setattr(r,"_state",r.OrderedDict())

@pytest.mark.parametrize("profile,expected",[("private_demo",(GEMINI,ROUTER)),("private_workbench",(GEMINI,ROUTER)),("public_demo",(ROUTER,))])
def test_free_chain_and_developer_guard(monkeypatch,profile,expected):
    monkeypatch.setenv("GASOPS_PROFILE",profile)
    assert llm.free_only_configuration(PRIMARY,SETTINGS)==expected
    assert llm.free_only_configuration(PRIMARY,{**SETTINGS,"GASOPS_GEMINI_SOLE_DEVELOPER_NO_BILLING":"false"})==(ROUTER,)
    assert llm.free_only_configuration(PRIMARY,{**SETTINGS,"GASOPS_GEMINI_SOLE_DEVELOPER_NO_BILLING":"false","GASOPS_OPENROUTER_NO_CREDITS":"false"})==()

class Response:
    def __init__(self,status,cost=0):
        self.status_code=status
        self.headers={"Retry-After":"120"} if status==429 else {}
        self.cost=cost
    def __enter__(self):return self
    def __exit__(self,*args):pass
    def iter_content(self,**kwargs):
        yield json.dumps({"choices":[{"message":{"content":json.dumps({"interpretation":"Consumo 100 GWh.","references":["market_intelligence"]})}}],"usage":{"cost":self.cost}}).encode()

def test_three_provider_chain_zero_price_and_shared_budget(monkeypatch):
    calls=[];reserved=[]
    def post(url,**kw):
        calls.append((url,kw))
        return Response(200 if url==ROUTER.endpoint else 429)
    monkeypatch.setattr(llm.requests,"post",post)
    reasoner=llm.CompatibleReasoner(PRIMARY,reserve=lambda:reserved.append(1) or True,fallback=(GEMINI,ROUTER),free_only=True)
    assert "100 GWh" in reasoner.interpret("Consumo?",{Agent.MARKET:RESULT})[0]
    assert [url for url,_ in calls]==[PRIMARY.endpoint,GEMINI.endpoint,ROUTER.endpoint]
    assert [kw["headers"]["Authorization"] for _,kw in calls]==["Bearer "+c.api_key for c in (PRIMARY,GEMINI,ROUTER)]
    assert calls[-1][1]["json"]["model"]=="openrouter/free"
    assert calls[-1][1]["json"]["provider"]["max_price"]=={"prompt":0,"completion":0,"request":0,"image":0}
    assert reasoner.label==ROUTER.model and len(reserved)==reasoner.calls==3
    assert reasoner.usage_summary()["fallback_attempts"]==2
    with pytest.raises(ModelUnavailable):reasoner.interpret("Consumo?",{Agent.MARKET:RESULT})
    assert len(calls)==3

def test_paid_model_and_unexpected_cost_rejected(monkeypatch):
    paid=llm.LLMConfig("openrouter/auto",llm.OPENROUTER_URL,"router-fixture")
    with pytest.raises(ValueError):llm.CompatibleReasoner(PRIMARY,reserve=lambda:True,fallback=paid,free_only=True)
    monkeypatch.setattr(llm.requests,"post",lambda url,**kw:Response(429) if url==PRIMARY.endpoint else Response(200,cost=.01))
    reasoner=llm.CompatibleReasoner(PRIMARY,reserve=lambda:True,fallback=(ROUTER,),free_only=True)
    with pytest.raises(ModelUnavailable,match="costo inatteso"):reasoner.interpret("Consumo?",{Agent.MARKET:RESULT})

def test_paid_primary_is_blocked_even_if_paid_flag_true():
    with pytest.raises(ValueError,match="Free Only"):
        llm.configuration({"GASOPS_LLM_FREE_ONLY":"true","GASOPS_ALLOW_PAID_LLM":"true",
                           "GASOPS_LLM_URL":"https://example.com/v1","GASOPS_LLM_MODEL":"paid","GASOPS_LLM_API_KEY":"test"})
