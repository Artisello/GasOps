from copy import deepcopy
import json
import pytest
from gasops_app.ai_response import deduplicate_synthesis_evidence,model_context,verify_measurements,InvalidSynthesis
from gasops_app.assistant_sources import MONTHLY,PRICE
from gasops_app.llm import CompatibleReasoner,LLMConfig
from gasops_app.models import Agent,Result,Citation

QUOTE={"source":"ARERA","status":"available","period":"2026-10-01","grain":"mese",
       "unit":"€/MWh","value":88.3585,"limitation":"Riferimento mensile, non spot."}
REF={"document":"Eurostat","page":None,"section":None,"support":"Consumo 100 GWh."}

def context():
    return {MONTHLY:{"source":"Eurostat","status":"available","period":"2026-10-01",
                     "grain":"mese","unit":"GWh/mese","values":{"demand_gwh":100},"price":deepcopy(QUOTE)},
            PRICE:deepcopy(QUOTE)}

def test_exact_duplicates_removed_without_mutation():
    original=context();tools={"market_intelligence":{"status":"completed","summary":"Consumo 100 GWh.",
                                                     "sources":[REF,deepcopy(REF)]}}
    before=deepcopy((tools,original))
    a,p=deduplicate_synthesis_evidence(tools,model_context(original))
    assert "price" not in p[MONTHLY] and p[PRICE]==QUOTE
    assert a["market_intelligence"]["sources"]==[REF]
    assert (tools,original)==before
    assert len(json.dumps([a,p]))<len(json.dumps([tools,original]))
    assert set(p)==set(original)

@pytest.mark.parametrize("difference",[{"period":"2026-09-01"},{"value":80},{"status":"partial"},
                                         {"limitation":"Edizione diversa"},{"acquired":"2026-11-29T04:00:00Z"}])
def test_distinct_observations_are_not_collapsed(difference):
    original=context();original[MONTHLY]["price"].update(difference)
    _,p=deduplicate_synthesis_evidence({},model_context(original))
    assert p[MONTHLY]["price"]==original[MONTHLY]["price"]

def test_distinct_document_editions_remain():
    second={**REF,"page":2}
    a,_=deduplicate_synthesis_evidence({"market_intelligence":{"sources":[REF,second]}},{})
    assert a["market_intelligence"]["sources"]==[REF,second]

def test_reduced_projection_still_binds_price_and_citations():
    _,p=deduplicate_synthesis_evidence({},model_context(context()))
    verify_measurements([{"text":"CMEM,m: 88,36 €/MWh.","references":["src:"+PRICE]}],{},p)
    with pytest.raises(InvalidSynthesis):
        verify_measurements([{"text":"CMEM,m: 88,36 €/MWh.","references":["src:"+MONTHLY]}],{},p)
    with pytest.raises(InvalidSynthesis):
        verify_measurements([{"text":"PSV spot: 88,36 €/MWh.","references":["src:"+PRICE]}],{},p)

def test_provider_sees_reduced_evidence_and_measured_bytes(monkeypatch):
    seen=[]
    model=CompatibleReasoner(LLMConfig("fixture","http://localhost:11434/v1"))
    def chat(messages):
        seen.append(messages)
        return {"content":json.dumps({"interpretation":"CMEM,m: 88,36 €/MWh.","references":["S2"]})}
    monkeypatch.setattr(model,"_chat",chat)
    result=Result(agent=Agent.MARKET,summary="Consumo 100 GWh.",
                  evidence=[Citation(document="Eurostat",evidence="Consumo 100 GWh.")]*2)
    original=context()
    answer,_=model.interpret("Bollettino",{Agent.MARKET:result},context=original,
                             executive=True,source_requirements=(PRICE,))
    assert "88,36" in answer and len(seen)==1
    body=json.loads(seen[0][-1]["content"].rsplit("\n",1)[1])
    assert "price" not in body["public_operational_context"][MONTHLY]
    assert len(body["verified_tool_results"]["market_intelligence"]["sources"])==1
    assert body["reference_ids"]["S2"]=="src:"+PRICE
    usage=model.usage_summary()
    assert usage["synthesis_preparations"]==1
    assert usage["synthesis_evidence_saved_bytes"]>0
    assert usage["synthesis_evidence_bytes"]==len(seen[0][-1]["content"].rsplit("\n",1)[1].encode("utf-8"))
    assert "total_tokens" not in usage and usage["calls"]==0
    assert original==context()

