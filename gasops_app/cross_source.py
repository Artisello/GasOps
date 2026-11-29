"""Independent comparison gate; no fallback substitution or national residual.

A distinct API or publisher is not proof of distinct primary evidence.
Production candidates deliberately have no approved equivalence contract yet.
"""
from dataclasses import dataclass
from decimal import Decimal
from .temporal_provenance import closed_measure_chronology
from .unit_period import amount_issue
from .gas_calendar import gas_day_bounds

LIMITATION=("Confronti tra fonti: nessuna equivalenza di perimetro, intervallo o "
            "indipendenza presunta. Non modificano il bilancio o il dato primario.")


@dataclass(frozen=True)
class PairContract:
    key: str
    label: str
    left_source: str
    right_source: str
    left_scope: str
    right_scope: str
    unit: str = "GWh/d"
    scope_reference: str = ""
    interval_reference: str = ""
    independence_reference: str = ""
    left_origin: str = ""
    right_origin: str = ""
    tolerance: Decimal | None = None
    tolerance_reference: str = ""


def _evidence(m):
    if m is None:
        return None
    return {"value":str(m.value) if m.value is not None else None,"unit":m.unit,
            "gas_day":str(m.gas_day),"source_id":m.source_id,"scope":m.scope,
            "status":m.status,"freshness":m.freshness,
            "valid":m.coverage.valid,"expected":m.coverage.expected,
            "acquired":m.retrieved_at.isoformat() if m.retrieved_at else None,
            "published":m.observed_at.isoformat() if m.observed_at else None,
            "evidence_ids":list(m.evidence_ids)}


def _measure_reasons(m,source,scope,unit,day,now,side):
    if m is None or m.value is None:
        return [side+"_missing"]
    issues=[]
    if m.source_id!=source or m.scope!=scope:
        issues.append(side+"_identity")
    if m.gas_day!=day:
        issues.append(side+"_day")
    issue=amount_issue(m.value,m.unit,unit)
    if issue:issues.append(side+"_"+issue)
    if (m.status not in ("observed","historical") or m.freshness!="fresh"
        or m.coverage.expected<=0 or m.coverage.valid!=m.coverage.expected):
        issues.append(side+"_quality")
    if closed_measure_chronology(day,now,m.retrieved_at,m.observed_at):
        issues.append(side+"_chronology")
    if not m.evidence_ids:
        issues.append(side+"_evidence_id_missing")
    return issues


def compare(contract,left,right,day,now):
    """Only qualified, documented, like-for-like evidence can produce a delta."""
    if now.utcoffset() is None:raise ValueError("Timestamp con fuso richiesto")
    reasons=[]
    if gas_day_bounds(day)[1]>now:reasons.append("open_gas_day")
    if not contract.scope_reference:reasons.append("scope_equivalence_unverified")
    if not contract.interval_reference:reasons.append("interval_equivalence_unverified")
    if (not contract.independence_reference or not contract.left_origin or not contract.right_origin
        or contract.left_origin==contract.right_origin or contract.left_source==contract.right_source):
        reasons.append("independence_unverified")
    reasons+=_measure_reasons(left,contract.left_source,contract.left_scope,contract.unit,day,now,"left")
    reasons+=_measure_reasons(right,contract.right_source,contract.right_scope,contract.unit,day,now,"right")
    if left is not None and right is not None and set(left.evidence_ids)&set(right.evidence_ids):
        reasons.append("shared_evidence")
    tolerance=contract.tolerance
    if (not isinstance(tolerance,Decimal) or not tolerance.is_finite() or tolerance<0
        or not contract.tolerance_reference):
        reasons.append("tolerance_unverified")
    delta=None
    state="not_comparable"
    if not reasons:
        delta=left.value-right.value
        state="agreement" if abs(delta)<=tolerance else "discrepancy"
    return {"id":contract.key,"label":contract.label,"state":state,"reasons":reasons,
            "left":_evidence(left),"right":_evidence(right),"unit":contract.unit,
            "delta":str(delta) if delta is not None else None,
            "tolerance":str(tolerance) if not reasons else None,
            "references":{"scope":contract.scope_reference or None,"interval":contract.interval_reference or None,
                          "independence":contract.independence_reference or None,
                          "tolerance":contract.tolerance_reference or None},
            "origins":[contract.left_origin or None,contract.right_origin or None]}


# Candidate pairs use existing public observations but no verified equivalence.
# ENTSOG point sets cannot be promoted to national GIE totals.
CANDIDATES=(
    PairContract("lng","GNL: ALSI Italia / punti ENTSOG","GIE:ALSI:IT","ENTSOG:LNG-entry",
                 "Italia · aggregato GIE","Punti italiani mappati · perimetro parziale"),
    PairContract("withdrawal","Erogazione: AGSI+ Italia / punti ENTSOG","GIE:AGSI+:IT","ENTSOG:storage-exit",
                 "Italia · aggregato GIE","Punti italiani mappati · perimetro parziale"),
    PairContract("injection","Iniezione: AGSI+ Italia / punti ENTSOG","GIE:AGSI+:IT","ENTSOG:storage-entry",
                 "Italia · aggregato GIE","Punti italiani mappati · perimetro parziale"),
)


def review(day,now,pairs):
    rows=[compare(c,*pairs.get(c.key,(None,None)),day,now) for c in CANDIDATES]
    counts={s:sum(r["state"]==s for r in rows) for s in ("agreement","discrepancy","not_comparable")}
    return {"version":1,"gas_day":str(day),"as_of":now.isoformat(),
            "counts":counts,"rows":rows,"national_balance_reconciled":False,
            "limitation":LIMITATION}


def reason_label(code):
    labels={"open_gas_day":"Giorno gas aperto","scope_equivalence_unverified":"Perimetro non equivalente o non verificato",
            "interval_equivalence_unverified":"Intervallo non verificato","independence_unverified":"Indipendenza non verificata",
            "shared_evidence":"Evidenza condivisa","tolerance_unverified":"Tolleranza non documentata"}
    if code in labels:return labels[code]
    side,_,reason=code.partition("_")
    issues={"missing":"dato assente","identity":"identità non verificata","day":"giorno diverso",
            "wrong_unit":"unità incompatibile","invalid_value":"valore non valido","quality":"qualità insufficiente",
            "chronology":"cronologia non verificata","evidence_id_missing":"identificativo evidenza assente"}
    return ("Prima fonte" if side=="left" else "Seconda fonte")+": "+issues.get(reason,reason)
