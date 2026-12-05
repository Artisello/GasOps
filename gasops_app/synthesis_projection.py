"""Lossless compact transport of public/allowed agent citation evidence."""
import json
from collections import Counter


def encode(data):
    return json.dumps(data,ensure_ascii=False,separators=(",",":"),allow_nan=False)


SHARED_SUPPORT_HINT=("Gli estratti in shared_support sono definiti una sola volta: "
                     "support_id nei sources di un agente indica l'identico estratto. "
                     "Cita solo A/S da reference_ids, mai support_id.")
SHARED_TEXT_HINT=("text_ref rinvia al testo identico in shared_text; espandilo nel suo campo. "
                  "T1/T2 non sono fonti: cita solo reference_ids.")


def compact_repeated_text(payload):
    """Intern repeated long text losslessly; dates, values and IDs stay typed."""
    counts=Counter()
    fields={"summary","support","limitation","definition","reason","description"}
    def scan(value):
        if isinstance(value,dict):
            for key,item in value.items():
                if key in fields and isinstance(item,str) and len(item)>=160:counts[item]+=1
                else:scan(item)
        elif isinstance(value,list):
            for item in value:scan(item)
    scan(payload)
    repeated=[text for text,count in counts.items() if count>1][:32]
    texts={text:"T"+str(i+1) for i,text in enumerate(repeated)}
    if not texts:return payload,False
    def project(value):
        if isinstance(value,dict):
            return {key:({"text_ref":texts[item]} if key in fields and isinstance(item,str) and item in texts
                         else project(item)) for key,item in value.items()}
        if isinstance(value,list):return [project(item) for item in value]
        return value
    compact={**project(payload),"shared_text":{identifier:text for text,identifier in texts.items()}}
    if len(encode(compact).encode("utf-8"))+len(SHARED_TEXT_HINT.encode("utf-8"))+1>=len(encode(payload).encode("utf-8")):
        return payload,False
    return compact,True


def compact_shared_support(payload):
    """Deduplicate identical whole citations across agents without changing evidence.

    The validator retains the same expanded evidence, and no new citation ID
    becomes valid. Exact canonical JSON equality includes document, page,
    section and support. Do not merge distinct editions or round any values.
    """
    tools=payload.get("verified_tool_results",{})
    if "shared_support" in payload:return payload,False
    counts=Counter()
    def key(value):
        return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False)
    for item in tools.values():
        for citation in item.get("sources",[]):
            if isinstance(citation,dict) and set(citation)=={"document","page","section","support"}:
                counts[key(citation)]+=1
    repeated={k for k,n in counts.items() if n>1}
    if not repeated:return payload,False
    refs={}
    shared={}
    agents={}
    for name,item in tools.items():
        if "sources" not in item:
            agents[name]=item
            continue
        rows=[]
        for citation in item["sources"]:
            identity=key(citation)
            if identity not in repeated:
                rows.append(citation)
                continue
            if identity not in refs:
                identifier="E"+str(len(refs)+1)
                refs[identity]=identifier
                shared[identifier]=citation
            rows.append({"support_id":refs[identity]})
        agents[name]={**item,"sources":rows}
    compact={**payload,"verified_tool_results":agents,"shared_support":shared}
    # Include the additional prompt instruction in the byte comparison.
    if len(encode(compact).encode("utf-8"))+len(SHARED_SUPPORT_HINT.encode("utf-8"))+1>=len(encode(payload).encode("utf-8")):
        return payload,False
    return compact,True
