"""Compact presentation of the shared read-only system-status model."""
from dataclasses import asdict
from datetime import timedelta
from html import escape
import json

import streamlit as st

from .italiano import data_it, numero
from .system_status import StatusPolicy
from .visuals import chip, kpi_grid, local_time
from .freshness import measure_evidence, label as freshness_label, timestamp
from .models import utc_now
from .operational_snapshot import state_export,quality_export
from .direction_ui import arrow_text

DAY_KEY = "system_status_gas_day"
SELECTED_DAY = "system_status_selected_gas_day"
REQUESTED_DAY = "system_status_requested_gas_day"
ARCHIVE_KEY = "operational_historical_archive"
KINDS = {"observed":"Osservato", "estimated":"Stimato", "historical":"Storico", "unavailable":"N/A"}


def policy():
    return StatusPolicy(capacity_pct=st.session_state.get("system_capacity_pct", 90),
        deviation_pct=st.session_state.get("system_deviation_pct", 30),
        baseline_min_days=st.session_state.get("system_baseline_min_days", 14))


def header(status, *, include_metrics=True, compact=False):
    st.session_state[SELECTED_DAY] = status.gas_day
    with st.container(key="system_status_header"):
        label, date_col, settings = st.columns([3, 1.2, .6], vertical_alignment="bottom")
        with label:
            day_status = {"active":"Giorno gas attivo", "last_completed":"Ultimo giorno gas concluso", "historical":"Giorno gas storico"}[status.gas_day_status]
            data_status = {"stale":"Dati da aggiornare", "partial":"Dati parziali", "observed":"Dati osservati", "unavailable":"Dati non disponibili"}[status.source_status]
            st.html('<div class="gas-map-status" role="status" aria-atomic="true">'+chip(day_status, "historical" if status.gas_day_status == "historical" else "ok")
                    +chip(data_status, "review" if status.source_status != "observed" else "ok")+'</div>')
            st.caption(f"{status.source_coverage.valid}/{status.source_coverage.expected} componenti · "
                       f"06:00–06:00 (ora italiana) · {status.hours} ore")
            if status.snapshot_id and not compact:
                st.caption("Fotografia "+status.snapshot_id[:12]+" · "+local_time(status.captured_at))
            if status.acquisition_progress.get("in_progress"):
                st.caption("Fotografia acquisita durante l’aggiornamento delle fonti.")
            entsog_lane=status.acquisition_progress.get("lanes",{}).get("entsog",{})
            if entsog_lane.get("state")=="deferred":
                attempted=entsog_lane.get("attempted",0)
                planned=entsog_lane.get("planned",0)
                note=f"ENTSOG · acquisizione e storico: {attempted}/{planned} attività contabilizzate"
                if entsog_lane.get("stop_reason")=="provider_pause":
                    note+=" · pausa provider"
                    retry=timestamp(entsog_lane.get("provider_retry_at"))
                    if retry:note+=" · ripresa eleggibile "+local_time(retry)
                    evidence=entsog_lane.get("provider_throttle_evidence",{})
                    if evidence.get("http_status"):note+=" · HTTP "+str(evidence["http_status"])
                else:
                    note+=" · attività rinviate; causa puntuale non verificata"
                st.caption(note)
        with date_col:
            if REQUESTED_DAY not in st.session_state and DAY_KEY in st.session_state:
                st.session_state[DAY_KEY] = status.gas_day
            st.date_input("Giorno gas", value=status.gas_day,
                max_value=status.active_gas_day, min_value=status.active_gas_day.replace(year=2000, month=1, day=1),
                key=DAY_KEY, format="DD/MM/YYYY", on_change=_remember_day)
        with settings, st.popover("Soglie", icon=None if compact else ":material/tune:", width="stretch"):
            if compact and status.snapshot_id:
                st.caption("Fotografia "+status.snapshot_id[:12]+" · "+local_time(status.captured_at))
            st.caption("Soglie per gli indicatori, non limiti ufficiali.")
            st.number_input("Utilizzo capacità · %", min_value=1, max_value=200, value=90, key="system_capacity_pct")
            st.number_input("Scarto mediana / soglia alta D−1 · %", min_value=1, max_value=1000, value=30, key="system_deviation_pct",
                help="Per gli aggregati D−1 la soglia di attenzione è metà di quella alta.")
            st.number_input("Giorni minimi per il confronto", min_value=3, max_value=28, value=14, key="system_baseline_min_days")
            latest = data_it(status.latest_observed_gas_day) if status.latest_observed_gas_day else "N/A"
            st.caption(f"Ultimo giorno osservato: {latest} · ultimo giorno concluso: {data_it(status.last_completed_gas_day)}")
        if not include_metrics:
            with st.container(key="system_day_nav"):
                previous, following, latest = st.columns([1,1,2],gap="small")
                earliest = status.active_gas_day.replace(year=2000,month=1,day=1)
                previous.button("−1 giorno",key="system_day_prev",
                    disabled=status.gas_day<=earliest,width="stretch",on_click=_choose_day,
                    args=(max(earliest,status.gas_day-timedelta(days=1)),),help="Giorno gas precedente")
                following.button("+1 giorno",key="system_day_next",
                    disabled=status.gas_day>=status.active_gas_day,width="stretch",on_click=_choose_day,
                    args=(min(status.active_gas_day,status.gas_day+timedelta(days=1)),),help="Giorno gas successivo")
                available=status.latest_observed_gas_day
                latest.button("Ultimo dato",key="system_day_latest",
                    disabled=available is None or status.gas_day==available,width="stretch",
                    on_click=_choose_day,args=(available,),help="Ultimo giorno con osservazioni disponibili, anche storiche")
    if include_metrics:
        metrics(status)


