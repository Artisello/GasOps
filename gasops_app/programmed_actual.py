"""Retrospective comparison of public, point-direction ENTSOG publications.

Nomination and renomination are separate references. Never infer allocations,
shipper imbalance or a historically known program from a revised publication.
"""
from datetime import datetime,timedelta
from decimal import Decimal
from .gas_calendar import gas_day_bounds
from .unit_period import exact_gas_day
from .italian_network import verified_bindings
from .entsog_publication import classify
from .indicator_qualification import scope_blockers
from .temporal_provenance import edition_end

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


PRELIMINARY_LIMITATION=("Confronto descrittivo delle edizioni restituite nella stessa copia, "
    "anche provvisorie o parziali. Non è un confronto qualificato: una pagina mancante "
    "può contenere rettifiche. Un programma aggiornato oltre il cutoff non rappresenta "
    "necessariamente il programma iniziale. Una copia massiva solo-flusso non sostituisce la coppia originale. "
    "Nessuna soglia, allarme o settlement.")


def _cell(records,indicator,day,now,ttl,*,preliminary=False):
    start,stop=gas_day_bounds(day)
    candidates=[o for o in records if o.indicator==indicator and o.period_from<stop and o.period_to>start]
    evidence=[_evidence(o) for o in candidates]
    if not candidates:return None,evidence,"misura_mancante"
    # A conflicting or unaligned overlapping record must not disappear merely
    # because a different valid cell also exists.
    if any(o.gas_day!=day or not exact_gas_day(day,o.period_from,o.period_to)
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
        classes={classify(indicator,o.publication_status) for o in candidates}
        if classes!={"confirmed"} and not (preliminary and classes=={"provisional"}):
            return None,evidence,"flusso_non_confermato"
        if any(t<stop for t in stamps):return None,evidence,"cronologia_non_verificata"
    else:
        cutoff=start if indicator=="Nomination" else stop
        if not preliminary and any(t>cutoff for t in stamps):
            return None,evidence,"programma_aggiornato_dopo_cutoff"
    return candidates[0].value,evidence,None


def _preliminary(binding,latest,indicator,day,now,ttl,*,failed=False):
    """Use one acquired copy, never stitch together cells across releases."""
    start,stop=gas_day_bounds(day)
    empty={"available":False,"reason":None,"actual":None,"programmed":None,
           "delta_gwh_d":None,"delta_pct":None,"flags":[],"evidence":[]}
    def unavailable(reason):return {**empty,"reason":reason}
    if stop>now:return unavailable("giorno_non_concluso")
    if failed or any(s.failed for s in latest):return unavailable("aggiornamento_fallito")
    if not latest:return unavailable("copia_mancante")
    if any(now-s.acquired>ttl for s in latest):return unavailable("copia_non_recente")
    pairs=[]
    for s in latest:
        records=[o for o in s.records if o.point_direction==binding.point_direction
                 and o.infrastructure_id==binding.infrastructure_id and o.mapping_confidence=="confirmed"]
        # Do not silently drop bad overlapping cells. _cell checks all candidates.
        actual,ae,ar=_cell(records,"Physical Flow",day,now,ttl,preliminary=True)
        planned,pe,pr=_cell(records,indicator,day,now,ttl,preliminary=True)
        if ar or pr:return unavailable(ar or pr)
        flags=set()
        if s.partial:flags.add("copia_parziale")
        if ae[0]["publication_class"]=="provisional":flags.add("flusso_provvisorio")
        cutoff=start if indicator=="Nomination" else stop
        if any(_stamp(e["published"])>cutoff for e in pe):flags.add("programma_aggiornato_dopo_cutoff")
        # A same-time tie is not an ordering of editions. Compare values,
        # dates, statuses and source IDs, not the incidental order of rows.
        evidence=sorted(ae+pe,key=lambda e:(e["indicator"],e["source_id"],e["published"],e["acquired"],e["value"]))
        pairs.append((actual,planned,evidence,flags))
    a,p,evidence,flags=pairs[0]
    if any((x,y,e)!=(a,p,evidence) for x,y,e,_ in pairs[1:]):
        return unavailable("edizione_ambigua")
    flags=set().union(*(row[3] for row in pairs))
    if not flags:
        return unavailable("nessun_limite_preliminare_documentato")
    delta=a-p
    return {"available":True,"reason":"programma_nullo" if p==0 else None,
            "actual":str(a),"programmed":str(p),"delta_gwh_d":str(delta),
            "delta_pct":str(100*delta/p) if p>0 else None,
            "flags":sorted(flags),"evidence":evidence}


def _preliminary_copies(binding,copies,latest,day,now,ttl):
    """A flow-only bootstrap cannot attest a missing programme publication.

    Select the newest detailed edition only if all newer/tied bulk editions
    agree with its physical flow. Never resurrect an older detailed edition
    when a newer detailed copy is incomplete, and never stitch cells.
    """
    def bulk(s):
        return (getattr(s,"acquisition_mode","")=="bulk_flow_documentary"
                and "bulk_flow_only" in getattr(s,"partial_reasons",())
                and all(o.indicator=="Physical Flow" for o in s.records))
    if not latest or not all(bulk(s) for s in latest):
        return latest,False
    detailed=[s for s in copies if not bulk(s)]
    if not detailed:return latest,False
    acquired=max(s.acquired for s in detailed)
    selected=[s for s in detailed if s.acquired==acquired]
    start,stop=gas_day_bounds(day)
    def signature(s):
        records=[o for o in s.records if o.point_direction==binding.point_direction
                 and o.infrastructure_id==binding.infrastructure_id and o.mapping_confidence=="confirmed"]
        value,evidence,reason=_cell(records,"Physical Flow",day,now,ttl,preliminary=True)
        if reason:return None
        return value,tuple(sorted({(e["published"],e["publication_class"],e["source_id"]) for e in evidence}))
    reference=signature(selected[0])
    if reference is None or any(signature(s)!=reference for s in selected):
        return latest,False
    newer=[s for s in copies if bulk(s) and s.acquired>=acquired]
    if any(s.failed or signature(s)!=reference for s in newer):return latest,False
    return selected,True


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
        copies=[s for s in snapshots if s.point_direction==point and s.first<=day<=s.last
                and edition_end(s) is not None and edition_end(s)<=now]
        latest=[s for s in copies if s.acquired==max(x.acquired for x in copies)] if copies else []
        copy_diagnostics=sorted([{"first":s.first.isoformat(),"last":s.last.isoformat(),
                                  "acquired":s.acquired.isoformat(),"completed_at":edition_end(s).isoformat(),
                                  "page_manifest":list(getattr(s,"page_manifest",())),
                                  "acquisition_mode":getattr(s,"acquisition_mode","legacy"),
                                  "partial":s.partial,"failed":s.failed,
                                  "partial_reasons":list(getattr(s,"partial_reasons",()) or
                                      (("partial_reason_unverified",) if s.partial else ()))}
                                 for s in latest],key=lambda d:(d["first"],d["last"],d["acquired"],
                                                               d["partial"],d["failed"],d["partial_reasons"]))
        common=("giorno_non_concluso" if stop>now else
                "aggiornamento_fallito" if point in failures or any(s.failed for s in latest) else
                "copia_mancante" if not latest else
                "copia_non_recente" if now-latest[0].acquired>ttl else None)
        actual,ae,ar=_cell(records,"Physical Flow",day,now,ttl)
        for indicator in ("Nomination","Renomination"):
            blockers=scope_blockers(latest,day,("Physical Flow",indicator))
            pair_common=common or ("edizione_ambigua" if "tied_copy_conflict" in blockers else
                                   "copia_parziale" if blockers and any(s.partial for s in latest) else None)
            planned,pe,pr=_cell(records,indicator,day,now,ttl)
            reason=pair_common or ar or pr or ("copia_parziale" if blockers else None)
            row={"point_direction":point,"infrastructure_id":b.infrastructure_id,"label":b.expected_label,
                 "direction":b.direction,"category":categories[b.infrastructure_id],
                 "basis":indicator,"state":"unknown","reason":reason,
                 "actual":str(actual) if actual is not None and not pair_common and not blockers else None,
                 "programmed":str(planned) if planned is not None and not pair_common and not blockers else None,
                 "delta_gwh_d":None,"delta_pct":None,"actual_evidence":ae,"program_evidence":pe,
                 "actual_reason":ar,"program_reason":pr,"covering_copy_diagnostics":copy_diagnostics,
                 "indicator_scope_blockers":list(blockers),
                 "unrelated_local_defects":bool(not blockers and any(s.partial for s in latest))}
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
            preliminary_copies,bulk_verified=_preliminary_copies(b,copies,latest,day,now,ttl)
            row["preliminary"]=(_preliminary(b,preliminary_copies,indicator,day,now,ttl,failed=point in failures)
                                if row["delta_gwh_d"] is None else None)
            preliminary=row["preliminary"]
            if preliminary and preliminary["available"]:
                preliminary["copy_acquired_at"]=preliminary_copies[0].acquired.isoformat()
                if bulk_verified:
                    preliminary["flags"]=sorted(set(preliminary["flags"])|{"copia_massiva_coerente"})
                    preliminary["bulk_checked_at"]=latest[0].acquired.isoformat()
            rows.append(row)
    order={"high":0,"watch":1,"unknown":2,"normal":3}
    rows.sort(key=lambda r:(order[r["state"]],r["point_direction"],r["basis"]))
    counts={basis:{state:sum(r["basis"]==basis and r["state"]==state for r in rows) for state in order}
            for basis in ("Nomination","Renomination")}
    preliminary_counts={basis:sum(r["basis"]==basis and bool((r.get("preliminary") or {}).get("available"))
                                  for r in rows) for basis in ("Nomination","Renomination")}
    return {"version":2,"gas_day":day.isoformat(),"as_of":now.isoformat(),
            "preliminary_counts":preliminary_counts,"preliminary_limitation":PRELIMINARY_LIMITATION,
            "point_directions":len(bindings),"counts":counts,"rows":rows,"unit":"GWh/d",
            "warning_threshold_pct":str(red/2),"high_threshold_pct":str(red),"limitation":LIMITATION,
            "scope":"Punti/direzioni ENTSOG mappati: frontiere, GNL e stoccaggio; nessuna somma nazionale",
            "commercial_imbalance":None}
