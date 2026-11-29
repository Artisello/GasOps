import json
import pytest
from gasops_app.llm import CompatibleReasoner,LLMConfig
from gasops_app.models import Agent,Result,Citation
from gasops_app.ai_response import briefing_schema,InvalidSynthesis
from gasops_app import provider_resilience as r

CONFIG=LLMConfig("openai/gpt-oss-120b","https://api.groq.com/openai/v1","schema-fixture")
RESULT=Result(agent=Agent.MARKET,summary="Consumo 100 GWh",evidence=[Citation(document="Fixture",evidence="100 GWh")])

@pytest.fixture(autouse=True)
def reset(monkeypatch):
    monkeypatch.setattr(r,"_state",r.OrderedDict())

@pytest.mark.parametrize("repair",[False,True])
def test_closed_enum_exact_current_catalog(repair):
    schema=briefing_schema({"A1":"market_intelligence","S1":"src:AGSI+"},("summary","supply"),repair=repair)["json_schema"]
    assert schema["strict"]
    root=schema["schema"]
    assert root["additionalProperties"] is False
    props=root["properties"] if repair else root["properties"]["sections"]["items"]["properties"]
    assert props["references"]["items"]["enum"]==["A1","S1"]
    if not repair:assert props["id"]["enum"]==["summary","supply"]

def test_unknown_reference_still_rejected_and_schema_not_reused(monkeypatch):
    bodies=[]
    content={"sections":[{"id":"summary","text":"Consumo 100 GWh.","references":["S99"]}]}
    class Response:
        status_code=200
        headers={}
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def iter_content(self,**kwargs):
            yield json.dumps({"choices":[{"message":{"content":json.dumps(content)}}]}).encode()
    monkeypatch.setattr("gasops_app.llm.requests.post",lambda url,**kw:bodies.append(kw["json"]) or Response())
    reasoner=CompatibleReasoner(CONFIG)
    context={"AGSI+":{"source":"GIE","status":"available","values":{"stock_twh":70}}}
    with pytest.raises(InvalidSynthesis,match="riferimenti non verificabili"):
        reasoner.interpret("Bollettino",{Agent.MARKET:RESULT},context=context,executive=True)
    assert reasoner.last_sections==[] and reasoner._briefing_schema is None
    content["sections"][0]["references"]=["A1"]
    answer,_=reasoner.interpret("Bollettino",{Agent.MARKET:RESULT},executive=True)
    assert "100 GWh" in answer
    for body,expected in zip(bodies,(["A1","S1"],["A1"]),strict=True):
        assert body["response_format"]["json_schema"]["schema"]["properties"]["sections"]["items"]["properties"]["references"]["items"]["enum"]==expected

def test_other_provider_keeps_compatible_prompt(monkeypatch):
    bodies=[]
    class Response:
        status_code=200
        headers={}
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def iter_content(self,**kwargs):
            yield json.dumps({"choices":[{"message":{"content":json.dumps({"interpretation":"Consumo 100 GWh.","references":["A1"]})}}]}).encode()
    monkeypatch.setattr("gasops_app.llm.requests.post",lambda url,**kw:bodies.append(kw["json"]) or Response())
    other=LLMConfig("fixture","https://example.com/v1","other")
    CompatibleReasoner(other).interpret("Bollettino",{Agent.MARKET:RESULT},executive=True,repair=True)
    assert "response_format" not in bodies[0]
    assert "Codici ammessi in references (lista chiusa): A1." in bodies[0]["messages"][-1]["content"]
