"""Shared presentation qualification, not a new source or certified balance."""
from .temporal_provenance import closed_measure_chronology
from .unit_period import amount_issue

CONSTITUENT_CHRONOLOGY_WARNING="Cronologia delle osservazioni componenti non verificata"

LABELS={
    "missing":"N/D", "wrong_day":"Periodo precedente", "estimated":"Stima",
    "stale":"Copia da aggiornare", "review":"Da verificare",
    "qualified":"Qualificato nel perimetro",
}


def classify(measure,day,now,unit,*,signed=False):
    """Retain documentary values, but qualify only complete compatible evidence."""
    m=measure
    issues=[]
    if m.value is None:
        return {"state":"missing","reasons":["no_value"],"qualified":False}
    if m.gas_day!=day:issues.append("wrong_day")
    issue=amount_issue(m.value,m.unit,unit,signed=signed)
    if issue:issues.append(issue)
    if not m.scope or not m.source_id:issues.append("identity_unverified")
    if m.status not in ("observed","historical"):issues.append("not_observed")
    if m.freshness!="fresh":issues.append("freshness_unverified")
    if m.coverage.expected<=0 or m.coverage.valid!=m.coverage.expected:issues.append("coverage_incomplete")
    issues.extend(chronology_reasons(m,day,now))
    state=("wrong_day" if m.gas_day!=day else "estimated" if m.status=="estimated" else
           "stale" if m.freshness=="stale" else "review" if issues else "qualified")
    return {"state":state,"reasons":issues,"qualified":not issues}


def chronology_reasons(m,day,now):
    issue=closed_measure_chronology(day,now,m.retrieved_at,m.observed_at)
    reasons=[issue] if issue else []
    if CONSTITUENT_CHRONOLOGY_WARNING in m.warnings:
        reasons.append("constituent_chronology_unverified")
    return reasons


def indicator_measures(status):
    return {"entry":status.entry_flow_observed,"lng":status.lng_sendout,
            "storage":status.storage_level,"demand":status.demand_actual}


def indicator_qualifications(status,now):
    from .unit_period import REPORT_UNITS
    return {key:classify(m,status.gas_day,now,REPORT_UNITS[key])
            for key,m in indicator_measures(status).items()}
