"""Indicator-specific ENTSOG publication semantics (TP User Manual v4.5).

A missing flowStatus is legitimate for indicators outside its scope; it is
not proof that an applicable flow is confirmed. No new status inferred from
age, numeric coverage or acquisition success.
"""
APPLICABLE=frozenset(("Physical Flow","Allocation","GCV","WI"))
NOT_APPLICABLE=frozenset(("Nomination","Renomination","Firm Technical","Firm Booked","Firm Available","Interruptions"))
MISSING=frozenset(("","non indicato","status_non_indicato","none","nan","<na>"))


def classify(indicator,status):
    if indicator in NOT_APPLICABLE:return "not_applicable"
    if indicator not in APPLICABLE:return "unknown"
    parts={part.strip().casefold() for part in str(status if status is not None else "").split("|")}
    if parts=={"confirmed"}:return "confirmed"
    if parts=={"provisional"}:return "provisional"
    if parts<=MISSING:return "missing"
    if len(parts)>1:return "mixed"
    return "unknown"


def resolved(indicator,status):
    return classify(indicator,status) in ("confirmed","not_applicable")


def combine_status(values):
    """Preserve disagreement at the same revision; never prefer confirmation."""
    labels={str(v or "Non indicato").strip() or "Non indicato" for v in values}
    # Canonicalize case/spacing only for documented ENTSOG values.
    labels={"Confirmed" if v.casefold()=="confirmed" else
            "Provisional" if v.casefold()=="provisional" else
            "Non indicato" if v.casefold() in MISSING else v for v in labels}
    return " | ".join(sorted(labels)) or "Non indicato"


def summary(classes):
    counts={key:0 for key in ("confirmed","provisional","missing","unknown","mixed","not_applicable")}
    for category in classes:counts[category]+=1
    applicable=sum(v for k,v in counts.items() if k!="not_applicable")
    if not applicable and counts["not_applicable"]:label="Non applicabile"
    elif applicable and counts["confirmed"]==applicable:label="Confirmed"
    elif applicable and counts["provisional"]==applicable:label="Provisional"
    elif applicable and counts["missing"]==applicable:label="Stato non indicato"
    else:label="Non confermato"
    return label,counts


def srg_class(flags):
    states={part[len("publication_"):] for part in str(flags if flags is not None else "").split() if part.startswith("publication_")}
    if len(states)==1:
        state=next(iter(states))
        return state if state in ("confirmed","provisional","missing","unknown","mixed") else "unknown"
    # Legacy cached bundles do not guarantee status-to-revision association.
    return "unknown"


def srg_chronology_verified(flags):
    """Legacy rows cannot prove chronology of individual source revisions."""
    tokens=set(str(flags).split())
    return ("srg_chronology_verified" in tokens and "srg_chronology_unverified" not in tokens
            and not tokens.intersection({"versioni_in_conflitto","metadati_totale_discordante","metadati_mancanti","record_duplicati","aggregati_incompleti"}))
