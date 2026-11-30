"""Frozen operational briefing from the existing read-only system status.

The briefing is an evidence snapshot, not an instruction to dispatch gas.
No provider refresh, LLM invocation or extra model fit.
"""
from datetime import date,timedelta,timezone
from math import isfinite

from .gas_calendar import closed_gas_day,briefing_gas_day
from .unit_period import REPORT_UNITS, amount_issue, comparable_daily_periods
from .measure_qualification import classify
from .models import Agent,Kind
from .italiano import numero

VERSION=1
KEY="operational_report_v1"
MAX_ALERTS=5


def _iso(value):
    return value.isoformat() if value is not None else None


def _number(value):
    try:
        if isinstance(value,bool):return None
        v=float(value)
        return v if isfinite(v) else None
    except (ValueError,TypeError,OverflowError):
        return None


def _measure(m):
    return {"value":_number(m.value),"unit":m.unit,"period":_iso(m.gas_day),
            "source":m.source,"source_id":m.source_id,"scope":m.scope,
            "status":m.status,"freshness":m.freshness,
            "valid":m.coverage.valid,"expected":m.coverage.expected,
            "published":_iso(m.observed_at),"acquired":_iso(m.retrieved_at),
            "evidence_ids":list(m.evidence_ids)}


def _comparable(current,previous,day):
    return (comparable_daily_periods(current["unit"],day,day-timedelta(days=1))
            and current["value"] is not None and previous["value"] is not None
            and current["period"]==day.isoformat()
            and previous["period"]==(day-timedelta(days=1)).isoformat()
            and all(current[k]==previous[k] for k in ("source_id","scope","unit","expected"))
            and all(r["status"] in ("observed","historical") and r["freshness"]=="fresh"
                    and r["expected"]>0 and r["valid"]==r["expected"] for r in (current,previous)))


def _indicators(status):
    return {"demand":("Prelievi SRG",status.demand_actual),
            "entry":("Ingressi frontiere mappate",status.entry_flow_observed),
            "lng":("Send-out GNL",status.lng_sendout),
            "storage":("Giacenza stoccaggi",status.storage_level)}


def _alert(f):
    return {"id":f.id,"category":f.category,"rule":f.rule,"text":f.description,
            "value":_number(f.observed_value),"unit":f.unit,"threshold":_number(f.threshold),
            "source_id":f.source_id,"acquired":_iso(f.retrieved_at),
            "published":_iso(f.observed_at),"evidence_ids":list(f.evidence_ids)}