def kpi_detail(m, selected_day, now, qualification, *, observed_coverage=None):
    """Show acquisition vintage separately from publication/coverage quality."""
    parts=[m.source, data_it(m.gas_day), f"{m.coverage.valid}/{m.coverage.expected}"]
    if m.value is not None and m.gas_day != selected_day:
        parts.append("Ultimo dato pubblicato")
    if observed_coverage is not None:
        parts.append(f"Osservati {observed_coverage.valid}/{observed_coverage.expected}")
    if m.status=="estimated":
        parts.append("Stimato")
    if m.value is None and 0<m.coverage.valid<m.coverage.expected:
        parts.append("Totale non disponibile")
    at=timestamp(m.retrieved_at)
    if at is not None and at<=now and (m.value is not None or m.coverage.valid):
        parts.append("Acq. "+local_time(at))
    if m.freshness=="stale":
        parts.append("Copia da aggiornare")
        if m.value is not None:
            parts.append("ultima copia valida")
    elif qualification["state"]=="review":
        if any("pubblicazione" in w.casefold() and ("non confermat" in w.casefold() or "provvisori" in w.casefold())
               for w in m.warnings):
            parts.append("Pubblicazione non confermata")
        else:
            parts.append("Da verificare")
    return " · ".join(parts)


def metrics(status, *, include_gme=True):
    demand = status.demand_forecast if status.demand_actual.value is None and status.demand_forecast.value is not None else status.demand_actual
    cards = []
    from .measure_qualification import classify
    from .unit_period import REPORT_UNITS
    now=status.captured_at or utc_now()
    for key, label, m in (("entry","Ingressi stimati dalla fonte" if status.entry_flow_observed.status == "estimated" else "Ingressi osservati", status.entry_flow_observed), ("lng","GNL immesso in rete", status.lng_sendout),
                     ("storage","Gas in stoccaggio", status.storage_level),
                     ("demand","Prelievi rete Snam" if demand is status.demand_actual else "Prelievi rete Snam · previsione", demand)):
        frozen=getattr(status,"indicator_qualifications",{})
        qualification=(frozen.get(key) if key!="demand" or demand is status.demand_actual else None)
        if qualification is None:qualification=classify(m,status.gas_day,now,REPORT_UNITS[key])
        detail=kpi_detail(m,status.gas_day,now,qualification,
                          observed_coverage=status.demand_actual.coverage if key=="demand" and demand is not status.demand_actual else None)
        cards.append((label, m.value, m.unit, detail, 1, ""))
    with st.container(key="system_status_kpis"):
        kpi_grid(cards)
    from .gme_market import api_configured as gme_configured
    if include_gme and gme_configured():
        from .gme_market_page import overview_kpis
        overview_kpis(status.gas_day)


def _choose_day(day):
    st.session_state[DAY_KEY] = day
    _remember_day()


def _remember_day():
    st.session_state[SELECTED_DAY] = st.session_state[DAY_KEY]
    st.session_state[REQUESTED_DAY] = st.session_state[DAY_KEY]


