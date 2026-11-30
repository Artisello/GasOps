"""Lossless compact transport of public/allowed agent citation evidence."""
import json
from collections import Counter


def encode(data):
    return json.dumps(data,ensure_ascii=False,separators=(",",":"),allow_nan=False)


SHARED_SUPPORT_HINT=("Gli estratti in shared_support sono definiti una sola volta: "
                     "support_id nei sources di un agente indica l'identico estratto. "
                     "Cita solo A/S da reference_ids, mai support_id.")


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