def project(status,previous,now,*,target_day=None):
    day=status.gas_day
    expected=target_day or closed_gas_day(now)
    if expected not in (closed_gas_day(now),briefing_gas_day(now)) or day!=expected or previous.gas_day!=day-timedelta(days=1):
        raise ValueError("Giorni gas non allineati")
    from .operational_snapshot import projection_id
    if now.utcoffset() is None:
        raise ValueError("Timestamp con fuso richiesto")
    current_id=getattr(status,"snapshot_id",None)
    prior_id=getattr(previous,"snapshot_id",None)
    for item in (status,previous):
        captured=getattr(item,"captured_at",None)
        if captured is not None and (captured.utcoffset() is None
                or captured.astimezone(timezone.utc)!=now.astimezone(timezone.utc)):
            raise ValueError("Fotografia con acquisizione diversa")
    policy=getattr(status,"snapshot_policy_id",None)
    paired=bool(current_id and prior_id)
    if paired and (not policy or policy!=getattr(previous,"snapshot_policy_id",None)
                   or status.snapshot_scope!="live_cache" or previous.snapshot_scope!="live_cache"
                   or status.captured_at is None or previous.captured_at is None):
        raise ValueError("Fotografie con policy o perimetro incompatibile")
    indicators=[]
    earlier=_indicators(previous)
    inputs=[]
    for key,(label,measure) in _indicators(status).items():
        current,before=_measure(measure),_measure(earlier[key][1])
        prior_measure=earlier[key][1]
        inputs.append({"id":key,**before,"exact_value":str(prior_measure.value) if prior_measure.value is not None else None})
        expected=REPORT_UNITS[key]
        current_issue=amount_issue(measure.value,measure.unit,expected) if measure.value is not None else None
        prior_issue=amount_issue(prior_measure.value,prior_measure.unit,expected) if prior_measure.value is not None else None
        qualification=classify(measure,day,now,expected)
        prior_qualification=classify(prior_measure,day-timedelta(days=1),now,expected)
        for snapshot,computed in ((status,qualification),(previous,prior_qualification)):
            frozen=getattr(snapshot,"indicator_qualifications",{})
            if frozen and frozen.get(key)!=computed:
                raise ValueError("Qualificazione della fotografia incoerente")
        comparable=(qualification["qualified"] and prior_qualification["qualified"] and _comparable(current,before,day))
        delta=_number(measure.value-prior_measure.value) if comparable else None
        if delta is not None and not isfinite(delta):delta=None
        indicators.append({"id":key,"label":label,**current,
                           "unit_value_issue":current_issue,"d1_unit_value_issue":prior_issue,
                           "qualification":qualification,"d1_qualification":prior_qualification,
                           "delta_d1":delta,"d1":before if comparable else None})
    # Explicitly document the limited scope; no national event total.
    monitoring=status.event_monitoring
    counts={c:sum(f.category==c for f in status.attention) for c in ("quality","deviation","capacity","event")}
    operational=[f for f in status.attention if f.category in ("deviation","capacity","event")]
    ordered=sorted(operational,key=lambda f:({"event":0,"capacity":1,"deviation":2}[f.category],f.id))
    components=[{"id":c.id,"label":c.label,**_measure(c.measure)} for c in status.components]
    data={"version":VERSION,"status":"available" if status.source_coverage.valid or any(i["value"] is not None for i in indicators) else "unavailable",
            "captured_at":now.isoformat(),"gas_day":day.isoformat(),"source_status":status.source_status,
            "snapshot_id":current_id,"snapshot_scope":getattr(status,"snapshot_scope",None),
            "acquisition_progress":getattr(status,"acquisition_progress",{}),
            "qualification_schema":getattr(status,"qualification_schema",None),
            "comparison_provenance":{"binding":"paired_frozen" if paired else "unbound",
                "policy_id":policy if paired else None,"previous_snapshot_id":prior_id,
                "previous_gas_day":previous.gas_day.isoformat(),"inputs":inputs},
            "balance":{"valid":status.source_coverage.valid,"expected":status.source_coverage.expected,
                       "reconcilable":status.reconcilable,"message":status.balance_message,
                       "quality":getattr(status,"balance_diagnostics",{}),
                       "components":components},
            "indicators":indicators,"early_warning":getattr(status,"early_warning",{}),"programmed_actual":getattr(status,"programmed_actual",{}),"revision_reconciliation":getattr(status,"revision_reconciliation",{}),"storage_intelligence":getattr(status,"storage_intelligence",{}),"operational_priorities":getattr(status,"operational_priorities",{}),"cross_source_reconciliation":getattr(status,"cross_source_reconciliation",{}),"attention_counts":counts,"attention":[_alert(f) for f in ordered[:MAX_ALERTS]],
            "quality":[_alert(f) for f in status.attention if f.category=="quality"][:MAX_ALERTS],
            "events":{"status":monitoring.get("status","unavailable"),
                      "valid":status.event_coverage.valid,"expected":status.event_coverage.expected,
                      "entsog_gaps":[{"label":r["label"],"direction":r["direction"],"state":r["state"],"reason":r["diagnosis"]}
                                     for r in monitoring.get("entsog_points",[]) if r["state"]!="complete"],
                      "iip_status":monitoring.get("iip_status","unavailable"),
                      "iip_query_status":monitoring.get("iip_query_status","unavailable"),
                      "iip_window_covers_gas_day":monitoring.get("iip_window_covers_gas_day"),
                      "iip_historical_editions":monitoring.get("iip_historical_editions",0),
                      "iip_historical_documented":monitoring.get("iip_historical_documented",0),
                      "documented_count":monitoring.get("documented_count"),"active_event_count":None},
            "limitation":"Solo evidenze già acquisite; perimetro mappato, non bilancio nazionale certificato. Gli scostamenti non dimostrano cause o interruzioni."}
    data["projection_id"]=projection_id(data)
    return data