def balance(status, *, compact=False):
    coverage=f"{status.source_coverage.valid}/{status.source_coverage.expected} componenti"
    layout=st.expander("Bilancio giornaliero · "+coverage) if compact else st.container(key="system_daily_balance")
    with layout:
        if not compact:
            st.subheader("Bilancio giornaliero")
            st.caption(coverage+" · "+data_it(status.gas_day))
        for side, label in (("supply", "Afflussi"), ("outflow", "Domanda e uscite")):
            cells = []
            for component in status.components:
                if component.side != side:
                    continue
                m = component.measure
                value = numero(m.value, 1) if m.value is not None else "N/A"
                warnings = " · ".join(m.warnings)
                tooltip = f"{m.scope}. {warnings}. Pubblicato: {local_time(m.observed_at)}. Acquisito: {local_time(m.retrieved_at)}"
                cells.append('<div class="gas-balance-cell" title="'+escape(tooltip, quote=True)+'">'
                    +'<span class="gas-balance-label">'+escape(component.label)+'</span>'
                    +'<strong>'+escape(value)+' <small>'+escape(m.unit)+'</small></strong>'
                    +'<span class="gas-balance-meta">'+escape(m.source)+' · '+escape(data_it(m.gas_day))+'</span>'
                    +'<span class="gas-balance-meta">'+KINDS[m.status]+f' · {m.coverage.valid}/{m.coverage.expected}'+'</span>'
                    +('</div>' if not warnings else '<span class="gas-balance-note">'+escape(warnings)+'</span></div>'))
            st.html('<div class="gas-balance-side">'+label+'</div><div class="gas-balance-strip">'+''.join(cells)+'</div>')
        if not compact:
            st.caption(status.balance_message)
        with st.expander("Dati, periodi e copertura"):
            d=status.balance_diagnostics
            if d:
                st.caption(f'{d["qualified"]}/{d["expected"]} componenti con dati completi, osservati e recenti nel proprio perimetro.')
            st.caption("Copertura = componenti disponibili, anche parziali; non quota del bilancio fisico. Ingressi escluso GNL; prelievi SRG distinti dalle importazioni. Aggregati sovrapposti non sommati.")
            issues=[r for r in d.get("components",[]) if r.get("state")!="qualified" and r.get("primary_reason")]
            if issues:
                st.caption("Perché le componenti non sono qualificate")
                st.dataframe([{"Componente":r["label"],"Diagnosi":r["diagnosis"],"Prossima verifica":r["next_check"]}
                              for r in issues],hide_index=True,width="stretch")
                if any(r["id"] in ("production","linepack") for r in issues):
                    from .physical_source_review_page import panel as physical_review
                    physical_review(status.gas_day)
            st.dataframe([{"Componente":c.label, "Valore":str(c.measure.value) if c.measure.value is not None else None,
                "Unità":c.measure.unit, "Giorno gas":c.measure.gas_day, "Fonte":c.measure.source_id,
                "Stato":KINDS[c.measure.status], "Freschezza":freshness_label(measure_evidence(c.measure,status.captured_at or utc_now())),
                "Copertura":f"{c.measure.coverage.valid}/{c.measure.coverage.expected}",
                "Pubblicato":local_time(c.measure.observed_at), "Acquisito":local_time(c.measure.retrieved_at),
                "Perimetro":c.measure.scope, "Note":" · ".join(c.measure.warnings)} for c in status.components],
                hide_index=True, width="stretch")
            cross=getattr(status,"cross_source_reconciliation",{})
            if cross.get("rows"):
                from .cross_source import reason_label
                st.caption("Confrontabilità tra fonti · nessuna equivalenza presunta")
                st.dataframe([{"Confronto":r["label"],
                               "Stato":{"not_comparable":"Non confrontabile","agreement":"Concordanza","discrepancy":"Discrepanza"}[r["state"]],
                               "Motivo":" · ".join(reason_label(x) for x in r["reasons"]),
                               "Δ":r["delta"]} for r in cross["rows"]],hide_index=True,width="stretch")
            from .source_health import core_source_review
            from .operational_snapshot import source_acceptance_bundle
            review=core_source_review(status.source_health,status.captured_at or utc_now())
            counts=review["counts"]
            st.caption(f'Finestre fonti principali: {counts["window_passed"]}/{review["expected"]} superate · {counts["review"]} da verificare · {counts["unavailable"]} non disponibili · {counts["not_evidenced"]} senza evidenza.')
            st.caption(review["limitation"])
            if status.snapshot_scope=="live_cache" and status.snapshot_id:
                st.download_button("Scarica verifica fonti (stato + priorità)",source_acceptance_bundle(status),
                    "igor-source-acceptance.json","application/json",key="source_acceptance_bundle_export",on_click="ignore")
            st.caption("Verifiche delle fonti")
            attempt_labels={"acquired":"Acquisito","cached":"Cache riutilizzata","failed":"Fallito",
                "partial":"Parziale","review":"Da verificare","no_observation":"Nessun dato",
                "deferred":"Rinviato","completed_unverified":"Non verificato","not_recorded":"Non registrato"}
            def source_row(r):
                outcome=attempt_labels.get(r.get("attempt_outcome"),"Non registrato")
                if r.get("attempt_http_status") is not None:
                    outcome+=" · HTTP "+str(r["attempt_http_status"])
                return {"Fonte":r["source"],"Stato":r["status"],"Ultimo periodo":r["latest"],
                        "Copertura":f"{r['valid']}/{r['expected']}",
                        "Freschezza":freshness_label(r),"Ultimo tentativo":outcome}
            from .source_health import CORE_SOURCES
            core=[source_row(r) for r in status.source_health if r["source"] in CORE_SOURCES]
            extra=[source_row(r) for r in status.source_health if r["source"] not in CORE_SOURCES]
            if core:st.dataframe(core,hide_index=True,width="stretch")
            if extra:
                with st.expander("Dettaglio punti e indicatori di rete"):
                    st.dataframe(extra,hide_index=True,width="stretch")
            acer=next((r for r in status.source_health if r["source"]=="ACER · LNG"),{})
            if acer.get("metric_coverage"):
                labels={"eu":"Prezzo UE","nwe":"Nord-Ovest","south":"Sud Europa","benchmark":"Differenziale GNL–TTF"}
                st.caption("ACER · disponibilità per indicatore (ultime 14 righe ricevute)")
                st.dataframe([{"Indicatore":labels[k],"Ultima data":v["latest"],
                               "Copertura":f"{v['valid']}/{v['expected']}","Stato":v["status"]}
                              for k,v in acer["metric_coverage"].items()],hide_index=True,width="stretch")
            st.caption(f"Copertura ENTSOG verificata: {status.event_coverage.valid}/{status.event_coverage.expected} punti/direzioni. Copertura non nazionale.")
            m=status.event_monitoring
            st.caption(f"Recupero ENTSOG · giorno gas {m.get('entsog_target_day',status.gas_day)} · tentativi registrati: {m.get('entsog_attempted',0)}/{status.event_coverage.expected}")
            gaps=[r for r in m.get("entsog_points",[]) if r["state"]!="complete"]
            if gaps:
                st.dataframe([{"Punto":r["label"],"Direzione":r["direction"],"Diagnosi":r["diagnosis"],
                               "HTTP":(r["attempt"] or {}).get("http_status"),
                               "Prossimo tentativo":local_time(timestamp(r["next_retry_at"]))} for r in gaps],
                             hide_index=True,width="stretch")
            st.caption("IIP · giorno selezionato: "+m.get("iip_status","unavailable")+" · richiesta attiva: "+m.get("iip_query_status","unavailable")+" · non totale nazionale.")
            if m.get("iip_window_covers_gas_day") is False:
                st.caption("IIP · finestra richiesta non verificata per "+str(m.get("iip_required_from"))+" → "+str(m.get("iip_required_to"))+
                           " · edizioni precedenti consultate: "+str(m.get("iip_historical_editions",0))+".")
            st.download_button("Esporta stato e provenienza",state_export(status),
                "igor-system-status.json", "application/json", key="system_status_export",on_click="ignore")
    if compact:st.caption(status.balance_message)


