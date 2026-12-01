"""Read-only reconciliation of retained ENTSOG daily publication editions.

Distinguish changes between acquired copies from explicitly timestamped source
revisions. Absence from a response is not a provider withdrawal or zero.
"""
from datetime import datetime, timezone
from hashlib import sha256
import json
from decimal import Decimal,InvalidOperation
from .gas_calendar import gas_day_bounds
from .unit_period import exact_gas_day
from .italian_network import verified_bindings
from .entsog_publication import classify
from .indicator_qualification import scope_blockers
from .temporal_provenance import edition_end,page_times

INDICATORS=("Physical Flow","Nomination","Renomination")
MAX_LINEAGE_ACQUISITIONS=4
LIMITATION=("Confronto delle sole edizioni conservate e revisioni documentate; "
            "non storico completo, non rettifica commerciale, non allocazione né fattura. "
            "Un dato non restituito non equivale a zero o revoca.")


def _stamp(value):
    try:
        dt=datetime.fromisoformat(value.replace("Z","+00:00"))
        return dt.astimezone(timezone.utc) if dt.utcoffset() is not None else None
    except (ValueError,TypeError,AttributeError):return None


def _value(value):
    try:
        if isinstance(value,bool):return None
        v=Decimal(str(value))
        return v if v.is_finite() and v>=0 else None
    except (InvalidOperation,ValueError,TypeError):return None


def _edition(value,status,published,acquired,source_id,quality,source_url):
    return {"value":str(value) if value is not None else None,"status":str(status),
            "published":published.isoformat() if published else None,"acquired":acquired.isoformat(),
            "source_id":str(source_id),"quality":quality,"source_url":source_url}


def _cell(copies,b,indicator,day,*,documentary=False):
    """Tied acquisitions must agree including absence and publication identity."""
    start,stop=gas_day_bounds(day)
    results=[]
    blockers=scope_blockers(copies,day,(indicator,))
    if blockers:
        # Only known pagination/bulk limitations may be bypassed, for
        # documentary positive evidence alone. Never infer absence.
        allowed={"pagination_unverified","bulk_flow_only"}
        if not documentary or not set(blockers)<=allowed:
            return None,("edizione_ambigua" if "tied_copy_conflict" in blockers else "copia_parziale_o_fallita")
        from .temporal_provenance import record_vintage_valid
        if any(s.failed or not record_vintage_valid(s) or len(page_times(s))!=1
               or ("bulk_flow_only" in getattr(s,"partial_reasons",()) and indicator!="Physical Flow")
               for s in copies):
            return None,"copia_parziale_o_fallita"
    for copy in copies:
        candidates=[o for o in copy.records if o.indicator==indicator and o.period_from<stop and o.period_to>start]
        if not candidates:
            if documentary:return None,"cella_non_restituita"
            results.append(None);continue
        cells=[]
        for o in candidates:
            t=_stamp(o.observed_at);v=_value(o.value)
            if (o.point_direction!=b.point_direction or o.infrastructure_id!=b.infrastructure_id
                or o.mapping_confidence!="confirmed" or o.gas_day!=day or not exact_gas_day(day,o.period_from,o.period_to)
                or o.unit!="GWh/d" or o.quality_status!="valid" or v is None or t is None
                or t>o.retrieved_at or o.retrieved_at not in page_times(copy)):
                return None,"cella_non_qualificata"
            if indicator=="Physical Flow" and (t<stop or classify(indicator,o.publication_status) not in ("confirmed","provisional")):
                return None,"cella_non_qualificata"
            cells.append(_edition(v,classify(indicator,o.publication_status),t,o.retrieved_at,o.source_id,o.quality_status,o.source_url))
        if any(c!=cells[0] for c in cells[1:]):return None,"edizione_ambigua"
        results.append(cells[0])
    if not results or any(r!=results[0] for r in results[1:]):return None,"edizione_ambigua"
    return results[0],None


def _source_previous(copies,b,indicator,day,current):
    """Previous source revision in the latest retained response only.

    No acquisition timestamp is invented for earlier source publications.
    """
    start,stop=gas_day_bounds(day)
    histories=[]
    for copy in copies:
        records=[o for o in copy.records if o.indicator==indicator and o.gas_day==day
                 and o.point_direction==b.point_direction and exact_gas_day(day,o.period_from,o.period_to)]
        if len(records)!=1:return None,"storico_revisioni_non_verificato"
        o=records[0];versions={}
        for rev in o.revisions:
            if not isinstance(rev,dict):return None,"storico_revisioni_non_verificato"
            t=_stamp(rev.get("observed_at"));v=_value(rev.get("value"))
            if (t is None or t>o.retrieved_at or v is None or rev.get("quality_status")!="valid"
                or not rev.get("source_id") or _stamp(rev.get("source_period_from"))!=start
                or _stamp(rev.get("source_period_to"))!=stop):
                return None,"storico_revisioni_non_verificato"
            status=classify(indicator,rev.get("publication_status"))
            if indicator=="Physical Flow" and (t<stop or status not in ("confirmed","provisional")):
                return None,"storico_revisioni_non_verificato"
            item=_edition(v,status,t,o.retrieved_at,rev["source_id"],"valid",o.source_url)
            item["acquired"]=None
            item["documented_in_acquisition"]=o.retrieved_at.isoformat()
            if t in versions and versions[t]!=item:return None,"edizione_ambigua"
            versions[t]=item
        if len(versions)<2:return None,"seconda_edizione_mancante"
        times=sorted(versions)
        latest=versions[times[-1]]
        if any(latest[k]!=current[k] for k in ("value","status","published","source_id","source_url")):
            return None,"storico_revisioni_non_verificato"
        histories.append(versions[times[-2]])
    if not histories or any(h!=histories[0] for h in histories[1:]):return None,"edizione_ambigua"
    return histories[0],None