def capture(run,store,state,now,*,target_day=None):
    """Use one bounded cache read and the existing status/quality rules."""
    day=target_day or closed_gas_day(now)
    if day not in (closed_gas_day(now),briefing_gas_day(now)):
        raise ValueError("Giorno gas del bollettino non valido")
    absent={"version":VERSION,"status":"unavailable","captured_at":now.isoformat(),"gas_day":day.isoformat()}
    if run.source.kind not in (Kind.LIVE,Kind.HISTORICAL) or run.source.archive:
        return {**absent,"reason":"Base dimostrativa o archivio storico: nessuna fotografia corrente associata."}
    from .operational_snapshot import read_view,reusable,freeze,state_for_day
    from .italian_network import load_network_assets
    from .gas_data import source_context
    from .operational_acquisition import journal
    from .system_status import build_status,StatusPolicy
    policy=StatusPolicy(capacity_pct=state.get("system_capacity_pct",90),
                        deviation_pct=state.get("system_deviation_pct",30),
                        baseline_min_days=state.get("system_baseline_min_days",14))
    shared=reusable(state,day,now,policy)
    if shared is not None:
        return shared
    if store is None:
        return {**absent,"reason":"Fotografia verificabile non disponibile: archivio locale non accessibile."}
    network=load_network_assets()
    with read_view(store) as view:
        window=source_context(network,(),state,now,store=view,first=day-timedelta(days=34),last=day)
        base=dict(state,operational_acquisition=journal(view))
        base.pop("last_briefing",None)
        base.pop("last_run",None)
        def for_day(d):
            local=state_for_day(window,base,now,d,all_srg=True)
            return build_status(network,window["snapshots"],local,now,gas_day=d,
                                interruptions=window["interruptions"],policy=policy,
                                health_store=view if d==day else None)
        current=freeze(for_day(day),now,"live_cache",policy)
        return project(current,freeze(for_day(day-timedelta(days=1)),now,"live_cache",policy),now,target_day=day)



def price_line(run):
    """Use only the separately dated ARERA reference, never a spot quote."""
    from .assistant_sources import PRICE,MONTHLY
    public=run.assumptions.get("public_operational_context") or {}
    price=public.get(PRICE)
    if price is None:
        price=public.get(MONTHLY,{}).get("price")
    if run.source.kind==Kind.SYNTHETIC or run.source.archive:
        return None
    if not isinstance(price,dict) or price.get("status") not in ("available","partial","stale"):
        return "CMEM,m ARERA: non disponibile."
    value=_number(price.get("value"))
    try:
        month=date.fromisoformat(price["period"])
        if month.day!=1 or price.get("unit")!="€/MWh" or price.get("grain")!="mese":
            raise ValueError("Periodo o unità non compatibili")
    except (ValueError,TypeError,KeyError):
        return "CMEM,m ARERA: non disponibile."
    if value is None:return "CMEM,m ARERA: non disponibile."
    text=f"CMEM,m ARERA: {numero(value,2)} €/MWh · {month:%Y-%m} · riferimento mensile, non spot"
    delta=_number(price.get("change_pct"))
    if delta is not None:text+=" · mese precedente "+numero(delta,1,signed=True)+"%"
    if price["status"]!="available":text+=" · dato da verificare" if price["status"]=="partial" else " · non recente"
    return text+"."


