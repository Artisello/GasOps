"""Compact deterministic morning briefing from one frozen public projection.

No source acquisition, model calls, session writes or restricted market prices.
"""
from datetime import datetime,timedelta
from decimal import Decimal,InvalidOperation
from .gas_calendar import closed_gas_day,briefing_gas_day
from .italiano import numero
from .data import ROME

LIMITATION=("Fotografia delle fonti già acquisite, perimetri distinti. "
            "Nessuna certificazione di bilancio nazionale, sicurezza della rete o assenza di eventi. "
            "Priorità di verifica, non istruzioni operative.")

def _number(v):
    try:
        if v is None or isinstance(v,bool):return None
        n=Decimal(str(v))
        return n if n.is_finite() else None
    except (InvalidOperation,ValueError,TypeError):return None

def _fmt(v,places=1,signed=False):
    n=_number(v)
    return numero(n,places,signed=signed) if n is not None else "N/D"

def build(projection,now,*,target_day=None):
    if now.utcoffset() is None:raise ValueError("Timestamp con fuso richiesto")
    if not projection or projection.get("snapshot_scope")!="live_cache":return None
    from .operational_snapshot import projection_valid
    if "projection_id" in projection and not projection_valid(projection):return None
    try:
        captured=datetime.fromisoformat(projection["captured_at"])
        chosen=target_day or closed_gas_day(now)
        if chosen not in (closed_gas_day(now),briefing_gas_day(now)):return None
        day=chosen.isoformat()
        identity=projection["snapshot_id"]
        if (projection["gas_day"]!=day or captured.utcoffset() is None
            or (briefing_gas_day(captured) if chosen==briefing_gas_day(now) else closed_gas_day(captured))!=chosen or not timedelta(0)<=now-captured<=timedelta(minutes=5)
            or not isinstance(identity,str) or len(identity)!=64 or any(c not in "0123456789abcdef" for c in identity)):
            return None
        b=projection["balance"];events=projection["events"]
    except (KeyError,ValueError,TypeError,AttributeError):return None
    indicators=[]
    for r in projection.get("indicators",[]):
        value=_number(r["value"])
        exact=r["period"]==day
        qualified=(value is not None and exact and not r.get("unit_value_issue") and r["status"] in ("observed","historical")
                   and r["freshness"]=="fresh" and r["expected"]>0 and r["valid"]==r["expected"])
        qualification=r.get("qualification")
        if qualification is not None:
            from .measure_qualification import LABELS
            qualified=qualified and qualification.get("qualified") is True
        if value is None:label="N/D"
        elif not exact:label="Periodo precedente"
        elif r["status"]=="estimated":label="Stima"
        elif r["freshness"]=="stale":label="Copia da aggiornare"
        elif not qualified:label="Da verificare"
        else:label="Qualificato nel perimetro"
        if qualification is not None and value is not None:
            label=LABELS.get(qualification.get("state"),"Da verificare")
            if label==LABELS["qualified"] and not qualified:label="Da verificare"
        # D-1 is supplied only by the qualified snapshot comparison.
        delta=_number(r.get("delta_d1")) if qualified and r.get("d1") else None
        indicators.append({"label":r["label"],"value":str(value) if value is not None else None,
                           "unit":r["unit"],"period":r["period"],"source":r["source"],
                           "qualification":qualification,
                           "source_id":r["source_id"],"scope":r["scope"],"status":label,
                           "coverage":f'{r["valid"]}/{r["expected"]}',"delta_d1":str(delta) if delta is not None else None,
                           "acquired":r.get("acquired"),"evidence_ids":r.get("evidence_ids",[])})
    warning=projection.get("early_warning",{}).get("counts")
    program=projection.get("programmed_actual",{}).get("counts",{}).get("Nomination")
    revisions=projection.get("revision_reconciliation",{}).get("counts")
    storage=projection.get("storage_intelligence",{})
    queue=projection.get("operational_priorities",{})
    priorities=[{"title":g["title"],"rank":g["rank"],"detail":g["signals"][0]["detail"],
                 "next_check":g["next_check"],"ref":g["signals"][0]["ref"],
                 "period":g["signals"][0].get("period"),"source_id":g["signals"][0].get("source_id"),
                 "source_url":g["signals"][0].get("source_url")} for g in queue.get("rows",[])[:5]]
    return {"version":1,"gas_day":day,"snapshot_id":identity,"captured_at":captured.isoformat(),
            "snapshot_scope":"live_cache","source_status":projection["source_status"],
            "acquisition_progress":projection.get("acquisition_progress",{}),
            "qualification_schema":projection.get("qualification_schema"),
            "projection_id":projection.get("projection_id"),
            "previous_snapshot_id":projection.get("comparison_provenance",{}).get("previous_snapshot_id"),
            "balance":{"available":b["valid"],"expected":b["expected"],"qualified":b.get("quality",{}).get("qualified"),
                       "reconcilable":b["reconcilable"],"message":b["message"]},
            "indicators":indicators,"early_warning":warning,"nomination":program,"revisions":revisions,
            "storage_delta_d7_twh":storage.get("stock_delta_d7_twh"),
            "events":{"valid":events["valid"],"expected":events["expected"],"iip_status":events["iip_status"],
                      "active_event_count":None},
            "priorities":priorities,"priority_groups":queue.get("groups",0),
            "limitation":LIMITATION}

