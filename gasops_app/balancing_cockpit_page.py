"""Consultation-only gas-day evidence; no file workflows or operational actions."""
from datetime import date, timedelta
from html import escape
import json
import pandas as pd
import streamlit as st

from . import balancing_cockpit as m
from .freshness import label as freshness_label, temporal_evidence
from .gas_data import collect, source_context
from .gas_calendar import closed_gas_day, gas_day_bounds
from .italian_network_page import assets,bundled_interruptions,SELECTED,_open_full
from .italian_network_map import display_name
from .italian_network import direction_name
from .direction_ui import arrow_text, direction_header, paired_flow_html
from .models import utc_now
from .session import database
from .visuals import kpi_grid, plot, info, header
from .italiano import data_it,numero
from .workspace import picker


def _workflow(steps):
    labels={"Nomination":"Nomina","Renomination":"Rinomina","Allocation":"Allocazione","Reconciliation":"Riconciliazione"}
    items="".join('<li><strong>'+escape(labels.get(label,label))+'</strong><span>'+escape(state)+'</span></li>' for label,state in steps)
    st.html('<style>.igor-cockpit-flow{display:flex;flex-wrap:wrap;gap:8px;list-style:none;padding:0;margin:8px 0}'
            '.igor-cockpit-flow li{flex:1 0 130px;border:1px solid #2d4255;border-radius:10px;padding:10px 12px}'
            '.igor-cockpit-flow strong,.igor-cockpit-flow span{display:block;font-size:13px}'
            '.igor-cockpit-flow span{color:#aab9ca;margin-top:5px}'
            '@media(max-width:1100px){.st-key-cockpit_compare [data-testid="stHorizontalBlock"]{flex-direction:column}'
            '.st-key-cockpit_compare [data-testid="stColumn"]{width:100%!important;flex:1 1 auto!important}}</style>'
            '<ol class="igor-cockpit-flow" aria-label="Dalla nomination al settlement">'+items+'</ol>')


def _day(default,now,context,*,earliest=None,layout=None):
    day=(layout or st).date_input("Giorno gas",value=default,min_value=earliest or date(2000,1,1),
        max_value=closed_gas_day(now)+timedelta(days=1),format="DD/MM/YYYY",key="cockpit_day_"+context)
    start,stop=gas_day_bounds(day)
    st.caption(f"{data_it(day)} · 06:00–06:00 Europe/Rome · {int((stop-start).total_seconds()/3600)} ore · "+
        ("giornata in corso" if now<stop else "giornata conclusa"))
    return day


