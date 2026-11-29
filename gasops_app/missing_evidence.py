"""Missing comparison evidence, not anomalies or new acquisition tasks."""
from collections import Counter

LIMITATION=("Confronti non valutabili: verifiche documentali separate dalle priorità principali. "
            "Nessun allarme, nessun recupero automatico o assenza di problemi dedotta.")

# Explicit allowlist; unrecognized reasons are counted, not guessed.
RECOVERY={
    "misura_mancante":"missing","copia_mancante":"missing","nessuna_cella":"missing",
    "comparatore_non_qualificato":"quality","dato_non_qualificato":"quality",
    "cella_non_qualificata":"quality","non_osservato":"quality",
    "qualita_o_freschezza_non_verificata":"quality","copertura_incompleta":"quality",
    "copia_non_recente":"quality","flusso_non_confermato":"quality",
    "copia_parziale":"quality","copia_parziale_o_fallita":"quality",
    "aggiornamento_fallito":"quality","valore_non_valido":"quality",
    "periodo_diverso":"identity","perimetro_diverso":"identity",
    "unita_o_perimetro_non_verificato":"identity","periodo_o_unita_incompatibile":"identity",
    "acquisizione_non_verificata":"chronology","pubblicazione_non_verificata":"chronology",
    "cronologia_non_verificata":"chronology","finestre_acquisizione_sovrapposte":"chronology",
    "edizione_ambigua":"revision","storico_revisioni_non_verificato":"revision",
    "programma_aggiornato_dopo_cutoff":"archive",
}
DEFERRED={
    "giorno_non_concluso","durata_giorno_diversa","denominatore_nullo","programma_nullo",
    "seconda_edizione_mancante",
}
LABELS={
    "missing":("Evidenza mancante","Verificare il periodo richiesto nella fonte; rispettare le finestre di pubblicazione e i tentativi consentiti."),
    "quality":("Qualità o copertura insufficiente","Controllare la copia originale, i punti attesi e il diagnostico della fonte; non promuovere dati parziali."),
    "identity":("Perimetro, unità o periodo incompatibile","Verificare identità, unità e intervallo della pubblicazione; non sostituire con un aggregato diverso."),
    "chronology":("Cronologia non verificata","Controllare timestamp e sequenza delle acquisizioni originali; non attribuire date presunte."),
    "revision":("Edizioni non verificabili","Controllare le edizioni originali e i conflitti; non scegliere un valore arbitrario."),
    "archive":("Programma storico non dimostrato","Cercare un'edizione autorizzata precedente al cutoff; una nuova richiesta corrente non ricostruisce il passato."),
}


def build(status):
    day=status.gas_day.isoformat()
    groups={};deferred={};unclassified={};seen=set();unknown=set()
    def register(module,ref,src,label,reason,period,**meta):
        key=(module,ref,src,reason,period)
        if key in seen:return
        seen.add(key)
        if reason in DEFERRED:
            deferred[reason]=deferred.get(reason,0)+1
            return
        family=RECOVERY.get(reason)
        if family is None:
            code=reason if isinstance(reason,str) and reason else "reason_missing"
            unclassified[code]=unclassified.get(code,0)+1
            return
        title,action=LABELS[family]
        group=groups.setdefault((src,family),{"id":"evidence:"+src+":"+family,"source_id":src,
            "family":family,"title":title,"next_check":action,"items":[]})
        group["items"].append({"module":module,"ref":ref,"label":label,"reason":reason,
                               "period":period,**meta})
    for r in getattr(status,"early_warning",{}).get("rows",[]):
        if r.get("state")!="unknown":continue
        ref="early-warning:"+str(r.get("id","unknown"))
        unknown.add(ref)
        current=r.get("current") or {}
        src=current.get("source_id") or "unknown"
        issues=r.get("baseline_issues") or []
        if r.get("reason")=="comparatore_non_qualificato" and issues:
            for issue in issues:
                register("early_warning",ref,src,r.get("label","Aggregato"),
                         issue.get("reason"),issue.get("period") or day,role="baseline")
        else:
            register("early_warning",ref,src,r.get("label","Aggregato"),r.get("reason"),day,role="current_or_rule")
    for r in getattr(status,"programmed_actual",{}).get("rows",[]):
        if r.get("state")!="unknown":continue
        point=str(r.get("point_direction","unknown"));basis=str(r.get("basis","unknown"))
        ref="program:"+point+":"+basis
        unknown.add(ref)
        reason=r.get("reason")
        # A pair-level copy/cutoff blocker must not be hidden by cell details.
        label=r.get("label","Punto")+" · "+basis
        register("programmed_actual",ref,"ENTSOG",label,reason,day,
                 point_direction=point,direction=r.get("direction"),basis=basis,
                 actual_reason=r.get("actual_reason"),program_reason=r.get("program_reason"))
    for r in getattr(status,"revision_reconciliation",{}).get("rows",[]):
        if r.get("state")!="unknown":continue
        point=str(r.get("point_direction","unknown"));indicator=str(r.get("indicator","unknown"))
        ref="revision:"+point+":"+indicator
        unknown.add(ref)
        register("revision_reconciliation",ref,"ENTSOG",r.get("label","Punto")+" · "+indicator,
                 r.get("reason"),day,point_direction=point,direction=r.get("direction"),indicator=indicator)
    rows=list(groups.values())
    for g in rows:
        g["items"].sort(key=lambda i:(i["ref"],i["period"],i["reason"]))
        g["count"]=len(g["items"])
        g["comparison_count"]=len({i["ref"] for i in g["items"]})
    rows.sort(key=lambda g:(-g["comparison_count"],g["id"]))
    return {"version":1,"gas_day":day,"unknown_comparisons":len(unknown),
            "actionable_groups":len(rows),"actionable_comparisons":len({i["ref"] for g in rows for i in g["items"]}),
            "actionable_items":sum(g["count"] for g in rows),"deferred_reasons":dict(sorted(deferred.items())),
            "unclassified_reasons":dict(sorted(unclassified.items())),"rows":rows,
            "limitation":LIMITATION}