def early_warning(status):
    data=status.early_warning
    if not data or status.snapshot_scope=="bundled_archive":return
    counts=data["counts"]
    st.subheader("Monitor anomalie")
    st.caption(f'{counts["high"]} sopra soglia alta · {counts["watch"]} attenzione · {counts["unknown"]} non valutabili · {counts["normal"]} entro soglia')
    labels={"high":"🔴 Soglia alta","watch":"🟡 Attenzione","unknown":"⚪ Non valutabile","normal":"🟢 Entro soglia"}
    reasons={"misura_mancante":"Misura mancante","periodo_diverso":"Giorno gas diverso",
             "valore_non_valido":"Valore non valido","unita_o_perimetro_non_verificato":"Unità o perimetro non verificato",
             "non_osservato":"Dato non osservato","qualita_o_freschezza_non_verificata":"Qualità o freschezza non verificata",
             "copertura_incompleta":"Copertura incompleta","acquisizione_non_verificata":"Acquisizione non verificata",
             "pubblicazione_non_verificata":"Pubblicazione non verificata","giorno_non_concluso":"Giorno non concluso",
             "comparatore_non_qualificato":"Confronto non qualificato","denominatore_nullo":"Riferimento nullo",
             "perimetro_diverso":"Perimetro diverso","durata_giorno_diversa":"Durata giorno diversa"}
    def display(r):
        score=r["score"]
        reason=reasons.get(r["reason"],"")
        if r["reason"]=="comparatore_non_qualificato":
            details=sorted({reasons.get(x["reason"],x["reason"]) for x in r.get("baseline_issues",[])})
            if details:reason+=": "+"; ".join(details)
        return {"Indicatore":r["label"],"Stato":labels[r["state"]],
                "Valore":numero(Decimal(r["value"]),1) if r["value"] is not None else "N/D",
                "Riferimento":numero(Decimal(r["baseline"]),1) if r["baseline"] is not None else "N/D",
                "Scostamento":(numero(Decimal(score),2,signed=r["score_unit"]=="%")+" "+r["score_unit"]) if score is not None else "N/D",
                "Confronto":"D−1" if r["rule"]=="d1_pct" else "Media 7 giorni precedenti",
                "Copertura confronto":f'{r["baseline_n"]}/{r["baseline_expected"]}',
                "Fonte":r["current"].get("source_id","N/D"),"Diagnosi":reason}
    from decimal import Decimal
    exceptions=[r for r in data["rows"] if r["state"]!="normal"]
    if exceptions:st.dataframe([display(r) for r in exceptions],hide_index=True,width="stretch")
    else:st.caption("Nessuna soglia superata nelle regole valutate.")
    with st.expander("Regole, dati e provenienza"):
        st.caption(data["limitation"]+" Giorni gas di durata diversa non confrontati.")
        daily=next(r for r in data["rows"] if r["rule"]=="d1_pct")
        st.caption("Valori e riferimenti in GWh/d; D−1: soglie "+daily["warning_threshold"]+"% / "+daily["high_threshold"]+"%. Stoccaggi: 1,25× / 1,50×.")
        st.dataframe([display(r) for r in data["rows"]],hide_index=True,width="stretch")
        payload={**data,"snapshot_id":status.snapshot_id,"snapshot_scope":status.snapshot_scope,
                 "captured_at":status.captured_at.isoformat() if status.captured_at else None}
        st.json(payload,expanded=False)
        st.download_button("Scarica monitor JSON",json.dumps(payload,ensure_ascii=False,indent=2),
                           "igor-early-warning.json","application/json",key="early_warning_export",on_click="ignore")