def lines(run):
    """One shared compact, human-readable snapshot for UI and export."""
    data=run.assumptions.get(KEY)
    if not data:return []
    out=["Giorno gas "+data["gas_day"]+" · fotografia "+data["captured_at"]+
         (" · ID "+data["snapshot_id"][:12] if data.get("snapshot_id") else "")]
    if "balance" not in data:
        out.append(data.get("reason","Fotografia operativa non disponibile."))
        if run.assumptions.get("essential_briefing"):
            price=price_line(run)
            if price:out.append(price)
        return out
    b=data["balance"];e=data["events"]
    quality=b.get("quality") or {}
    qualified=f' · {quality["qualified"]}/{b["expected"]} complete e recenti nel proprio perimetro' if quality else ""
    out.append(f'Bilancio: {b["valid"]}/{b["expected"]} componenti disponibili'+qualified+". "+b["message"]+".")
    from .physical_balance import concise_diagnosis
    diagnosis=concise_diagnosis(quality)
    if diagnosis:out.append(diagnosis)
    for row in data["indicators"]:
        if row["value"] is None:
            if run.assumptions.get("essential_briefing"):out.append(row["label"]+": non disponibile.")
            continue
        label=row["label"]+": "+numero(row["value"],1)+" "+row["unit"]+" · "+row["period"]+" · "+row["source"]
        if row.get("qualification",{}).get("state")=="review":label+=" · Da verificare"
        elif row.get("unit_value_issue"):label+=" · unità o valore da verificare"
        if row["period"]!=data["gas_day"]:label+=" · periodo precedente"
        if row["status"]=="estimated":label+=" · stima"
        if row["freshness"]=="stale":label+=" · copia non recente o aggiornamento fallito"
        elif row["freshness"]!="fresh":label+=" · dato da verificare"
        if row["valid"]!=row["expected"]:label+=f' · {row["valid"]}/{row["expected"]} osservazioni'
        if row["delta_d1"] is not None:label+=" · D−1 "+numero(row["delta_d1"],1,signed=True)+" "+row["unit"]
        out.append(label)
    if run.assumptions.get("essential_briefing"):
        price=price_line(run)
        if price:out.append(price)
    state={"unavailable":"non disponibile","partial":"parziale","complete_mapped_scope":"verificato nel perimetro mappato"}.get(e["status"],"non verificato")
    iip={"window_unverified":"periodo non verificato","unavailable":"non disponibile","partial":"parziale","stale":"non recente","complete":"completo nel periodo"}.get(e["iip_status"],"non verificato") if run.assumptions.get("essential_briefing") else e["iip_status"]
    out.append(f'Monitoraggio eventi {state} · ENTSOG {e["valid"]}/{e["expected"]} punti/direzioni · IIP {iip}. Totale eventi attivi non determinabile.')
    if e.get("iip_status")=="window_unverified" and e.get("iip_historical_editions"):
        out.append(f'IIP: {e["iip_historical_editions"]} edizioni precedenti consultate · avvisi documentati, non copertura storica certificata.')
    warning=data.get("early_warning",{})
    if warning:
        counts=warning["counts"]
        out.append(f'Monitor anomalie: {counts["high"]} sopra soglia alta · {counts["watch"]} attenzione · {counts["unknown"]} non valutabili · {counts["normal"]} entro soglia.')
        for item in [r for r in warning["rows"] if r["state"] in ("high","watch")][:2]:
            from decimal import Decimal
            out.append("Screening: "+item["label"]+" · "+numero(Decimal(item["score"]),2,signed=item["score_unit"]=="%")+" "+item["score_unit"]+
                       (" D−1" if item["rule"]=="d1_pct" else " rispetto ai 7 giorni precedenti"))
    comparison=data.get("programmed_actual",{})
    if comparison:
        c=comparison["counts"]["Nomination"]
        out.append(f'Nomina pubblicata vs flusso · {c["high"]+c["watch"]} scostamenti sopra soglia · {c["unknown"]} non valutabili · {comparison["point_directions"]} punti/direzioni mappati.')
        top=next((r for r in comparison["rows"] if r["basis"]=="Nomination" and r["state"] in ("high","watch")),None)
        if top:
            from decimal import Decimal
            out.append("Scostamento da nomina: "+top["label"]+" · "+top["direction"]+" · "+numero(Decimal(top["delta_pct"]),2,signed=True)+"% (confronto retrospettivo).")
    revisions=data.get("revision_reconciliation",{})
    if revisions:
        c=revisions["counts"]
        out.append(f'Revisioni ENTSOG · {c["value_changed"]} valori modificati · {c["status_changed"]} stati modificati · {c["conflict"]} conflitti · {c["missing"]} non restituiti · {c["unknown"]} non confrontabili. Solo edizioni conservate.')
        lineage=revisions.get("lineage_summary",{})
        if lineage.get("older_conflict_rows"):
            out.append(f'Revisioni ENTSOG · {lineage["older_conflict_rows"]} celle con conflitti in transizioni precedenti conservate; non risolti dal solo ultimo confronto.')
    storage=data.get("storage_intelligence",{})
    if storage and storage["stock_delta_d7_twh"] is not None:
        from decimal import Decimal
        out.append("Stoccaggi AGSI+ Italia · Δ giacenza D−7: "+numero(Decimal(storage["stock_delta_d7_twh"]),2,signed=True)+" TWh · confronto di giacenze pubblicate, non erogabilità.")
    if data["attention_counts"]["quality"]:
        out.append(f'Qualità: {data["attention_counts"]["quality"]} segnalazioni da verificare.')
    for item in data["attention"][:2]:
        out.append("Attenzione: "+item["text"]+" · "+item["source_id"])
    return out