def _public(day_layout=None):
    now=utc_now()
    network,_,bundled=assets()
    session=st.session_state
    closed=closed_gas_day(now)
    earliest=date(2000,1,1)
    active=closed+timedelta(days=1)
    requested=session.pop("cockpit_focus_day",None)
    if isinstance(requested,date) and earliest<=requested<=active:
        session["cockpit_day_system"]=requested
    chosen=session.get("cockpit_day_system")
    if not isinstance(chosen,date) or not earliest<=chosen<=active:
        session.pop("cockpit_day_system",None)
        chosen=None
    # The full window is needed only to find the first available default day.
    window={"first":max(earliest,chosen-timedelta(days=1)),"last":chosen} if chosen is not None else {}
    context=source_context(network,bundled,session,now,store=database(),interruptions=(bundled_interruptions(),),**window)
    frame=collect(network,bundled,session,now,context=context,**window)
    if chosen is None:
        days=[r.gas_day for r in frame.itertuples() if r.indicator=="Physical Flow" and r.usable and r.gas_day and r.gas_day<=closed]
        chosen=max(days,default=closed)
    day=_day(chosen,now,"system",earliest=earliest,layout=day_layout)
    rows=m.public_reconciliation(network,frame,day)
    position=m.system_position(session,day,now)
    selected=frame.loc[frame.gas_day==day]
    valid=selected.loc[selected.usable.astype(bool)]
    freshness=temporal_evidence(now=now,gas_day=day,current_day=closed,valid=len(valid),expected=len(selected),
        retrieved_at=min(valid.retrieved_at,default=None),cached=bool(len(valid) and valid.cached.eq(True).all()),
        failed=bool(selected.failed.any()),partial=bool(selected.partial.any()))
    st.caption(f'{sum(r["available"]>0 for r in rows)}/{len(rows)} direzioni con dati · '
               f'{sum(r["comparable"] for r in rows)} confronti completi · '+freshness_label(freshness))
    if position["value"] is not None:
        kpi_grid([("Residuo stimato SRG",position["value"],position["unit"],m.ESTIMATED,1,"")])
    with st.expander("Come leggere nomine e misure"):
        _workflow(m.workflow(rows))
        st.caption("Disponibilità delle osservazioni, non attività da eseguire. I confronti sono descrittivi; non certificano un saldo o un settlement.")
        st.caption((m.ESTIMATED if position["value"] is not None else "Posizione di sistema · Non calcolabile")+" · "+position["note"])
    from .gme_market import api_configured as gme_configured
    readouts = ("Riconciliazione","Pubblicazioni","Eventi","Fonti")
    if gme_configured():readouts += ("Prezzi e interventi GME",)
    if st.session_state.get("cockpit_readout") not in readouts:st.session_state.pop("cockpit_readout",None)
    readout=picker("Consulta",readouts,key="cockpit_readout",
                   labels={"Riconciliazione":"Confronto per punto","Fonti":"Bilancio e fonti"})
    options=[r["point_direction"] for r in sorted(rows,key=lambda r:(-r["available"],
             -abs(r["delta_physical_allocation"] or 0),r["point"],r["direction"]))]
    by_point={r["point_direction"]:r for r in rows}
    point=None
    if "cockpit_point" in session:session["cockpit_saved_point"]=session["cockpit_point"]
    if options and readout in ("Riconciliazione","Pubblicazioni","Eventi"):
        key="cockpit_point"
        if st.session_state.get(key) not in options:
            saved=session.get("cockpit_saved_point")
            st.session_state[key]=saved if saved in options else next((p for p in options if by_point[p]["infrastructure_id"]==st.session_state.get(SELECTED)),options[0])
        point=st.selectbox("Scegli un punto",options,key=key,
            format_func=lambda p:display_name(by_point[p]["point"])+" · "+arrow_text(by_point[p]["point_type"])+
                (" · "+arrow_text(by_point[p]["direction"]) if by_point[p]["point_type"]=="Bidirezionale" else "")+
                (" · N/D" if not by_point[p]["available"] else ""))
        session["cockpit_saved_point"]=point
    if readout=="Prezzi e interventi GME":
        from .gme_market_page import balancing
        balancing(day)
    elif readout=="Riconciliazione":
        _compare(rows,by_point,point,day)
    elif readout=="Pubblicazioni":
        _publications(frame,point,day,now)
    else:
        from .system_status import build_status
        state=m.inventory_state(context,session,day)
        status=build_status(network,context["snapshots"],state,now,gas_day=day,interruptions=context["interruptions"])
        if readout=="Eventi":
            _events(status,by_point,point)
        else:
            _sources(status,selected,position,day,now,frame.attrs.get("notices",()))


