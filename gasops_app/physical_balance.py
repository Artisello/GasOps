"""Deterministic component-quality agent; no national physical residual.

Reason codes describe observed deficiencies, not inferred upstream causes.
A component can have several reasons; counts of primary reasons partition
nonqualified components without double counting.
"""
from collections import Counter
from .unit_period import BALANCE_UNITS, amount_issue
from .gas_calendar import gas_day_bounds
from .measure_qualification import chronology_reasons

REASONS={
    "authorized_daily_source_missing":"Fonte giornaliera autorizzata mancante",
    "physical_boundary_stocks_missing":"Giacenze fisiche ai confini del giorno gas mancanti",
    "conflicting_publications":"Pubblicazioni in conflitto",
    "no_value":"Valore non disponibile",
    "wrong_gas_day":"Giorno gas diverso",
    "wrong_unit":"Unità incompatibile con la componente",
    "invalid_value":"Quantità non valida",
    "open_gas_day":"Giorno gas non concluso",
    "acquisizione_non_verificata":"Acquisizione non verificata",
    "pubblicazione_non_verificata":"Pubblicazione non verificata",
    "constituent_chronology_unverified":"Cronologia delle osservazioni componenti non verificata",
    "estimated":"Valore stimato",
    "not_observed":"Dato non osservato",
    "coverage_undefined":"Perimetro di copertura non definito",
    "coverage_incomplete":"Copertura incompleta",
    "refresh_failed":"Aggiornamento non riuscito",
    "stale":"Copia non recente o da aggiornare",
    "publication_unconfirmed":"Pubblicazione non confermata",
    "source_review":"Valore o risposta della fonte da verificare",
    "not_fresh":"Freschezza non verificata",
}

ACTIONS={
    "authorized_daily_source_missing":"Verificare ENTSOG PRD-00154 (aggregato SRG) e consuntivo energetico giornaliero; non ripartire MASE mensile.",
    "physical_boundary_stocks_missing":"Acquisire due giacenze fisiche energetiche ai confini del giorno gas, stesso perimetro.",
    "conflicting_publications":"Verificare le edizioni della fonte; non scegliere arbitrariamente un valore.",
    "no_value":"Verificare disponibilità e acquisizione della fonte per il giorno selezionato.",
    "wrong_gas_day":"Acquisire il dato del giorno gas selezionato.",
    "wrong_unit":"Verificare unità, dimensione e normalizzazione della fonte; non convertire implicitamente.",
    "invalid_value":"Verificare il valore numerico e il segno della misura.",
    "open_gas_day":"Attendere la conclusione del giorno gas prima di qualificare il consuntivo.",
    "acquisizione_non_verificata":"Verificare il timestamp originale di acquisizione.",
    "pubblicazione_non_verificata":"Verificare la pubblicazione rispetto all’acquisizione.",
    "constituent_chronology_unverified":"Verificare pubblicazione e acquisizione di ogni osservazione componente.",
    "estimated":"Attendere o acquisire il consuntivo osservato.",
    "not_observed":"Verificare natura e provenienza della misura.",
    "coverage_undefined":"Verificare il perimetro dichiarato e i punti attesi.",
    "coverage_incomplete":"Completare le osservazioni mancanti nel perimetro mappato.",
    "refresh_failed":"Verificare il diagnostico della fonte e rispettare il prossimo tentativo consentito.",
    "stale":"Aggiornare la copia nel rispetto della finestra di pubblicazione.",
    "publication_unconfirmed":"Verificare una pubblicazione confermata; non promuovere il dato provvisorio.",
    "source_review":"Controllare le segnalazioni e la completezza della risposta della fonte.",
    "not_fresh":"Verificare data di acquisizione e stato della fonte.",
}


def _reasons(component,day,now=None):
    m=component.measure
    warnings=" ".join(m.warnings).casefold()
    if m.value is None:
        if component.id=="production" and m.source_id=="MASE:daily":
            return ["authorized_daily_source_missing"]
        if component.id=="linepack" and m.source_id=="SNAM:physical-linepack":
            return ["physical_boundary_stocks_missing"]
        if "conflitto" in warnings:return ["conflicting_publications"]
        return ["no_value"]
    reasons=[]
    if m.gas_day!=day:reasons.append("wrong_gas_day")
    issue=amount_issue(m.value,m.unit,BALANCE_UNITS.get(component.id),signed=component.id=="linepack")
    if issue:reasons.append(issue)
    if now is not None:
        if gas_day_bounds(day)[1]>now:reasons.append("open_gas_day")
        reasons.extend(r for r in chronology_reasons(m,day,now) if r!="giorno_non_concluso")
    if m.status=="estimated":reasons.append("estimated")
    elif m.status not in ("observed","historical"):reasons.append("not_observed")
    if m.coverage.expected<=0:reasons.append("coverage_undefined")
    elif m.coverage.valid!=m.coverage.expected:reasons.append("coverage_incomplete")
    if m.freshness=="stale":
        reasons.append("refresh_failed" if "aggiornamento non riuscito" in warnings else "stale")
    if m.freshness!="fresh":
        if "non confermat" in warnings or "provvisori" in warnings:
            reasons.append("publication_unconfirmed")
        if ("da verificare" in warnings or "risposta della fonte parziale" in warnings
            or "senza osservazioni utilizzabili" in warnings):
            reasons.append("source_review")
        if not any(r in reasons for r in ("refresh_failed","stale","publication_unconfirmed","source_review")):reasons.append("not_fresh")
    return reasons


def diagnostics(components, day, *, now=None):
    rows=[]
    for component in components:
        m=component.measure
        available=m.value is not None
        reasons=_reasons(component,day,now)
        qualified=available and not reasons
        state="missing" if not available else "qualified" if qualified else "review"
        primary=reasons[0] if reasons else None
        rows.append({"id":component.id,"label":component.label,"state":state,"source_id":m.source_id,
                     "scope":m.scope,"unit":m.unit,"warnings":list(m.warnings),
                     "gas_day":m.gas_day.isoformat(),"status":m.status,"freshness":m.freshness,
                     "valid":m.coverage.valid,"expected":m.coverage.expected,
                     "acquired_at":m.retrieved_at.isoformat() if m.retrieved_at else None,
                     "reason_codes":reasons,"primary_reason":primary,
                     "diagnosis":" · ".join(REASONS[r] for r in reasons),
                     "next_check":ACTIONS[primary] if primary else None})
    counts=Counter(r["primary_reason"] for r in rows if r["primary_reason"])
    return {"available":sum(r["state"]!="missing" for r in rows),
            "qualified":sum(r["state"]=="qualified" for r in rows),
            "review":sum(r["state"]=="review" for r in rows),
            "missing":sum(r["state"]=="missing" for r in rows),
            "expected":len(rows),"components":rows,"primary_reason_counts":dict(sorted(counts.items())),
            "limitation":"Qualità della singola componente nel perimetro dichiarato, non prova di riconciliabilità nazionale."}


def concise_diagnosis(data):
    """Compact local briefing; avoid unsupported causal explanations."""
    if not data or "review" not in data or "missing" not in data:return None
    if not (data["review"] or data["missing"]):return None
    parts=[]
    if data["review"]:parts.append(f'{data["review"]} presenti ma da verificare')
    if data["missing"]:parts.append(f'{data["missing"]} mancanti')
    return "Qualificazione: "+" · ".join(parts)+"."