def programmed_actual(status):
    data=status.programmed_actual
    if not data or status.snapshot_scope=="bundled_archive":return
    from decimal import Decimal
    counts=data["counts"]["Nomination"]
    preliminary_counts=data.get("preliminary_counts",{})
    title=f'Nomina / flusso · {counts["high"]+counts["watch"]} sopra soglia · {preliminary_counts.get("Nomination",0)} preliminari · {counts["unknown"]} non qualificati'
    with st.expander(title):
        st.caption("Giorno gas "+data_it(status.gas_day)+" · "+data["scope"])
        basis=st.radio("Riferimento",("Nomination","Renomination"),format_func=lambda x:"Nomina pubblicata" if x=="Nomination" else "Rinomina pubblicata",horizontal=True,key="programmed_actual_basis")
        labels={"high":"🔴 Alta","watch":"🟡 Attenzione","unknown":"⚪ N/D","normal":"🟢 Entro soglia"}
        reasons={"misura_mancante":"Misura mancante","periodo_o_unita_incompatibile":"Periodo o unità incompatibile",
                 "dato_non_qualificato":"Dato non qualificato","cronologia_non_verificata":"Cronologia non verificata",
                 "edizione_ambigua":"Edizione ambigua","copia_non_recente":"Copia non recente",
                 "flusso_non_confermato":"Flusso non confermato","programma_aggiornato_dopo_cutoff":"Programma aggiornato dopo cutoff",
                 "giorno_non_concluso":"Giorno non concluso","aggiornamento_fallito":"Aggiornamento fallito",
                 "copia_mancante":"Copia mancante","copia_parziale":"Copia parziale","programma_nullo":"Programma nullo"}
        def n(v,places=1,signed=False):
            return numero(Decimal(v),places,signed=signed) if v is not None else "N/D"
        rows=[r for r in data["rows"] if r["basis"]==basis]
        c=data["counts"][basis]
        st.caption(f'Qualificati: {c["high"]} sopra soglia alta · {c["watch"]} attenzione · {c["unknown"]} non qualificati · {c["normal"]} entro soglia')
        preliminary=st.checkbox(f'Mostra confronti preliminari ({preliminary_counts.get(basis,0)})',value=bool(preliminary_counts.get(basis,0)),key="programmed_actual_preliminary")
        if preliminary:
            descriptive=[r for r in rows if (r.get("preliminary") or {}).get("available")]
            flags={"copia_parziale":"Copia parziale","flusso_provvisorio":"Flusso provvisorio",
                   "programma_aggiornato_dopo_cutoff":"Programma aggiornato oltre cutoff",
                   "copia_massiva_coerente":"Coppia originale; flusso massivo coerente"}
            st.caption("PRELIMINARE · "+data.get("preliminary_limitation",""))
            if descriptive:
                st.dataframe([{"Punto":r["label"],"Direzione":arrow_text(r["direction"]),
                               "Programma pubblicato (GWh/d)":n(r["preliminary"]["programmed"]),
                               "Flusso pubblicato (GWh/d)":n(r["preliminary"]["actual"]),
                               "Δ (GWh/d)":n(r["preliminary"]["delta_gwh_d"],signed=True),
                               "Δ %":n(r["preliminary"]["delta_pct"],2,True),
                               "Copia della coppia":r["preliminary"].get("copy_acquired_at"),
                               "Limiti":" · ".join(flags.get(flag,flag) for flag in r["preliminary"]["flags"])}
                              for r in descriptive],hide_index=True,width="stretch")
            else:st.caption("Nessuna coppia preliminare confrontabile nella copia disponibile.")
        else:
            st.caption("Cutoff qualificato: nomina entro inizio giorno gas; rinomina entro fine giorno gas.")
            all_rows=st.checkbox("Mostra anche entro soglia",key="programmed_actual_all")
            visible=[r for r in rows if all_rows or r["state"]!="normal"]
            if visible:
                st.dataframe([{"Punto":r["label"],"Direzione":arrow_text(r["direction"]),"Stato":labels[r["state"]],
                               "Programmato (GWh/d)":n(r["programmed"]),"Flusso (GWh/d)":n(r["actual"]),
                               "Δ (GWh/d)":n(r["delta_gwh_d"],signed=True),"Δ %":n(r["delta_pct"],2,True),
                               "Diagnosi":reasons.get(r["reason"],"")} for r in visible],hide_index=True,width="stretch")
            else:st.caption("Nessuna eccezione nelle regole valutate.")
        st.caption(data["limitation"]+" Soglie: "+data["warning_threshold_pct"]+"% / "+data["high_threshold_pct"]+"%.")
        payload={**data,"snapshot_id":status.snapshot_id,"snapshot_scope":status.snapshot_scope}
        st.download_button("Scarica confronti e provenienza",json.dumps(payload,ensure_ascii=False,indent=2),
                           "igor-programmed-actual.json","application/json",key="programmed_actual_export",on_click="ignore")