def _compare(rows,by_point,point,day):
    if not rows:
        st.caption("Nessun punto con associazione verificata.")
        return
    with st.container(key="cockpit_compare"):
        if point:
            chart_col, readout_col = st.columns([1.25,1],gap="medium")
            with chart_col:
                from .balancing_charts import point_indicators
                st.markdown("**"+escape(display_name(by_point[point]["point"]))+"**")
                st.html(direction_header(by_point[point]["point_type"],by_point[point]["direction"]))
                st.caption(by_point[point]["state"]+f' · {by_point[point]["available"]}/4 misure')
                if "in conflitto" in by_point[point]["note"]:
                    st.warning("Valori discordanti esclusi dal confronto. Consulta le pubblicazioni e i dettagli della fonte.")
                if by_point[point]["available"]:
                    plot(point_indicators(by_point[point]),key="cockpit_point_chart")
                else:
                    st.caption("Nessuna quantità pubblicata utilizzabile per questa direzione e questo giorno gas.")
            with readout_col:
                row=by_point[point]
                delta=row["delta_physical_d1"]
                change=((numero(delta,1,signed=delta!=0)+" GWh/d · D−1","neutral") if delta is not None else ("D−1 non disponibile","neutral"))
                cards=[]
                if by_point[point]["point_type"]=="Bidirezionale":
                    paired=[r for r in rows if r["infrastructure_id"]==by_point[point]["infrastructure_id"]]
                    if any(r["Physical Flow"] is not None for r in paired):
                        st.caption("Flusso fisico · entrambe le direzioni")
                        st.html(paired_flow_html({r["direction"]:r["Physical Flow"] for r in paired},
                            active=by_point[point]["direction"]))
                    if delta is not None:
                        cards.append(("Δ flusso · D−1",delta,"GWh/d",data_it(day-timedelta(days=1))+" · "+numero(row["physical_d1"],1)+" GWh/d",1,""))
                    elif row["Physical Flow"] is not None:st.caption("D−1 non disponibile per questa direzione.")
                elif row["Physical Flow"] is not None:
                    cards.append(("Flusso fisico",row["Physical Flow"],"GWh/d","ENTSOG · "+data_it(day),1,"",change))
                if row["delta_physical_allocation"] is not None:
                    cards.append(("Flusso − allocazione",row["delta_physical_allocation"],"GWh/d","Scarto descrittivo · stesso punto e periodo",1,""))
                if cards:kpi_grid(cards)
                st.button("Apri punto sulla mappa",icon=":material/map:",width="stretch",key="cockpit_map",on_click=_open_full,
                    args=(by_point[point]["infrastructure_id"],day,day,by_point[point]["direction"]))
        with st.expander("Confronto su tutti i punti"),st.container(key="cockpit_reconciliation_table"):
            title,options,help_col=st.columns([3,1.3,1],vertical_alignment="center")
            title.markdown("**Dalla nomina al flusso fisico**")
            extended=options.toggle("Scostamenti",key="cockpit_show_deltas",help="Differenze tra passaggi consecutivi: nomina, rinomina, allocazione e flusso.")
            with help_col,st.popover("Come leggere",icon=":material/info:",width="stretch"):
                info("Info riconciliazione", "Nomina: quantità programmata. Rinomina: programma aggiornato. Allocazione: quantità attribuita agli utenti. Flusso fisico: misura della rete.",
                     "Scostamenti: differenze tra passaggi consecutivi. I valori devono riferirsi allo stesso giorno gas e alla stessa direzione. N/D significa dato non disponibile, non zero.")
            names={"point":"Punto","point_type":"Tipologia","direction":"Direzione dati","Nomination":"Nomina","Renomination":"Rinomina",
                "Allocation":"Allocazione","Physical Flow":"Flusso fisico","delta_renomination_nomination":"Δ rinomina",
                "delta_allocation_renomination":"Δ allocazione","delta_physical_allocation":"Δ flusso","state":"Stato"}
            display=pd.DataFrame(rows).sort_values(["point","infrastructure_id","direction"],kind="stable")[list(names)].rename(columns=names)
            number_columns=[names[k] for k in (*m.INDICATORS,"delta_renomination_nomination","delta_allocation_renomination","delta_physical_allocation")]
            for c in number_columns:display[c]=pd.to_numeric(display[c],errors="coerce")
            display["Punto"]=display.Punto.map(display_name)
            display["Tipologia"]=display["Tipologia"].map(arrow_text)
            display["Direzione dati"]=display["Direzione dati"].map(arrow_text)
            styled=display.style.map(lambda v: "color: #65dfbf; font-weight: 600" if str(v).startswith("↘") else
                "color: #83b4ff; font-weight: 600" if str(v).startswith("↗") else "",subset=["Tipologia","Direzione dati"])
            st.dataframe(styled,hide_index=True,width="stretch",height=min(550,38+35*len(display)),
                column_order=list(display.columns) if extended else [c for c in display.columns if not c.startswith("Δ")],
                column_config={"Punto":st.column_config.TextColumn(width="medium"),"Tipologia":st.column_config.TextColumn(width="medium"),"Direzione dati":st.column_config.TextColumn(width="medium"),
                    **{c:st.column_config.NumberColumn(format="%.1f",width="small") for c in number_columns}})
            st.caption("GWh/d · una riga per direzione · N/D ≠ zero · fonti e versioni nella vista Pubblicazioni.")
        if point:
            with st.expander("Dati e provenienza del punto"):
                st.caption(by_point[point]["note"] or "Quattro misure confrontabili per periodo e direzione.")
                evidence=json.loads(by_point[point]["evidence"])
                st.dataframe([{"Indicatore":m.INDICATOR_LABELS.get(k,"Flusso fisico · D−1"),
                    "Valore":by_point[point][k] if k in m.INDICATORS else by_point[point]["physical_d1"],"Unità":"GWh/d",
                    "Dal":v["period_from"],"Al":v["period_to"],"Pubblicato":v["observed_at"],"Acquisito":v["retrieved_at"],
                    "Stato":v["publication_status"],"Fonte":v["source_url"],"ID fonte":v["source_id"]}
                    for k,v in evidence.items()],hide_index=True,width="stretch") if evidence else st.caption("Nessuna misura utilizzabile nella selezione.")