def priorities(run):
    data=run.assumptions.get(KEY,{})
    result=[]
    queue=data.get("operational_priorities",{})
    if queue.get("rows"):
        result=[g["title"]+": "+g["signals"][0]["detail"]+" · "+g["next_check"] for g in queue["rows"][:3]]
        if any(f.severity=="high" for f in run.findings):
            result.insert(0,"Verificare i rilievi ad alta priorità dell’analisi.")
        forecast=run.results.get(Agent.FORECAST)
        validation=forecast.values.get("forecast",{}).get("selection_validation",{}) if forecast and forecast.status=="completed" else {}
        if validation.get("status")=="evaluated" and (not (validation.get("beats_baseline") or validation.get("matches_baseline")) or validation.get("deterioration")):
            result.insert(0,"Verificare la previsione rispetto al riferimento stagionale e agli errori recenti.")
        return result[:3]
    if any(f.severity=="high" for f in run.findings):
        result.append("Verificare i rilievi ad alta priorità dell’analisi.")
    if data.get("status")!="available" or not data.get("balance",{}).get("reconcilable"):
        quality=data.get("balance",{}).get("quality") or {}
        pending=[r for r in quality.get("components",[]) if r.get("state")!="qualified"
                 and r.get("primary_reason") not in ("authorized_daily_source_missing","physical_boundary_stocks_missing")
                 and r.get("label") and r.get("next_check")]
        if pending:
            result.append(pending[0]["label"]+": "+pending[0]["next_check"])
        else:
            result.append("Completare e verificare le componenti del bilancio mancanti o non confrontabili.")
    if data.get("events",{}).get("status")!="complete_mapped_scope":
        gaps=data.get("events",{}).get("entsog_gaps",[])
        if gaps:
            result.append("ENTSOG · "+gaps[0]["label"]+" ("+gaps[0]["direction"]+"): "+gaps[0]["reason"]+". Verificare anche IIP; non inferire assenza di eventi.")
        else:
            result.append("Verificare copertura ENTSOG e avvisi IIP; non inferire assenza di eventi.")
    if data.get("attention"):
        result.append("Controllare le evidenze degli scostamenti e degli avvisi pubblicati, senza dedurre cause non documentate.")
    forecast=run.results.get(Agent.FORECAST)
    validation=forecast.values.get("forecast",{}).get("selection_validation",{}) if forecast and forecast.status=="completed" else {}
    if validation.get("status")=="evaluated" and (not (validation.get("beats_baseline") or validation.get("matches_baseline")) or validation.get("deterioration")):
        result.insert(0,"Verificare la previsione rispetto al riferimento stagionale e agli errori recenti.")
    return result[:3]


def forecast_line(run):
    result=run.results.get(Agent.FORECAST)
    if (run.assumptions.get("supervisor_decisions_v1",{}).get("validation")=="failed"
        or any(f.id in ("forecast-timing","forecast-interval","market-gap") and f.severity=="high" for f in run.findings)):
        return "Previsione: da verificare prima dell’utilizzo (validazione indipendente)."
    forecast=result.values.get("forecast",{}) if result and result.status=="completed" else {}
    points=forecast.get("points",[])
    if not points or _number(points[0].get("estimate")) is None:
        return "Previsione: non disponibile."
    point=points[0]
    unit="GWh/mese" if run.source.grain=="monthly" else "GWh/giorno gas"
    label="Stima da dati storici o non recenti" if run.source.archive or run.source.refresh_failed or any(f.id=="stale" for f in run.findings) else "Stima"
    if run.source.kind==Kind.SYNTHETIC:label="Stima dimostrativa"
    text=label+": "+numero(point["estimate"],1)+" "+unit+" · "+point["period"]+" · "+run.source.name
    validation=forecast.get("selection_validation",{})
    if validation.get("status")=="evaluated":
        text+=(" · MAE regola adattiva " if validation.get("policy") in ("adaptive_v1","guarded_v2") else " · MAE verifica ")+numero(validation["test_mae"],1)+" "+unit
        from .predictive_validation import decision_label
        decision=decision_label(validation)
        if decision:text+=" · "+decision.rstrip(".")
        if validation.get("matches_baseline"):text+=" · pari al riferimento stagionale"
        elif not validation.get("beats_baseline"):text+=" · non supera riferimento stagionale"
    elif validation.get("status")=="insufficient":
        text+=" · selezione non verificabile"
    return text+"."


def render(run):
    import streamlit as st
    st.markdown("**Bollettino essenziale · dati e calcoli locali**" if run.assumptions.get("essential_briefing") else "**Lettura operativa · regole locali**")
    for line in lines(run):st.text(line)
    st.text(forecast_line(run))
    items=priorities(run)
    if items:
        st.markdown("**Priorità di verifica**")
        for i,priority in enumerate(items,1):st.text(f"{i}. {priority}")
    with st.expander("Evidenze della fotografia operativa"):
        st.json(run.assumptions[KEY],expanded=False)