def test_no_saving_when_no_duplicates():
    tools={"market_intelligence":{"sources":[REF]}}
    public={PRICE:QUOTE}
    assert deduplicate_synthesis_evidence(tools,public)==(tools,public)


def test_shared_support_lossless_across_agents_and_no_mutation():
    from gasops_app.synthesis_projection import compact_shared_support,encode,SHARED_SUPPORT_HINT
    long={**REF,"support":"Consumo 100 GWh. "+"Estratto documentario invariato. "*16}
    different={**long,"page":2}
    payload={"verified_tool_results":{name:{"status":"completed","summary":"100 GWh","sources":[deepcopy(long)]}
                                      for name in ("market_intelligence","data_quality","forecast_balancing")},
             "reference_ids":{"A1":"market_intelligence","A2":"data_quality","A3":"forecast_balancing"}}
    payload["verified_tool_results"]["data_quality"]["sources"].append(different)
    original=deepcopy(payload)
    reduced,enabled=compact_shared_support(payload)
    assert enabled and payload==original
    assert len(encode(reduced).encode())+len(SHARED_SUPPORT_HINT.encode())<len(encode(payload).encode())
    assert len(reduced["shared_support"])==1
    assert reduced["reference_ids"]==payload["reference_ids"]
    expanded=deepcopy(reduced["verified_tool_results"])
    for item in expanded.values():
        item["sources"]=[reduced["shared_support"][r["support_id"]] if "support_id" in r else r for r in item["sources"]]
    assert expanded==original["verified_tool_results"]


def test_small_duplicate_does_not_increase_request():
    from gasops_app.synthesis_projection import compact_shared_support
    payload={"verified_tool_results":{k:{"sources":[REF]} for k in ("a","b")}}
    assert compact_shared_support(payload)==(payload,False)


def test_shared_support_is_not_a_citation_id_and_grounding_unchanged(monkeypatch):
    from gasops_app.ai_response import InvalidSynthesis
    model=CompatibleReasoner(LLMConfig("fixture","http://localhost:11434/v1"))
    seen=[]
    def chat(messages):
        seen.append(messages)
        return {"content":json.dumps({"interpretation":"Consumo 100 GWh.","references":["A1"]})}
    monkeypatch.setattr(model,"_chat",chat)
    excerpt="Consumo 100 GWh. "+"Documento originale senza modifiche. "*10
    results={agent:Result(agent=agent,summary="Consumo verificato",evidence=[Citation(document="Eurostat",evidence=excerpt)])
             for agent in (Agent.MARKET,Agent.QUALITY,Agent.FORECAST)}
    assert model.interpret("Consumo?",results)[0]=="Consumo 100 GWh."
    payload=json.loads(seen[0][-1]["content"].rsplit("\n",1)[1])
    assert len(payload["shared_support"])==1
    assert all(not k.startswith("E") for k in payload["reference_ids"])
    monkeypatch.setattr(model,"_chat",lambda messages:{"content":json.dumps({"interpretation":"Consumo 100 GWh.","references":["E1"]})})
    with pytest.raises(InvalidSynthesis):model.interpret("Consumo?",results)


def test_full_workflow_persists_nested_arera_as_distinct_citation():
    from datetime import datetime,timezone
    from gasops_app.agents import Assumptions,MarketContext
    from gasops_app.data import synthetic
    from gasops_app.regulatory import Library
    from gasops_app.workflow import run_workflow
    from gasops_app.assistant_sources import source_rows
    original=context()
    original.pop(PRICE)
    saved=deepcopy(original)
    model=CompatibleReasoner(LLMConfig("fixture","http://localhost:11434/v1"))
    model._chat=lambda messages:{"content":json.dumps({"interpretation":"CMEM,m: 88,36 €/MWh.","references":["src:"+PRICE]})}
    report=run_workflow(MarketContext(synthetic(),"Seasonal regression",datetime(2026,11,30,tzinfo=timezone.utc)),Library(),Assumptions(),full=True,essential=True,
                        planned_only=True,reasoner=model,public_context=original)
    assert original==saved
    assert report.assumptions["public_operational_context"][PRICE]==QUOTE
    assert report.mode=="LLM-assisted" and "88,36" in report.interpretation
    assert next(r for r in source_rows(report) if r["key"]==PRICE)["cited"]