def revision_reconciliation(status):
    data=status.revision_reconciliation
    if not data or status.snapshot_scope=="bundled_archive":return
    from decimal import Decimal
    c=data["counts"]
    changed=c["value_changed"]+c["status_changed"]
    with st.expander(f'Revisioni dati · {changed} variazioni · {c["conflict"]} conflitti · {c["unknown"]} N/D'):
        st.caption("Giorno gas "+data_it(status.gas_day)+" · "+data["scope"])
        history=data.get("persistent_history",{})
        if history.get("copies"):
            st.caption(f'Storico locale: {history["copies"]} copie precedenti · {history["points"]} punti/direzioni · non esaustivo.')
        labels={"conflict":"Conflitto","missing":"Non restituito","value_changed":"Valore modificato",
                "status_changed":"Stato modificato","new":"Nuovo nella copia","republished":"Ripubblicato",
                "unknown":"Non confrontabile","unchanged":"Invariato"}
        names={"Physical Flow":"Flusso fisico","Nomination":"Nomina","Renomination":"Rinomina"}
        def n(v,signed=False):
            return numero(Decimal(v),2,signed=signed) if v is not None else "N/D"
        lineage=data.get("lineage_summary",{})
        if lineage.get("older_conflict_rows") or lineage.get("older_change_rows"):
            st.caption(f'Edizioni precedenti: {lineage.get("older_conflict_rows",0)} celle con conflitti · {lineage.get("older_change_rows",0)} con variazioni. Sequenza nel JSON.')
        show=st.checkbox("Mostra anche invariati e non confrontabili",key="revision_all")
        visible=[r for r in data["rows"] if show or r["state"] not in ("unknown","unchanged") or (r.get("lineage") or {}).get("older_conflicts") or (r.get("lineage") or {}).get("older_changes")]
        if visible:
            st.dataframe([{"Punto":r["label"],"Direzione":arrow_text(r["direction"]),"Indicatore":names[r["indicator"]],
                           "Esito":labels[r["state"]],"Prima (GWh/d)":n((r["before"] or {}).get("value")),
                           "Dopo (GWh/d)":n((r["after"] or {}).get("value")),"Δ (GWh/d)":n(r["delta_gwh_d"],True),
                           "Stato prima":(r["before"] or {}).get("status","N/D"),
                           "Stato dopo":(r["after"] or {}).get("status","N/D"),
                           "Base":{"retained_copies":"Copie acquisite","source_revisions":"Revisioni fonte"}.get(r["basis"],"N/D"),
                           "Diagnosi":r["reason"].replace("_"," ")+(" · ultimo refresh fallito" if r["latest_refresh_failed"] else "")} for r in visible],hide_index=True,width="stretch")
        elif not data["compared"]:st.caption("Nessun confronto qualificato: mancano due edizioni confrontabili.")
        else:st.caption("Nessuna variazione documentata nelle edizioni confrontabili.")
        preliminary=[r for r in data["rows"] if r["state"]=="unknown" and (r.get("documentary") or {}).get("available")]
        if preliminary:
            st.markdown("**Variazioni documentarie · non qualificate**")
            st.caption("Due valori positivamente documentati nelle copie conservate; completezza delle revisioni non verificata. Nessuna rettifica commerciale.")
            st.dataframe([{"Punto":r["label"],"Direzione":arrow_text(r["direction"]),"Indicatore":names[r["indicator"]],
                           "Esito":labels[r["documentary"]["state"]],
                           "Prima (GWh/d)":n(r["documentary"]["before"]["value"]),
                           "Dopo (GWh/d)":n(r["documentary"]["after"]["value"]),
                           "Δ (GWh/d)":n(r["documentary"]["delta_gwh_d"],True),
                           "Pubblicato prima":r["documentary"]["before"]["published"],
                           "Pubblicato dopo":r["documentary"]["after"]["published"]}
                          for r in preliminary],hide_index=True,width="stretch")
        st.caption(data["limitation"]+" I dati storici possono essere stati rettificati dopo il giorno gas.")
        payload={**data,"snapshot_id":status.snapshot_id,"snapshot_scope":status.snapshot_scope}
        st.download_button("Scarica riconciliazione JSON",json.dumps(payload,ensure_ascii=False,indent=2),
                           "igor-revision-reconciliation.json","application/json",key="revision_reconciliation_export",on_click="ignore")


