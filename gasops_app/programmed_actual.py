"""Retrospective comparison of public, point-direction ENTSOG publications.

Nomination and renomination are separate references. Never infer allocations,
shipper imbalance or a historically known program from a revised publication.
"""
from datetime import datetime,timedelta
from decimal import Decimal
from .gas_calendar import gas_day_bounds
from .italian_network import verified_bindings
from .entsog_publication import classify

LIMITATION=("Confronto retrospettivo delle pubblicazioni ENTSOG nei soli punti/direzioni mappati. "
            "Nomina e rinomina non sono previsioni della domanda né allocazioni commerciali. "
            "Le date di ultimo aggiornamento non certificano la disponibilità originaria del programma. "
            "Soglie euristiche, non sbilanciamento commerciale o costo.")


def _stamp(value):
    try:
        dt=datetime.fromisoformat(value.replace("Z","+00:00"))
        return dt if dt.utcoffset() is not None else None
    except (ValueError,TypeError,AttributeError):
        return None


def _evidence(o):
    return {"indicator":o.indicator,"value":str(o.value) if o.value is not None else None,
            "unit":o.unit,"period_from":o.period_from.isoformat(),"period_to":o.period_to.isoformat(),
            "gas_day":o.gas_day.isoformat() if o.gas_day else None,
            "source_id":o.source_id,"source":o.source,"source_url":o.source_url,
            "point_direction":o.point_direction,"publication_status":o.publication_status,
            "publication_class":classify(o.indicator,o.publication_status),
            "quality_status":o.quality_status,"published":o.observed_at,
            "acquired":o.retrieved_at.isoformat(),"revision_count":len(o.revisions)}


def _cell(records,indicator,day,now,ttl):
    start,stop=gas_day_bounds(day)
    candidates=[o for o in records if o.indicator==indicator and o.period_from<stop and o.period_to>start]
    evidence=[_evidence(o) for o in candidates]
    if not candidates:return None,evidence,"misura_mancante"
    # A conflicting or unaligned overlapping record must not disappear merely
    # because a different valid cell also exists.
    if any(o.gas_day!=day or (o.period_from,o.period_to)!=(start,stop)
           or o.unit!="GWh/d" for o in candidates):
        return None,evidence,"periodo_o_unita_incompatibile"
    if any(o.quality_status!="valid" or not isinstance(o.value,Decimal)
           or not o.value.is_finite() or o.value<0 for o in candidates):
        return None,evidence,"dato_non_qualificato"
    stamps=[_stamp(o.observed_at) for o in candidates]
    if any(t is None or t>o.retrieved_at or o.retrieved_at>now
           for t,o in zip(stamps,candidates)):
        return None,evidence,"cronologia_non_verificata"
    if len({(o.value,t) for o,t in zip(candidates,stamps)})!=1:
        return None,evidence,"edizione_ambigua"
    if any(now-o.retrieved_at>ttl for o in candidates):
        return None,evidence,"copia_non_recente"
    if indicator=="Physical Flow":
        if any(classify(indicator,o.publication_status)!="confirmed" for o in candidates):
            return None,evidence,"flusso_non_confermato"
        if any(t<stop for t in stamps):return None,evidence,"cronologia_non_verificata"
    else:
        cutoff=start if indicator=="Nomination" else stop
        if any(t>cutoff for t in stamps):
            return None,evidence,"programma_aggiornato_dopo_cutoff"
    return candidates[0].value,evidence,None


def compare(network,observations,snapshots,day,now,*,failures=(),ttl_hours=12,deviation_pct=30):
    """Only existing merged and identity-validated observations; no I/O."""
    if now.utcoffset() is None:raise ValueError("Timestamp con fuso richiesto")
    red=Decimal(str(deviation_pct))
    if not red.is_finite() or not 0<red<=1000:raise ValueError("Soglia non valida")
    start,stop=gas_day_bounds(day)
    ttl=timedelta(hours=ttl_hours)
    categories={i.id:i.category for i in network.infrastructure}
    bindings=sorted((b for b in verified_bindings(network)
        if categories.get(b.infrastructure_id) in ("entry","lng","storage")),key=lambda b:b.point_direction)
    rows=[]
    for b in bindings:
        point=b.point_direction
        records=[o for o in observations if o.point_direction==point and o.infrastructure_id==b.infrastructure_id
                 and o.mapping_confidence=="confirmed"]
        copies=[s for s in snapshots if s.point_direction==point and s.first<=day<=s.last and s.acquired<=now]
        latest=[s for s in copies if s.acquired==max(x.acquired for x in copies)] if copies else []
        copy_diagnostics=sorted([{"first":s.first.isoformat(),"last":s.last.isoformat(),
                                  "acquired":s.acquired.isoformat(),"partial":s.partial,"failed":s.failed,
                                  "partial_reasons":list(getattr(s,"partial_reasons",()) or
                                      (("partial_reason_unverified",) if s.partial else ()))}
                                 for s in latest],key=lambda d:(d["first"],d["last"],d["acquired"],
                                                               d["partial"],d["failed"],d["partial_reasons"]))
        common=("giorno_non_concluso" if stop>now else
                "aggiornamento_fallito" if point in failures or any(s.failed for s in latest) else
                "copia_mancante" if not latest else
                "copia_parziale" if any(s.partial for s in latest) else
                "copia_non_recente" if now-latest[0].acquired>ttl else None)
        actual,ae,ar=_cell(records,"Physical Flow",day,now,ttl)
        for indicator in ("Nomination","Renomination"):
            planned,pe,pr=_cell(records,indicator,day,now,ttl)
            reason=common or ar or pr
            row={"point_direction":point,"infrastructure_id":b.infrastructure_id,"label":b.expected_label,
                 "direction":b.direction,"category":categories[b.infrastructure_id],
                 "basis":indicator,"state":"unknown","reason":reason,
                 "actual":str(actual) if actual is not None and not common else None,
                 "programmed":str(planned) if planned is not None and not common else None,
                 "delta_gwh_d":None,"delta_pct":None,"actual_evidence":ae,"program_evidence":pe,
                 "actual_reason":ar,"program_reason":pr,"covering_copy_diagnostics":copy_diagnostics}
            if reason is None:
                delta=actual-planned
                row["delta_gwh_d"]=str(delta)
                if planned==0:
                    row["reason"]="programma_nullo"
                else:
                    pct=100*delta/planned
                    magnitude=abs(pct)
                    row.update(delta_pct=str(pct),state="high" if magnitude>=red else "watch" if magnitude>=red/2 else "normal",
                               reason="soglia_superata" if magnitude>=red/2 else "entro_soglia")
            rows.append(row)
    order={"high":0,"watch":1,"unknown":2,"normal":3}
    rows.sort(key=lambda r:(order[r["state"]],r["point_direction"],r["basis"]))
    counts={basis:{state:sum(r["basis"]==basis and r["state"]==state for r in rows) for state in order}
            for basis in ("Nomination","Renomination")}
    return {"version":1,"gas_day":day.isoformat(),"as_of":now.isoformat(),
            "point_directions":len(bindings),"counts":counts,"rows":rows,"unit":"GWh/d",
            "warning_threshold_pct":str(red/2),"high_threshold_pct":str(red),"limitation":LIMITATION,
            "scope":"Punti/direzioni ENTSOG mappati: frontiere, GNL e stoccaggio; nessuna somma nazionale",
            "commercial_imbalance":None}
