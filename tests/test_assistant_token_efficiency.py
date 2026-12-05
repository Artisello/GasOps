"""Synthetic transport fixtures: token efficiency without any live inference."""
from copy import deepcopy
from datetime import datetime,timezone
import json
from types import SimpleNamespace

import pytest
from gasops_app import llm,provider_resilience as resilience
from gasops_app.models import Agent,Result,Citation,Run,Origin,Kind
from gasops_app.ai_response import InvalidSynthesis
from gasops_app.synthesis_projection import compact_repeated_text,encode
from gasops_app.supervisor import ModelUnavailable

CONFIG=llm.LLMConfig('openai/gpt-oss-120b','https://api.groq.com/openai/v1','synthetic-token-budget-key')
ALTERNATE=llm.LLMConfig('synthetic-model','https://alternate.invalid/v1','synthetic-other-key')
NOW=datetime(2026,12,5,12,tzinfo=timezone.utc)
RESULT=Result(agent=Agent.MARKET,summary='Consumo 100 GWh.',evidence=[Citation(document='Synthetic source',evidence='Consumo 100 GWh.')])
GOOD=json.dumps({'interpretation':'Consumo 100 GWh.','references':['A1']})


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr(resilience,'_state',resilience.OrderedDict())


class Response:
    headers={}
    def __init__(self,status=200,content=GOOD,finish_reason=None):
        self.status_code,self.content,self.finish_reason=status,content,finish_reason
    def __enter__(self):return self
    def __exit__(self,*args):return False
    def iter_content(self,**kwargs):
        yield json.dumps({'choices':[{'message':{'content':self.content},'finish_reason':self.finish_reason}]}).encode()


def expand(payload):
    texts=payload.get('shared_text',{})
    def visit(value):
        if isinstance(value,dict):
            if set(value)=={'text_ref'}:return texts[value['text_ref']]
            return {k:visit(v) for k,v in value.items() if k!='shared_text'}
        if isinstance(value,list):return [visit(item) for item in value]
        return value
    return visit(payload)


def test_text_compaction_is_lossless_and_does_not_change_ids_dates_values_or_input():
    text='Synthetic definition: observed rates are not inventories or available capacity. '*9
    payload={'question':text,'reference_ids':{'S1':'src:one','S2':'src:two'},
        'public_operational_context':{'one':{'definition':text,'value':10.01,'period':'2026-12-01'},
                                      'two':{'definition':text,'value':0,'unit':'GWh/d'}}}
    original=deepcopy(payload)
    compact,enabled=compact_repeated_text(payload)
    assert enabled and payload==original and expand(compact)==original
    assert compact['question']==text and compact['reference_ids']==original['reference_ids']
    assert len(encode(compact))<len(encode(original))


def test_economical_prompt_smaller_with_identical_verifiable_evidence_and_no_private_data(monkeypatch):
    messages=[]
    def chat(self,value,**kwargs):messages.append(value);return {'content':GOOD}
    monkeypatch.setattr(llm.CompatibleReasoner,'_chat',chat)
    text='Synthetic common definition with period, provenance and compatibility limits. '*12
    public={name:{'source':name,'status':'available','period':'2026-11-01','grain':'mese',
                  'unit':'GWh/mese','values':{'demand_gwh':100},'definition':text}
            for name in ('Synthetic one','Synthetic two','Synthetic three')}
    public['GME']={'source':'GME','value':99999,'private':'never-transmit-marker'}
    original=deepcopy(public)
    for economical in (False,True):
        model=llm.CompatibleReasoner(CONFIG,economical=economical)
        assert model.interpret('Consumo?',{Agent.MARKET:RESULT},context=public)[0]=='Consumo 100 GWh.'
    before,after=[json.loads(value[-1]['content'].rsplit('\n',1)[1]) for value in messages]
    assert expand(after)==before and public==original
    assert len(json.dumps(messages[1]).encode())<.8*len(json.dumps(messages[0]).encode())
    assert 'never-transmit-marker' not in str(messages)
    assert list(after).index('question')>list(after).index('verified_tool_results')


def test_primary_validated_cache_works_with_authorized_fallback_and_spends_one_request(monkeypatch):
    calls=[];reserved=[];cache=resilience.SynthesisCache()
    monkeypatch.setattr(llm.requests,'post',lambda url,**kw:calls.append(url) or Response())
    for _ in range(2):
        model=llm.CompatibleReasoner(CONFIG,reserve=lambda:reserved.append(True) or True,
            synthesis_cache=cache,fallback=ALTERNATE,economical=True)
        assert model.interpret('Consumo?',{Agent.MARKET:RESULT},as_of=NOW.date())[0]=='Consumo 100 GWh.'
    assert calls==[CONFIG.endpoint] and len(reserved)==1
    assert model.calls==0 and model.synthesis_cache_hits==1


def test_valid_alternate_is_not_cached_as_the_primary(monkeypatch):
    cache=resilience.SynthesisCache()
    monkeypatch.setattr(llm.requests,'post',lambda url,**kw:Response(503) if url==CONFIG.endpoint else Response())
    model=llm.CompatibleReasoner(CONFIG,reserve=lambda:True,synthesis_cache=cache,fallback=ALTERNATE,economical=True)
    assert model.interpret('Consumo?',{Agent.MARKET:RESULT})[0]=='Consumo 100 GWh.'
    assert model.calls==2 and not cache.items