def storage_intelligence(status):
    data=status.storage_intelligence
    if not data or status.snapshot_scope=="bundled_archive":return
    from decimal import Decimal
    def fmt(v,signed=False):
        return numero(Decimal(v),2,signed=signed) if v is not None else "N/D"
    current=data["current"]
    with st.expander("Stoccaggi e linepack · approfondimento"):
        st.caption("AGSI+ Italia · giorno gas "+data_it(status.gas_day))
        a,b,c=st.columns(3)
        a.metric("Giacenza (TWh)",fmt(current["values"]["stock"]))
        b.metric("Riempimento pubblicato (%)",fmt(current["values"]["fill"]))
        c.metric("Δ giacenza D−7 (TWh)",fmt(data["stock_delta_d7_twh"],True))
        st.caption("Capacità working gas: "+fmt(current["values"]["capacity"])+" TWh · Riempimento calcolato: "+fmt(current["fill_calculated_pct"])+"% · Δ D−1: "+fmt(data["stock_delta_d1_twh"],True)+" TWh")
        st.caption("Prelievo netto calcolato (erogazione − iniezione): "+fmt(current["net_withdrawal_calculated_gwh_d"],True)+" GWh/d · media 7 giorni: "+fmt(data["net_mean_7d_gwh_d"],True)+" GWh/d · copertura "+str(data["net_days_qualified"])+"/7")
        st.dataframe([{"Giorno gas":r["gas_day"],"Giacenza (TWh)":fmt(r["values"]["stock"]),
                       "Riempimento (%)":fmt(r["values"]["fill"]),"Erogazione (GWh/d)":fmt(r["values"]["withdrawal"]),
                       "Iniezione (GWh/d)":fmt(r["values"]["injection"]),
                       "Netto calcolato (GWh/d)":fmt(r["net_withdrawal_calculated_gwh_d"],True),
                       "Non qualificati":", ".join(r["issues"])} for r in data["rows"]],
                     hide_index=True,width="stretch")
        st.caption(data["limitation"])
        st.markdown("**Linepack fisico · N/D**")
        st.caption(data["linepack"]["reason"]+" Per le stime pubblicate e il controllo manuale ΔLPC, consulta Mercato e previsioni → Dati operativi e stoccaggi → Jarvis.")
        payload={**data,"snapshot_id":status.snapshot_id,"snapshot_scope":status.snapshot_scope}
        st.download_button("Scarica analisi stoccaggi JSON",json.dumps(payload,ensure_ascii=False,indent=2),
                           "igor-storage-linepack.json","application/json",key="storage_intelligence_export",on_click="ignore")


def operational_priorities(status, *, compact=False):
    data=status.operational_priorities
    if not data:return
    st.subheader("Da sapere" if compact else "Priorità operative")
    if compact:
        st.caption(f'{data["groups"]} segnalazioni raggruppate · {data["gas_day"]}')
    else:
        st.caption(f'{data["groups"]} verifiche raggruppate · {data["signals"]} segnali · {data["gas_day"]}')
    labels={0:"Verifica immediata",1:"Priorità alta",2:"Qualità da verificare",3:"Approfondimento",4:"Lacuna strutturale"}
    categories={"event":"Avviso","coverage":"Copertura","screening":"Screening","revision":"Revisione","deadline":"Scadenza"}
    def show(g):
        primary=g["signals"][0]
        st.markdown("**"+g["title"]+"** · "+labels[g["rank"]])
        st.caption(" · ".join(categories[c] for c in g["categories"])+" · "+str(g["signal_count"])+" segnali")
        st.text(primary["detail"])
        st.caption(g["next_check"])
        if primary.get("source_url"):st.markdown("[Fonte ufficiale]("+primary["source_url"]+")")
    if compact:
        for g in data["rows"][:3]:
            st.markdown("**"+g["title"]+"** · "+labels[g["rank"]])
            st.caption(g["signals"][0]["detail"])
    else:
        for g in data["rows"][:5]:show(g)
    if not data["rows"]:st.caption("Nessuna verifica generata dalle evidenze disponibili; copertura non certificata.")
    with st.expander("Tutte le verifiche e le evidenze"):
        st.dataframe([{"Oggetto":g["title"],"Priorità":labels[g["rank"]],"Segnali":g["signal_count"],
                       "Evidenze":" · ".join(s["detail"] for s in g["signals"]),
                       "Verifiche":" · ".join(dict.fromkeys(s["next_check"] for s in g["signals"]))} for g in data["rows"]],
                     hide_index=True,width="stretch")
        missing=data.get("missing_evidence",{})
        if missing.get("unknown_comparisons"):
            st.caption(f'Confronti non valutabili: {missing["unknown_comparisons"]} · verifiche documentali: {missing["actionable_groups"]} gruppi. Non sono allarmi.')
            if missing["rows"]:
                st.dataframe([{"Fonte":g["source_id"],"Motivo":g["title"],
                               "Confronti":g["comparison_count"],"Verifica":g["next_check"]}
                              for g in missing["rows"]],hide_index=True,width="stretch")
            st.caption("Dettagli per periodo e punto, motivi non recuperabili ora e non classificati nel JSON.")
        st.caption(data["limitation"])
        payload={**data,"snapshot_id":status.snapshot_id,"snapshot_scope":status.snapshot_scope}
        st.download_button("Scarica priorità JSON",json.dumps(payload,ensure_ascii=False,indent=2),
                           "igor-operational-priorities.json","application/json",key="operational_priority_export",on_click="ignore")