def _publications(frame,point,day,now):
    from .entsog_vintages import audit_rows, STATE as VINTAGES
    with st.container():
        info("Info pubblicazioni", "Pubblicazione: quando il gestore ha diffuso il dato. Acquisizione: quando I.G.O.R. lo ha ricevuto. Una sola versione non dimostra una revisione.")
        try:audit=audit_rows(frame,day,now,batches=st.session_state.get(VINTAGES,()))
        except ValueError:
            audit=audit_rows(frame,day,now)
            st.caption("Archivio vintage non valido escluso; osservazioni correnti conservate.")
        audit=[r for r in audit if point is None or r["point_direction"]==point]
        if audit:
            display=pd.DataFrame(audit)
            primary=[c for c in ("indicator","new_value","unit","publication_timestamp","retrieved_at","old_value","reason","quality_flag") if c in display]
            st.dataframe(display,hide_index=True,width="stretch",
                column_order=primary+[c for c in display if c not in primary],
                column_config={"indicator":"Indicatore","new_value":st.column_config.NumberColumn("Valore",format="%.3f"),
                    "unit":"Unità","publication_timestamp":"Pubblicato","retrieved_at":"Acquisito",
                    "old_value":st.column_config.NumberColumn("Valore precedente",format="%.3f"),
                    "reason":"Variazione","quality_flag":"Qualità","source_id":"ID fonte","point_direction":"Punto / direzione"})
        else:st.caption("Nessuna pubblicazione o acquisizione disponibile nel giorno selezionato.")
        jarvis=m.jarvis_audit(st.session_state,day,now)
        if jarvis:
            st.markdown("**Pubblicazioni aggregate Jarvis · fonte dichiarata**")
            st.dataframe(pd.DataFrame(jarvis),hide_index=True,width="stretch")
        versions=st.session_state.get("jarvis_public_snapshot_v1",{}).get("versions")
        if isinstance(versions,pd.DataFrame) and (versions.gas_day==day).any():
            from .linepack_page import panel as linepack_panel
            linepack_panel(versions,day,now,"cockpit",allow_export=False)
        native=st.session_state.get("jarvis_native_v1",{}).get("frame")
        if isinstance(native,pd.DataFrame):
            native=native.loc[native.gas_day==day.isoformat()]
            if not native.empty:
                with st.expander("Pubblicazioni native Jarvis · righe originali"):
                    st.caption("File, foglio, riga e SHA originali. Unità non confermate escluse dai calcoli; timestamp non inventati.")
                    st.dataframe(native.head(2000),hide_index=True,width="stretch")


def _events(status,by_point,point):
    with st.container():
        current=[e for e in status.active_events if point is None or e.get("infrastructure_id")==by_point[point]["infrastructure_id"]]
        if current:
            st.dataframe(pd.DataFrame(current),hide_index=True,width="stretch")
        else:
            from .system_status import event_monitoring_label
            st.caption(event_monitoring_label(status)+". Nessun evento documentato nella selezione; assenza di indisponibilità non verificabile.")
        st.caption("Nessuna azione operativa documentata. I risultati I.G.O.R. non attestano interventi eseguiti.")


def _sources(status,selected,position,day,now,notices):
    from .source_health import gas_health
    from .source_health_page import render_rows
    with st.container():
        st.subheader("Componenti del bilancio giornaliero")
        st.dataframe([
            {"Componente":c.label,"Valore":float(c.measure.value) if c.measure.value is not None else None,"Unità":c.measure.unit,
             "Copertura":f"{c.measure.coverage.valid}/{c.measure.coverage.expected}","Fonte":c.measure.source,
             "Stato":{"stale":"Da aggiornare","partial":"Parziale","fresh":"Recente","unavailable":"Non disponibile"}[c.measure.freshness]}
            for c in status.components],hide_index=True,width="stretch",
            column_config={"Valore":st.column_config.NumberColumn(format="%.1f",width="small")})
        health=gas_health(selected,day,day,now)
        render_rows(health,key="cockpit_health",kpis=False,download=False)
        if position["evidence"]:st.dataframe(pd.DataFrame(position["evidence"]),hide_index=True,width="stretch")
        st.caption("Le pubblicazioni Jarvis conservano la provenienza dichiarata. Nessuna fonte attuale attesta un saldo ufficiale Snam o la posizione individuale di un partecipante.")
        st.caption("Vintage portabili: timestamp di acquisizione dichiarati, non pubblicazioni originali. Non sovrascrivono la riconciliazione corrente.")
        for note in notices:st.caption(note)


def panel():
    # Read-only system evidence, regardless of earlier portfolio/session state.
    st.session_state["cockpit_context"]="SYSTEM VIEW"
    if "cockpit_day_system" in st.session_state:
        st.session_state["cockpit_day_system"]=st.session_state["cockpit_day_system"]
    with st.container(key="balancing_header"):
        title,day=st.columns([2,1],vertical_alignment="center")
        with title:header("Bilanciamento","Esplora nomine, misure e pubblicazioni del sistema gas italiano.")
    _public(day)