@pytest.mark.parametrize('content,finish_reason',[('not-json',None),('', 'length')])
def test_chat_does_not_spend_second_request_on_rejected_same_provider_synthesis(monkeypatch,content,finish_reason):
    calls=[]
    monkeypatch.setattr(llm.requests,'post',lambda url,**kw:calls.append(kw['json']) or Response(content=content,finish_reason=finish_reason))
    run=Run(question='Consumo?',source=Origin(name='Synthetic',kind=Kind.HISTORICAL,grain='monthly',fields=(),
        description='Synthetic fixture',retrieved_at=NOW),
        input_sha256='0'*64,assumptions={},results={Agent.MARKET:RESULT})
    model=llm.CompatibleReasoner(CONFIG,economical=True)
    with pytest.raises(InvalidSynthesis,match='Seconda richiesta'):model.summarize(run)
    assert len(calls)==1 and model.same_provider_repair_skipped==1
    assert calls[0]['max_completion_tokens']==1536 and calls[0]['reasoning_effort']=='low'


def test_known_low_token_balance_blocks_before_network_or_internal_reservation(monkeypatch):
    now=[100.]
    monkeypatch.setattr(resilience,'monotonic',lambda:now[0])
    resilience.observe(CONFIG,200,{'x-ratelimit-remaining-tokens':'500','x-ratelimit-reset-tokens':'30s'})
    calls=[];reserved=[]
    monkeypatch.setattr(llm.requests,'post',lambda *a,**kw:calls.append(True) or Response())
    model=llm.CompatibleReasoner(CONFIG,reserve=lambda:reserved.append(True) or True,economical=True)
    with pytest.raises(ModelUnavailable,match='Budget token'):model.interpret('Consumo?',{Agent.MARKET:RESULT})
    assert not calls and not reserved and model.calls==0 and model.token_preflight_blocked==1
    now[0]=131.
    assert resilience.snapshot(CONFIG)['remaining_tokens'] is None
    assert model.interpret('Consumo?',{Agent.MARKET:RESULT})[0]=='Consumo 100 GWh.'
    assert len(calls)==len(reserved)==1


def test_output_budget_adapts_to_recent_token_headers(monkeypatch):
    resilience.observe(CONFIG,200,{'x-ratelimit-remaining-tokens':'1500','x-ratelimit-reset-tokens':'30s'})
    bodies=[]
    monkeypatch.setattr(llm.requests,'post',lambda url,**kw:bodies.append(kw['json']) or Response())
    model=llm.CompatibleReasoner(CONFIG,economical=True)
    model._chat([{'role':'system','content':llm.SYNTHESIS_SYSTEM},
                 {'role':'user','content':'Rispondi brevemente.\n{"verified_tool_results":{}}'}])
    assert 1024<=bodies[0]['max_completion_tokens']<1536
    assert model.usage_summary()['estimated_prompt_tokens']>0
    assert 'total_tokens' not in model.usage_summary()


def test_low_balance_without_reset_does_not_block_indefinitely(monkeypatch):
    now=[100.]
    monkeypatch.setattr(resilience,'monotonic',lambda:now[0])
    resilience.observe(CONFIG,200,{'x-ratelimit-remaining-tokens':'100'})
    calls=[]
    monkeypatch.setattr(llm.requests,'post',lambda *a,**kw:calls.append(True) or Response())
    model=llm.CompatibleReasoner(CONFIG,economical=True)
    with pytest.raises(ModelUnavailable,match='Budget token'):model.interpret('Consumo?',{Agent.MARKET:RESULT})
    assert not calls
    now[0]=111.
    assert model.interpret('Consumo?',{Agent.MARKET:RESULT})[0]=='Consumo 100 GWh.'
    assert len(calls)==1


@pytest.mark.parametrize('config,content,field,ceiling',[
    (CONFIG,'EXECUTIVE_BRIEFING_V1\n{"verified_tool_results":{}}','max_completion_tokens',2048),
    (CONFIG,'EXECUTIVE_BRIEFING_V1\nESSENTIAL_BRIEFING_V1\n{"verified_tool_results":{}}','max_completion_tokens',1536),
    (ALTERNATE,'{"verified_tool_results":{}}','max_tokens',768),
])
def test_economical_completion_ceilings(monkeypatch,config,content,field,ceiling):
    bodies=[]
    monkeypatch.setattr(llm.requests,'post',lambda *a,**kw:bodies.append(kw['json']) or Response())
    llm.CompatibleReasoner(config,economical=True)._chat([
        {'role':'system','content':llm.SYNTHESIS_SYSTEM},{'role':'user','content':content}])
    assert bodies[0][field]==ceiling


def test_automatic_assistant_selects_economical_mode_without_a_probe(monkeypatch):
    from gasops_app import session
    monkeypatch.setattr(session,'_configuration',lambda:CONFIG)
    monkeypatch.setattr(session,'_fallback_decision',lambda config:(None,False,{}))
    monkeypatch.setattr(session,'st',SimpleNamespace(session_state={}))
    monkeypatch.setattr(llm.requests,'post',lambda *a,**kw:pytest.fail('No startup probe'))
    model=session.assistant_reasoner()
    assert model.economical and model.calls==0 and model.synthesis_cache is not None


def test_local_verified_readout_remains_available_during_provider_token_pause(monkeypatch):
    from gasops_app.assistant_lookup import lookup_report
    resilience.observe(CONFIG,200,{'x-ratelimit-remaining-tokens':'100','x-ratelimit-reset-tokens':'30s'})
    monkeypatch.setattr(llm.requests,'post',lambda *a,**kw:pytest.fail('No request when budget cannot fit'))
    model=llm.CompatibleReasoner(CONFIG,economical=True)
    public={'AGSI+':{'source':'Synthetic public GIE','status':'available','scope':'IT',
                    'gas_day':'2026-12-03','values':{'stock_twh':70}}}
    report=lookup_report('Giacenza degli stoccaggi?',public,NOW,reasoner=model)
    assert report.mode=='Deterministic fallback' and report.interpretation is None
    assert '70' in report.summary and report.assumptions['public_operational_context']==public
    assert model.calls==0