def attention(status, network, open_point, *, compact=False):
    with st.container(key="system_operational_attention"):
        st.subheader("Attenzione operativa")
        from .system_status import event_monitoring_label
        st.caption("Indicatori di attenzione calcolati da I.G.O.R.")
        st.caption(event_monitoring_label(status)+f" · {status.event_coverage.valid}/{status.event_coverage.expected} punti ENTSOG verificati")
        names = {i.id:i.name.replace("_", " – ") for i in network.infrastructure}
        categories = {"quality":"Qualità dati", "capacity":"Capacità", "deviation":"Scostamento", "event":"Evento pubblicato"}
        if status.attention:
            counts = {category:sum(f.category==category for f in status.attention) for category in categories}
            st.html('<div class="igor-attention-summary" aria-label="Riepilogo segnalazioni per categoria">'+
                "".join(f'<span><strong>{count}</strong> {escape(categories[category])}</span>'
                        for category,count in counts.items() if count)+'</div>')
        if not status.attention:
            st.caption("Nessun indicatore attivo sui dati confrontabili. Copertura limitata ai dati disponibili.")
        def row(f):
            info, action = st.columns([5, 1], vertical_alignment="top")
            summary = categories[f.category]+" · "+f.description
            if f.direction in ("entry","exit"):
                summary += " · "+arrow_text(f.direction)
            if f.observed_value is not None:
                summary += " · "+numero(f.observed_value,1)+" "+f.unit
            with info, st.expander(summary):
                st.caption("Regola: "+f.rule+" · severità informativa")
                st.caption("Valore: "+(numero(f.observed_value,1)+" "+f.unit if f.observed_value is not None else "N/A")
                           +" · soglia: "+(numero(f.threshold,1)+" "+f.unit if f.threshold is not None else "N/A"))
                st.caption("Fonte: "+f.source_id+" · pubblicato: "+local_time(f.observed_at)+" · acquisito: "+local_time(f.retrieved_at))
                if f.evidence_ids:
                    st.caption(f"Evidenze: {len(set(f.evidence_ids))} riferimenti")
                    st.download_button("Scarica riferimenti tecnici", "\n".join(f.evidence_ids),
                        file_name=f"igor-evidence-{f.id}.txt",mime="text/plain",key="system_evidence_"+f.id)
                if f.baseline is not None:
                    st.caption(f"Mediana: {numero(f.baseline,1)} GWh/d · {f.baseline_n} giorni precedenti validi")
                if f.deviation_details:
                    detail=f.deviation_details
                    if detail.get("score") is not None:
                        st.caption("Scarto robusto (mediana/MAD): "+numero(detail["score"],2)+" · non probabilità")
                    else:
                        st.caption("Dispersione robusta nulla; punteggio MAD non calcolabile.")
                st.caption("ID: "+f.id)
            if f.infrastructure_id in names:
                action.button("Apri punto", icon=":material/map:", key="system_attention_"+f.id, width="stretch",
                    help=names[f.infrastructure_id], on_click=open_point,
                    args=(f.infrastructure_id, status.gas_day, status.gas_day, f.direction))
        findings=[f for f in status.attention if f.category!="quality"] if compact else status.attention
        for f in findings[:5]:
            row(f)
        if len(findings) > 5:
            with st.expander(f"Altri {len(findings)-5} indicatori"):
                for f in findings[5:]:
                    row(f)
        quality=[f for f in status.attention if f.category=="quality"] if compact else []
        if quality:
            with st.expander(f"Qualità delle fonti · {len(quality)} segnalazioni"):
                st.dataframe([{"Segnalazione":f.description,"Fonte":f.source_id,"Regola":f.rule,
                    "Valore":numero(f.observed_value,1) if f.observed_value is not None else None,
                    "Soglia":numero(f.threshold,1) if f.threshold is not None else None,"Unità":f.unit,
                    "Pubblicato":local_time(f.observed_at),"Acquisito":local_time(f.retrieved_at),
                    "Evidenze":len(set(f.evidence_ids)),"ID":f.id} for f in quality],hide_index=True,width="stretch")
                st.download_button("Scarica evidenze qualità",quality_export(status),
                    "igor-quality-evidence.json","application/json",key="system_quality_evidence",on_click="ignore")
                for f in quality:
                    if f.infrastructure_id in names:
                        st.button("Apri "+names[f.infrastructure_id],key="system_attention_"+f.id,
                            on_click=open_point,args=(f.infrastructure_id,status.gas_day,status.gas_day,f.direction))
