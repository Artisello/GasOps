from datetime import datetime,timezone
import pytest
from gasops_app.models import Agent,Finding,Kind,Origin,Result,Run,Citation
from gasops_app.supervisor import Arguments,Call,Tool,execute,TRACE_KEY
from gasops_app.assistant_sources import PRICE

NOW=datetime(2026,11,29,tzinfo=timezone.utc)

def run():
    return Run(question="Fixture",source=Origin(name="Fixture",kind=Kind.HISTORICAL,grain="daily",fields=(),
        description="fixture",retrieved_at=NOW),input_sha256="fixture",assumptions={})

class Model:
    label="fixture"
    def __init__(self):self.calls=0
    def route(self,*args):pytest.fail("Unexpected routing")
    def review(self,*args):pytest.fail("Unexpected review")
    def summarize(self,report):
        self.calls+=1
        return "Risultato da verificare.",[next(a for a,r in report.results.items() if r.status in ("completed","review"))]

def tool(agent,fn):
    return Tool("fixture",Arguments,lambda _:fn())

def result(agent,status="completed",**values):
    return Result(agent=agent,status=status,summary="fixture",values=values,evidence=[Citation(document="fixture",evidence="fixture")])

def invoke(report,tools,agents,model=None,validate=lambda _:[]):
    return execute(report,tools,[Call(a,Arguments()) for a in agents],set(agents),validate,lambda _:None,model,planned_only=True)

@pytest.mark.parametrize("status,values,reason",[
    ("failed",{},"quality_unavailable"),("unavailable",{},"quality_unavailable"),
    ("review",{"usable_demand_periods":0},"no_usable_demand"),
])
def test_bad_quality_blocks_dependent_tools_but_not_independent(status,values,reason):
    tools={Agent.QUALITY:tool(Agent.QUALITY,lambda:result(Agent.QUALITY,status,**values)),
           Agent.FORECAST:tool(Agent.FORECAST,lambda:pytest.fail("Unusable series must not be fitted")),
           Agent.SETTLEMENT:tool(Agent.SETTLEMENT,lambda:result(Agent.SETTLEMENT))}
    r=invoke(run(),tools,[Agent.FORECAST,Agent.SETTLEMENT])
    trace=r.assumptions[TRACE_KEY]
    assert r.results[Agent.FORECAST].status=="skipped"
    assert r.steps[Agent.FORECAST].started_at is None
    assert trace["blocked_agents"]=={Agent.FORECAST.value:reason}
    assert r.results[Agent.SETTLEMENT].status=="completed"
    assert trace["executed_agents"]==[Agent.QUALITY.value,Agent.SETTLEMENT.value]

def test_review_with_usable_data_remains_eligible():
    tools={Agent.QUALITY:tool(Agent.QUALITY,lambda:result(Agent.QUALITY,"review",usable_demand_periods=5)),
           Agent.MARKET:tool(Agent.MARKET,lambda:result(Agent.MARKET))}
    model=Model()
    r=invoke(run(),tools,[Agent.MARKET],model)
    assert r.results[Agent.MARKET].status=="completed" and model.calls==1
    assert r.assumptions[TRACE_KEY]["synthesis"]=="accepted"

def test_missing_quality_and_no_evidence_skip_synthesis():
    model=Model()
    r=invoke(run(),{Agent.MARKET:tool(Agent.MARKET,lambda:pytest.fail("Missing quality gate"))},[Agent.MARKET],model)
    assert model.calls==0 and r.mode=="Deterministic fallback"
    assert r.assumptions[TRACE_KEY]["blocked_agents"]=={Agent.MARKET.value:"quality_missing"}
    assert r.assumptions[TRACE_KEY]["synthesis"]=="blocked_no_evidence"

@pytest.mark.parametrize("raises",[False,True])
def test_independent_conflict_or_exception_prevents_model_call(raises):
    model=Model()
    def validate(_):
        if raises:raise ValueError("private diagnostic")
        return [Finding(id="conflict",title="Conflict",severity="high",detail="Mismatch",category="Validazione indipendente")]
    r=invoke(run(),{Agent.SETTLEMENT:tool(Agent.SETTLEMENT,lambda:result(Agent.SETTLEMENT))},[Agent.SETTLEMENT],model,validate)
    assert model.calls==0 and r.interpretation is None
    assert r.mode=="Deterministic fallback"
    assert r.assumptions[TRACE_KEY]["validation"]==("failed" if raises else "conflict")
    assert r.assumptions[TRACE_KEY]["synthesis"]=="blocked_validation"
    assert (r.validated_at is None)==raises
    assert "private diagnostic" not in repr(r.model_dump())

def test_usable_public_only_lookup_still_eligible():
    report=run()
    report.assumptions["public_operational_context"]={PRICE:{"status":"available","value":40,"unit":"€/MWh","period":"2026-10-01"}}
    class PublicModel(Model):
        def summarize(self,report):
            self.calls+=1
            report.ai_sections=[{"references":["src:"+PRICE]}]
            return "Riferimento mensile.",[]
    model=PublicModel()
    r=invoke(report,{},[],model)
    assert model.calls==1 and r.mode=="LLM-assisted"