def _compare(before,after):
    if before is None and after is None:return "unknown","nessuna_cella",None
    if before is None:return "new","nuova_nella_copia",None
    if after is None:return "missing","non_restituita_nella_copia",None
    a,b=_stamp(before["published"]),_stamp(after["published"])
    if b<a:return "conflict","pubblicazione_regredita",None
    if before["source_url"]!=after["source_url"]:return "conflict","fonte_diversa",None
    old,new=Decimal(before["value"]),Decimal(after["value"])
    changed=old!=new or before["status"]!=after["status"]
    if a==b and changed:return "conflict","stesso_timestamp_dati_diversi",None
    if old!=new:return "value_changed","valore_rettificato",str(new-old)
    if before["status"]!=after["status"]:return "status_changed","stato_modificato","0"
    if a!=b:return "republished","nuova_pubblicazione_stesso_valore","0"
    return "unchanged","nessuna_variazione_nelle_due_edizioni","0"


def _fingerprint(b,indicator,day,cell):
    if cell is None:return None
    payload={"point_direction":b.point_direction,"indicator":indicator,"gas_day":str(day),"cell":cell}
    return sha256(json.dumps(payload,sort_keys=True,ensure_ascii=False,separators=(",",":")).encode()).hexdigest()


def _magnitude(before,delta):
    if delta is None:return {"absolute_gwh_d":None,"absolute_pct":None,"materiality":"not_assessed"}
    value=Decimal(delta)
    base=Decimal(before["value"])
    return {"absolute_gwh_d":str(abs(value)),
            "absolute_pct":str(abs(value)*100/base) if base>0 else None,
            "materiality":"not_assessed"}


def _lineage(editions,times,b,indicator,day):
    """Bounded adjacent acquisition comparisons; never bridge an invalid edition."""
    selected=list(reversed(times[:MAX_LINEAGE_ACQUISITIONS]))
    cells=[_cell(editions[t],b,indicator,day) for t in selected]
    entries=[]
    for t,(cell,issue) in zip(selected,cells):
        entries.append({"copy_at":t.isoformat(),"copy_count":len(editions[t]),
                        "state":"unqualified" if issue else "not_returned" if cell is None else "documented",
                        "reason":issue,"cell":cell,"evidence_id":_fingerprint(b,indicator,day,cell)})
    transitions=[]
    for i in range(1,len(selected)):
        old,new=selected[i-1:i+1]
        before,bi=cells[i-1];after,ai=cells[i]
        overlap=any(edition_end(s)>=new for s in editions[old])
        if overlap or bi or ai:
            state,reason,delta="unknown","finestre_acquisizione_sovrapposte" if overlap else bi or ai,None
        else:
            state,reason,delta=_compare(before,after)
        transitions.append({"from":old.isoformat(),"to":new.isoformat(),"state":state,
                            "reason":reason,"delta_gwh_d":delta,**_magnitude(before,delta),
                            "before_id":entries[i-1]["evidence_id"],"after_id":entries[i]["evidence_id"]})
    # Explicit older findings survive a subsequently unchanged latest pair.
    older=transitions[:-1]
    return {"acquisitions":entries,"transitions":transitions,"truncated":len(times)>len(selected),
            "older_conflicts":sum(t["state"]=="conflict" or t["reason"]=="edizione_ambigua" for t in older),
            "older_changes":sum(t["state"] in ("value_changed","status_changed") for t in older),
            "complete_history":False}