def markdown(data):
    b=data["balance"];e=data["events"]
    captured=datetime.fromisoformat(data["captured_at"]).astimezone(ROME)
    out=["# I.G.O.R. — Bollettino giornaliero","",
         "Giorno gas "+data["gas_day"]+" · fotografia "+captured.isoformat(timespec="minutes")+
         " · ID "+data["snapshot_id"]+(" · Report "+data["projection_id"] if data.get("projection_id") else ""), "",
         f'Bilancio: {b["available"]}/{b["expected"]} disponibili · {b["qualified"] if b["qualified"] is not None else "N/D"}/{b["expected"]} qualificate nel proprio perimetro. '+b["message"]+".","",
         "## Indicatori",""]
    if data.get("acquisition_progress",{}).get("in_progress"):
        out[4:4]=["Fonti in aggiornamento al momento della fotografia.",""]
    for r in data["indicators"]:
        line=f'- {r["label"]}: '+_fmt(r["value"])+" "+r["unit"]+" · "+r["period"]+" · "+r["source"]+" · "+r["status"]+" · "+r["coverage"]
        if r["delta_d1"] is not None:line+=" · D−1 "+_fmt(r["delta_d1"],1,True)+" "+r["unit"]
        out.append(line)
    if data["storage_delta_d7_twh"] is not None:out.append("- Giacenza AGSI+ Italia · Δ D−7: "+_fmt(data["storage_delta_d7_twh"],2,True)+" TWh.")
    out+=["","## Segnali e copertura",""]
    for key,label in (("early_warning","Aggregati"),("nomination","Nomina vs flusso")):
        c=data[key]
        if c is not None:out.append(f'- {label}: {c["high"]} sopra soglia alta · {c["watch"]} attenzione · {c["unknown"]} non valutabili.')
    c=data["revisions"]
    if c is not None:out.append(f'- Revisioni: {c["value_changed"]} valori modificati · {c["status_changed"]} stati modificati · {c["conflict"]} conflitti · {c["missing"]} non restituiti · {c["unknown"]} non confrontabili.')
    out.append(f'- Avvisi: ENTSOG {e["valid"]}/{e["expected"]} · IIP {e["iip_status"]} · totale eventi attivi non determinabile.')
    missing=data.get("missing_evidence_summary",{})
    if missing.get("unknown_comparisons"):
        out.append(f'- Confronti non valutabili: {missing["unknown_comparisons"]} · verifiche documentali: {missing["actionable_groups"]} gruppi, separati dalle priorità principali.')
    out+=["","## Priorità di verifica",""]
    for i,r in enumerate(data["priorities"],1):
        out.append(f'{i}. {r["title"]} — {r["detail"]} · {r["next_check"]}')
    if not data["priorities"]:out.append("Nessuna verifica generata dalle evidenze disponibili; copertura non certificata.")
    out+=["",data["limitation"],"Prezzi GME esclusi da questo documento; consultazione separata nella sessione privata autorizzata.",""]
    return "\n".join(out)
