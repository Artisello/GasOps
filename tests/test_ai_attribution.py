import json
from datetime import datetime,timezone
import pytest
from gasops_app import llm,provider_resilience as r
from gasops_app.models import Agent,Result,Citation,Run,Origin,Kind
from gasops_app.ai_attribution import KEY,record_run,mode_label,attempts_label

PRIMARY=llm.LLMConfig("openai/gpt-oss-120b","https://api.groq.com/openai/v1","primary-secret")
ROUTER=llm.LLMConfig(llm.OPENROUTER_MODEL,llm.OPENROUTER_URL,"router-secret")
RESULT=Result(agent=Agent.MARKET,summary="Consumo 100 GWh",evidence=[Citation(document="Fixture",evidence="100 GWh")])

@pytest.fixture(autouse=True)
def reset(monkeypatch):
    monkeypatch.setattr(r,"_state",r.OrderedDict())

class Response:
    def __init__(self,status,invalid=False):
        self.status_code=status
        self.headers={"Retry-After":"120"} if status==429 else {}
        self.invalid=invalid
    def __enter__(self):return self
    def __exit__(self,*args):pass
    def iter_content(self,**kwargs):
        yield json.dumps({"model":"vendor/model-free","choices":[{"message":{"content":json.dumps({"interpretation":"Consumo 100 GWh.","references":["S99" if self.invalid else "market_intelligence"]})}}]}).encode()

def run():
    return Run(question="Consumo?",source=Origin(name="Fixture",kind=Kind.SYNTHETIC,grain="daily",fields=(),description="fixture",retrieved_at=datetime(2026,11,29,tzinfo=timezone.utc)),
               input_sha256="fixture",assumptions={})

@pytest.mark.parametrize("invalid",[False,True])
def test_actual_provider_and_rejected_response(monkeypatch,invalid):
    monkeypatch.setattr(llm.requests,"post",lambda url,**kw:Response(429) if url==PRIMARY.endpoint else Response(200,invalid))
    model=llm.CompatibleReasoner(PRIMARY,reserve=lambda:True,fallback=ROUTER,free_only=True)
    report=run()
    if invalid:
        from gasops_app.ai_response import InvalidSynthesis
        with pytest.raises(InvalidSynthesis):model.interpret("Consumo?",{Agent.MARKET:RESULT})
        report.mode="Deterministic fallback"
    else:
        report.interpretation,_=model.interpret("Consumo?",{Agent.MARKET:RESULT})
        report.mode="LLM-assisted"
    record_run(report,model)
    trace=report.assumptions[KEY]
    assert [a["provider"] for a in trace["attempts"]]==["Groq","OpenRouter"]
    assert trace["attempts"][0]["http_status"]==429
    assert "secret" not in json.dumps(trace)
    assert "Groq (errore HTTP 429)" in attempts_label(report)
    if invalid:
        assert trace["accepted"] is None and mode_label(report).startswith("Calcoli locali")
    else:
        assert mode_label(report)=="AI · OpenRouter · vendor/model-free"
        assert trace["accepted"]["requested_model"]=="openrouter/free"

def test_cooldown_does_not_claim_call(monkeypatch):
    r.observe(PRIMARY,429,{"Retry-After":"120"})
    monkeypatch.setattr(llm.requests,"post",lambda *a,**kw:pytest.fail("Unexpected call"))
    model=llm.CompatibleReasoner(PRIMARY,reserve=lambda:True)
    from gasops_app.supervisor import ModelUnavailable
    with pytest.raises(ModelUnavailable):model.interpret("Consumo?",{Agent.MARKET:RESULT})
    report=run()
    report.mode="Deterministic fallback"
    record_run(report,model)
    assert report.assumptions[KEY]["attempts"][0]["sent"] is False
    assert "in pausa" in attempts_label(report)

def test_old_report_never_guesses_provider():
    report=run()
    report.mode="LLM-assisted"
    report.interpretation="Old answer"
    report.model="openrouter/free"
    assert "provider non registrato" in mode_label(report)