def _documentary(editions,times,b,indicator,day,failed):
    result={"available":False,"reason":"seconda_edizione_mancante","state":"unknown",
            "before":None,"after":None,"delta_gwh_d":None,"delta_pct":None,
            "publication_confirmed":False,"revision_scope_verified":False}
    if failed:return {**result,"reason":"aggiornamento_fallito"}
    # A flow-only edition is not an acquisition of a programme. Preserve
    # chronology of actual detailed editions; never skip a failed relevant copy.
    if indicator!="Physical Flow":
        editions={t:[s for s in editions[t] if getattr(s,"acquisition_mode","")!="bulk_flow_documentary"]
                  for t in times}
        times=[t for t in times if editions[t]]
    if not times:return result
    after,issue=_cell(editions[times[0]],b,indicator,day,documentary=True)
    if issue or after is None:return {**result,"reason":issue or "cella_non_restituita"}
    result["after"]=after
    if len(times)>=2:
        if any(edition_end(s)>=times[0] for s in editions[times[1]]):
            return {**result,"reason":"finestre_acquisizione_sovrapposte"}
        before,issue=_cell(editions[times[1]],b,indicator,day,documentary=True)
        basis="retained_copies"
    else:
        before,issue=_source_previous(editions[times[0]],b,indicator,day,after)
        basis="source_revisions"
    if issue or before is None:return {**result,"reason":issue or "cella_non_restituita"}
    state,reason,delta=_compare(before,after)
    return {**result,"available":True,"state":state,"reason":reason,"basis":basis,
            "before":before,"delta_gwh_d":delta,
            "delta_pct":str(100*Decimal(delta)/Decimal(before["value"])) if delta is not None and Decimal(before["value"])>0 else None,
            "flags":["documentary_only","revision_scope_unverified"]}


def reconcile(network,snapshots,day,now,*,failures=()):
    if now.utcoffset() is None:raise ValueError("Timestamp con fuso richiesto")
    start,stop=gas_day_bounds(day)
    bindings=sorted(verified_bindings(network),key=lambda b:b.point_direction)
    rows=[]
    for b in bindings:
        editions={}
        for s in snapshots:
            if (s.point_direction==b.point_direction and s.first<=day<=s.last
                and edition_end(s) is not None and edition_end(s)<=now):
                editions.setdefault(s.acquired,[]).append(s)
        times=sorted(editions,reverse=True)
        for indicator in INDICATORS:
            row={"point_direction":b.point_direction,"infrastructure_id":b.infrastructure_id,
                 "label":b.expected_label,"direction":b.direction,"indicator":indicator,"gas_day":str(day),
                 "unit":"GWh/d","state":"unknown","reason":"seconda_edizione_mancante",
                 "basis":None,"before":None,"after":None,"delta_gwh_d":None,
                 "delta_pct":None,"retained_acquisitions":len(times),
                 "latest_refresh_failed":b.point_direction in failures,
                 "absolute_gwh_d":None,"absolute_pct":None,"materiality":"not_assessed",
                 "lineage":None}
            rows.append(row)
            row["documentary"]=(_documentary(editions,times,b,indicator,day,b.point_direction in failures)
                                if stop<=now else None)
            if stop>now:row["reason"]="giorno_non_concluso";continue
            if not times:row["reason"]="copia_mancante";continue
            if len(times)>=2:row["lineage"]=_lineage(editions,times,b,indicator,day)
            after,issue=_cell(editions[times[0]],b,indicator,day)
            row["after"]=after
            if issue:row["reason"]=issue;continue
            if len(times)>=2:
                if any(edition_end(s)>=times[0] for s in editions[times[1]]):
                    row["reason"]="finestre_acquisizione_sovrapposte";continue
                before,issue=_cell(editions[times[1]],b,indicator,day)
                row["before"]=before
                if issue:row["reason"]=issue;continue
                row["basis"]="retained_copies"
                row["previous_copy_at"]=times[1].isoformat()
                row["latest_copy_at"]=times[0].isoformat()
            elif after is not None:
                before,issue=_source_previous(editions[times[0]],b,indicator,day,after)
                if issue:row["reason"]=issue;continue
                row["before"]=before
                row["basis"]="source_revisions"
            else:continue
            state,reason,delta=_compare(before,after)
            row.update(state=state,reason=reason,delta_gwh_d=delta,**_magnitude(before,delta))
            if delta is not None and Decimal(before["value"])>0:
                row["delta_pct"]=str(100*Decimal(delta)/Decimal(before["value"]))
    order={"conflict":0,"missing":1,"value_changed":2,"status_changed":3,"new":4,
           "republished":5,"unknown":6,"unchanged":7}
    rows.sort(key=lambda r:(order[r["state"]],r["point_direction"],r["indicator"]))
    counts={s:sum(r["state"]==s for r in rows) for s in order}
    return {"version":1,"gas_day":str(day),"as_of":now.isoformat(),"counts":counts,"rows":rows,
            "point_directions":len(bindings),"limitation":LIMITATION,"scope":"ENTSOG · punti/direzioni mappati",
            "compared":sum(v for k,v in counts.items() if k not in ("unknown","conflict")),
            "lineage_summary":{"older_conflict_rows":sum(bool((r["lineage"] or {}).get("older_conflicts")) for r in rows),
                               "older_change_rows":sum(bool((r["lineage"] or {}).get("older_changes")) for r in rows),
                               "max_acquisitions_per_cell":MAX_LINEAGE_ACQUISITIONS},
            "documentary_summary":{"available":sum(bool((r["documentary"] or {}).get("available")) for r in rows if r["state"]=="unknown"),
                "changes":sum((r["documentary"] or {}).get("state") in ("value_changed","status_changed") for r in rows if r["state"]=="unknown"),
                "conflicts":sum((r["documentary"] or {}).get("state")=="conflict" for r in rows if r["state"]=="unknown"),
                "qualification_changed":False},
            "complete_revision_history":False}
