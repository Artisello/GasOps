"""National electricity context, separate from gas forecasting and settlement."""
from datetime import timedelta
import pandas as pd
import streamlit as st
from .italiano import numero
from .visuals import TEAL, BLUE, kpi_grid, plot, info
from .terna_charts import comparison_bars, timeseries, day_label, acquisition_label

from .terna_power import (ANNUAL_URL,CATALOG,PORTAL,GEN_DOC,LOAD_DOC,TOKEN_DOC,
    annual_rows,session_credentials as credentials,latest_day,load_power,load_gas,power_gas_review,power_attempt,remember_previous_power)
from .models import utc_now
from .public_data import SourceUnavailable, SourceSchemaError
from .session import database
from .entsog import SOURCE as ENTSOG_URL

STATE="terna_power_v1"
ATTEMPT="terna_power_attempt_v1"
LABELS={"Thermal":"Termoelettrico (tutti i combustibili)","Wind":"Eolico","Photovoltaic":"Fotovoltaico",
        "Hydro":"Idroelettrico","Geothermal":"Geotermico","load":"Fabbisogno",
        "load_forecast":"Fabbisogno previsto"}


def panel():
    st.subheader("Sistema elettrico · Terna")
    mode=st.radio("Analisi",["Statistiche annuali","Giorni gas","Previsioni elettriche","Capacità e industria"],horizontal=True,key="terna_mode",label_visibility="collapsed")
    if mode=="Previsioni elettriche":
        from .terna_forward_page import panel as forward_panel
        forward_panel()
    elif mode=="Capacità e industria":
        from .terna_context_page import panel as context_panel
        context_panel()
    elif mode=="Statistiche annuali":
        _annual()
    else:
        _daily()


ANNUAL_LABELS={
    "demand":"Fabbisogno elettrico","production_for_consumption":"Produzione destinata al consumo",
    "net_imports":"Importazioni nette","gross_generation":"Generazione lorda","net_generation":"Generazione netta",
    "gas_gross":"Generazione lorda da gas","gas_gross_yoy":"Variazione generazione da gas vs 2024",
    "gas_share_thermal":"Gas / generazione termoelettrica","wind_gross":"Eolico · generazione lorda",
    "hydro_gross":"Idroelettrico · generazione lorda","bioenergy_gross":"Bioenergie · generazione lorda",
    "solid_fuels_gross":"Combustibili solidi · generazione lorda","installed_gross":"Potenza lorda installata",
    "renewable_installed":"Potenza rinnovabile installata","pv_installed":"Fotovoltaico · potenza installata",
    "wind_installed":"Eolico · potenza installata","thermal_installed":"Termoelettrico · potenza installata",
}


def _annual():
    try:
        rows=annual_rows()
    except (OSError,ValueError):
        st.warning("Statistiche annuali non disponibili o non validabili.")
        return
    v={r["metric"]:r["value"] for r in rows}
    st.caption("Italia · Anno civile 2025 · Statistiche ufficiali Terna · valori arrotondati, non live")
    info("Fonte e metodologia","Sintesi statistica annuale, non dati in tempo reale. TWh = energia elettrica; GW = potenza installata. La generazione elettrica da gas non è il contenuto energetico del gas consumato.")
    kpi_grid([("Generazione lorda da gas",v["gas_gross"],"TWh",numero(v["gas_gross_yoy"],signed=True)+"% vs 2024",1,""),
              ("Gas nel termoelettrico",v["gas_share_thermal"],"%","Quota della produzione termoelettrica",1,""),
              ("Fabbisogno elettrico",v["demand"],"TWh","Anno 2025",1,"")])
    st.markdown("**Copertura del fabbisogno**")
    demand=v["demand"]
    if demand>0:
        prod=100*v["production_for_consumption"]/demand
        imp=100*v["net_imports"]/demand
        st.caption(f"Produzione destinata al consumo {numero(prod)}% · Importazioni nette {numero(imp)}%")
    plot(comparison_bars([("Produzione destinata al consumo",v["production_for_consumption"],TEAL),
                          ("Importazioni nette",v["net_imports"],BLUE)],"TWh"),"terna_annual_coverage")
    st.markdown("**Generazione lorda per fonte**")
    selected=[("Gas naturale",v["gas_gross"]),("Idroelettrico",v["hydro_gross"]),
              ("Eolico",v["wind_gross"]),("Bioenergie",v["bioenergy_gross"]),("Combustibili solidi",v["solid_fuels_gross"])]
    plot(comparison_bars([(name,value,TEAL if name=="Gas naturale" else BLUE) for name,value in selected],"TWh"),"terna_annual_generation")
    st.caption("Selezione delle fonti con valore esatto nella sintesi; fotovoltaico oltre 45 TWh. Non è il mix completo.")
    st.markdown("**Potenza installata**")
    kpi_grid([("Totale lordo",v["installed_gross"],"GW","Potenza nominale",1,""),
              ("Rinnovabili",v["renewable_installed"],"GW","Totale rinnovabili",1,""),
              ("Termoelettrico",v["thermal_installed"],"GW","Tutti i combustibili",1,"")])
    plot(comparison_bars([("Fotovoltaico",v["pv_installed"],BLUE),("Eolico",v["wind_installed"],TEAL)],"GW"),"terna_annual_capacity")
    st.caption("Fotovoltaico ed eolico sono sottoinsiemi delle rinnovabili; le categorie tecnologiche non costituiscono una somma del totale.")
    with st.expander("Dati e fonti"):
        st.dataframe(pd.DataFrame([{"Indicatore":ANNUAL_LABELS[r["metric"]],"Valore":numero(r["value"]),"Unità":r["unit"]} for r in rows]),hide_index=True,width="stretch")
        st.download_button("Scarica dati originali CSV",pd.DataFrame(rows).to_csv(index=False),"igor-terna-2025.csv","text/csv",key="terna_annual_export")
        st.markdown(f"[Statistiche ufficiali Terna]({ANNUAL_URL}) · [Portale dati]({PORTAL})")


def _daily():
    st.caption("Italia · generazione netta 15/60 min e carico · aggregazione sperimentale 06:00–06:00")
    with st.expander("Documentazione API"):
        st.markdown(f"[Actual Generation]({GEN_DOC}) · [Total Load]({LOAD_DOC}) · [Access token]({TOKEN_DOC})")
    from .terna_history_page import panel as history_panel
    try:
        client,secret=credentials(st.secrets)
    except (FileNotFoundError,KeyError,ValueError):
        client,secret=credentials()
    if not client or not secret:
        st.info("API Terna non configurata. Le statistiche annuali restano consultabili senza credenziali.")
        with st.expander("Configura sul server"):
            st.markdown(f"[Registrazione Developer Portal]({CATALOG})")
            st.code('GASOPS_TERNA_CLIENT_ID = "..."\nGASOPS_TERNA_CLIENT_SECRET = "..."',language="toml")
            st.caption("Inserire soltanto nei Secrets Streamlit o in .env locale; mai in chat, GitHub o nei campi pubblici. Verifica condizioni e quote Terna.")
    now=utc_now()
    with st.expander("Diagnostica accesso Terna"):
        from .terna_diagnostics import SERVICES,probe
        from .terna_manager import MANAGER,enabled as manager_enabled
        if client and secret and manager_enabled():
            try:
                budget=MANAGER.status()
                st.caption(f"Budget 24h host: {budget['used']}/{budget['limit']} richieste · {budget['remaining']} residue stimate (solo questo registro).")
                if budget["cooldown_seconds"]:
                    st.caption("Terna: cooldown quota attivo.")
            except SourceUnavailable:
                st.caption("Registro quota non disponibile: nuove richieste sospese.")
        from datetime import datetime
        service=st.selectbox("Servizio",SERVICES,key="terna_probe_service")
        if st.button("Verifica accesso",key="terna_probe",disabled=not bool(client and secret)):
            previous=st.session_state.get("terna_probe_result",{})
            checked=previous.get("checked_at")
            batch=st.session_state.get("terna_all_probe_v1",{})
            batch_checked=batch.get("checked_at")
            denied=previous.get("status") in ("HTTP 401","HTTP 403","HTTP 429") or any(
                r.get("status") in ("HTTP 401","HTTP 403","HTTP 429") for r in batch.get("services",{}).values())
            recent=[datetime.fromisoformat(x) for x in (checked,batch_checked) if x]
            if recent and now-max(recent)<(timedelta(hours=6) if denied else timedelta(minutes=1)):
                st.caption("Verifica rinviata: intervallo minimo o cooldown del provider.")
            else:
                with st.spinner("Verifica Terna…"):
                    st.session_state["terna_probe_result"]=probe(client,secret,service,now=now)
        if result:=st.session_state.get("terna_probe_result"):
            st.write(result["service"]+" · OAuth: "+result["oauth"]+" · "+result["status"])
            if result["detail"]:st.caption(result["detail"])
            if result["business_id"]:st.code(result["business_id"],language=None)
            st.caption("Ultimo controllo: "+result["checked_at"])
            if result["status"] in ("HTTP 401","HTTP 403"):
                st.markdown("[Verifica applicazione Public e chiavi](https://developer.terna.it/docs/read/How_to_register_an_application) · [Supporto Terna](https://developer.terna.it/contact)")
        from .terna_diagnostics import probe_all
        import json
        batch_key = "terna_all_probe_v1"
        if st.button("Verifica tutti i servizi",key="terna_probe_all",disabled=not bool(client and secret)):
            previous = st.session_state.get(batch_key,{})
            checked = previous.get("checked_at")
            individual = st.session_state.get("terna_probe_result",{}).get("checked_at")
            recent = [datetime.fromisoformat(x) for x in (checked,individual) if x]
            blocked = st.session_state.get("terna_probe_result",{}).get("status") in ("HTTP 401","HTTP 403","HTTP 429") or any(
                r.get("status") in ("HTTP 401","HTTP 403","HTTP 429") for r in previous.get("services",{}).values())
            delay = timedelta(hours=6) if blocked else timedelta(minutes=1)
            if recent and now-max(recent)<delay:
                st.caption("Verifica rinviata: intervallo minimo o cooldown del provider.")
            else:
                with st.spinner("Verifica servizi Terna…"):
                    st.session_state[batch_key] = probe_all(client,secret,now=now)
        if batch:=st.session_state.get(batch_key):
            st.dataframe([{"Servizio":name,"Esito":r["status"],
                           "Giorno gas":r.get("coverage",{}).get("day"),
                           "Copertura":str(r["coverage"]["valid"])+"/"+str(r["coverage"]["expected"]) if "coverage" in r else "N/D",
                           "Dettaglio":r["detail"]} for name,r in batch["services"].items()],
                         hide_index=True,width="stretch")
            st.caption("Copertura completa nel singolo giorno verificato per servizio." if batch["coverage_passed"] else "Copertura non completa o non verificata.")
            st.download_button("Scarica esito dei cinque servizi",json.dumps(batch,ensure_ascii=False,indent=2),
                               "igor-terna-services.json","application/json",key="terna_all_probe_export",on_click="ignore")
    from .terna_acceptance import STATE as ACCEPTANCE,verify
    import json
    with st.expander("Verifica operativa Terna · 14 giorni"):
        st.caption("OAuth, generazione e fabbisogno. Solo verifica esplicita, senza ENTSOG.")
        if st.button("Verifica copertura corrente",key="terna_live_acceptance",disabled=not bool(client and secret)):
            with st.spinner("Verifica Terna…"):
                checked=verify(st.session_state,client,secret,now)
            if checked is None:st.caption("Verifica non avviata: controlla configurazione o intervallo di un minuto.")
        if evidence:=st.session_state.get(ACCEPTANCE):
            st.caption("OAuth: "+evidence["oauth"]["status"]+" · "+evidence["first"]+" → "+evidence["last"])
            st.dataframe([{"Servizio":name,"Esito":r["outcome"],"HTTP":r["http_status"],"Copertura":str(r["valid"])+"/"+str(r["expected"]),"Codice":r["reason_code"]} for name,r in evidence["services"].items()],hide_index=True,width="stretch")
            st.caption("Copertura completa nel perimetro verificato." if evidence["coverage_passed"] else "Copertura non completa o non verificata.")
            if generation:=evidence.get("generation_coverage"):
                st.dataframe([{"Fonte":LABELS.get(metric,metric),
                               "Giorni completi":str(r["temporal"]["valid"])+"/"+str(r["temporal"]["expected"]),
                               "Metodo quantitativo utilizzabile":str(r["quantitative"]["valid"])+"/"+str(r["quantitative"]["expected"])}
                              for metric,r in generation["categories"].items()],hide_index=True,width="stretch")
                st.caption("Metodo empirico v1: "+("tutte le categorie utilizzabili" if evidence.get("quantity_gate_passed") else "verifica incompleta")+". Non è certificazione Terna.")
            else:st.caption("Esito precedente alla nuova verifica delle cinque categorie: ripeti il controllo.")
            st.download_button("Scarica esito Terna",json.dumps(evidence,ensure_ascii=False,indent=2),"igor-terna-acceptance.json","application/json",key="terna_acceptance_export",on_click="ignore")
    if client and secret:
        with st.expander("Accettazione Terna · riepilogo"):
            from .terna_acceptance import acceptance_summary
            summary=acceptance_summary(st.session_state,utc_now())
            st.caption("Evidenze già acquisite in sessione · nessuna nuova richiesta.")
            st.dataframe([{"Servizio":r["service"],"Accesso verificato":r["access_verified"],
                           "Copertura verificata":r["coverage_verified"],"Periodo":r["period"]}
                          for r in summary["services"]],hide_index=True,width="stretch")
            for key,label in (("observed_14_days","Consuntivi 14 giorni · tutte le categorie"),
                              ("generation_quantity_method","Metodo quantitativo della generazione"),
                              ("five_service_checks","Cinque servizi · copertura corrente")):
                st.caption(label+" · "+("superato" if summary["gates"][key] else "da verificare"))
            st.caption("Controlli del prototipo, non certificazione operativa o attestazione del deployment.")
            st.download_button("Scarica riepilogo accettazione",json.dumps(summary,ensure_ascii=False,indent=2),
                               "igor-terna-live-summary.json","application/json",on_click="ignore")

    if client and secret:
        with st.expander("Verifica quantitativa generazione quartoraria"):
            from .terna_quantity_review import compare
            from .terna_acceptance import SNAPSHOT
            from datetime import date
            import csv
            import json
            st.markdown("[Scarica i dati pubblici di generazione netta](https://dati.terna.it/download-center) · [Documentazione API]("+GEN_DOC+")")
            st.caption("Confronto documentale, non certificazione. Normalizza il riferimento in CSV con intestazione interval_start,metric,value,unit; timestamp ISO con offset, inizio intervallo, cinque fonti Thermal/Wind/Photovoltaic/Hydro/Geothermal. MW = potenza media; MWh/GWh = energia del quarto d’ora. Non usare totali giornalieri civili.")
            item=st.session_state.get(SNAPSHOT) or st.session_state.get(STATE,{}).get("power")
            if item:
                first_available=date.fromisoformat(str(item["first"]))
                last_available=date.fromisoformat(str(item["last"]))
                if last_available>first_available:
                    with st.form("terna_quantity_compare"):
                        start=st.date_input("Primo giorno gas del confronto",value=first_available,min_value=first_available,max_value=last_available)
                        end=st.date_input("Ultimo giorno gas del confronto",value=last_available,min_value=first_available,max_value=last_available)
                        reference=st.file_uploader("Riferimento pubblico normalizzato CSV",type=["csv"],key="terna_quantity_reference")
                        confirmed=st.checkbox("Confermo stessa generazione netta nazionale, stesse categorie, stesso trattamento autoconsumo e timestamp di inizio intervallo.")
                        check=st.form_submit_button("Confronta ipotesi 1 e 0,25")
                    if check:
                        st.session_state.pop("terna_quantity_review_v1",None)
                        if not confirmed or reference is None:
                            st.warning("Carica il riferimento e conferma la comparabilità.")
                        else:
                            try:
                                st.session_state["terna_quantity_review_v1"]=compare(item,reference.getvalue(),start,end,utc_now())
                            except (ValueError,TypeError,KeyError,ArithmeticError,csv.Error,UnicodeError):
                                st.warning("Confronto non valido: verifica date, unità, copertura e assenza di duplicati.")
                    report=st.session_state.get("terna_quantity_review_v1")
                    if report and report["api_acquired"]==item["acquired"]:
                        st.caption({"compatible_1":"Compatibile con somma diretta","compatible_0.25":"Compatibile con fattore 0,25","inconclusive":"Confronto inconcludente"}[report["conclusion"]])
                        st.dataframe(report["rows"],hide_index=True,width="stretch")
                        st.caption("Confronto sulla somma originale, anche per dati già normalizzati. Il confronto non modifica i dati; la definizione del campo API non è certificata dal provider.")
                        safe={k:v for k,v in report.items() if k!="rows"}
                        st.download_button("Scarica esito diagnostico",json.dumps(safe,ensure_ascii=False,indent=2),"igor-terna-quantity-review.json","application/json",on_click="ignore")
                else:
                    st.caption("Servono almeno due giorni gas completi.")
            else:
                st.caption("Esegui prima la verifica copertura corrente di 14 giorni.")
    last=latest_day(now)
    with st.form("terna_request"):
        a,b=st.columns(2)
        first=a.date_input("Dal giorno gas",value=last-timedelta(days=6),max_value=last)
        end=b.date_input("Al giorno gas",value=last,max_value=last)
        st.caption("1–14 giorni conclusi, ultimo giorno disponibile D−2. Timestamp = inizio intervallo (ipotesi sperimentale).")
        archive=st.checkbox("Aggiungi allo storico di sessione",value=True)
        submit=st.form_submit_button("Carica dati",type="primary",disabled=not bool(client and secret))
    if submit:
        if not 0<=(end-first).days<14:
            st.warning("Seleziona un intervallo valido di massimo 14 giorni.")
        elif ATTEMPT in st.session_state and now-st.session_state[ATTEMPT]<timedelta(seconds=60):
            st.warning("Una richiesta ogni 60 secondi per sessione.")
        else:
            st.session_state[ATTEMPT]=now
            try:
                with st.spinner("Terna ed ENTSOG…"):
                    power=load_power(client,secret,first,end,now=now)
                    power_attempt(st.session_state,result=power)
                    gas=None
                    try:
                        gas=load_gas(database(),first,end,now=now)
                    except (SourceUnavailable,ValueError):
                        pass
                remember_previous_power(st.session_state,st.session_state.get(STATE,{}).get("power"),now)
                st.session_state[STATE]={"power":power,"gas":gas}
                if archive:
                    from .terna_history import STATE as HISTORY,make_batch,merge
                    try:
                        st.session_state[HISTORY]=merge(st.session_state.get(HISTORY,[]),[make_batch(power,utc_now())])
                        st.success("Acquisizione aggiunta allo storico. Scarica il JSON per conservarla.")
                    except (ValueError,TypeError,KeyError):
                        st.warning("Dati visualizzati, ma storico non aggiornato: verificare copertura e limite.")
            except (SourceUnavailable,SourceSchemaError) as error:
                power_attempt(st.session_state,error=error)
                st.warning(str(error)+" Ultimo risultato valido conservato, se presente.")
            except (ValueError,TypeError,KeyError):
                st.warning("Dati Terna non validabili. Ultimo risultato valido conservato, se presente.")
    saved=st.session_state.get(STATE)
    if not saved:
        st.caption("Nessuna acquisizione. Carica un periodo o ripristina un archivio.")
        history_panel()
        return
    power,gas=saved["power"],saved["gas"]
    st.caption(f"Periodo acquisito: {day_label(power['first'])} – {day_label(power['last'])} · {acquisition_label(power['acquired'])}")
    if power["warning"]:
        st.warning(power["warning"])
    from .terna_power import quantity_usable,GENERATION_BASIS_V1
    if any(r.get("quantity_basis")==GENERATION_BASIS_V1 for r in power["rows"]):
        st.caption("Generazione quartoraria × 0,25 · metodo empirico v1 (novembre 2026), non certificato da Terna.")
    frame=pd.DataFrame(power["rows"])
    usable=frame.apply(lambda r:quantity_usable(r.to_dict()),axis=1)
    if not usable.all():
        st.warning("Aggregati storici senza metodologia verificabile esclusi; riacquisire i giorni interessati. Copertura temporale distinta dalla validità quantitativa.")
    frame["quantity_status"]=usable.map({True:"usable",False:"unverified_quarter_hour_basis"})
    frame["gwh"]=pd.to_numeric(frame.gwh,errors="coerce").where(usable)
    chart=frame.pivot(index="gas_day",columns="metric",values="gwh").sort_index().rename(columns=LABELS)
    complete=frame[frame["gwh"].notna() & (frame["valid_slots"]==frame["expected_slots"])]
    cards=[]
    for field,label in (("load","Ultimo fabbisogno"),("Thermal","Ultimo termoelettrico"),("Wind","Ultimo eolico")):
        part=complete.loc[complete.metric==field].sort_values("gas_day")
        if not part.empty:
            row=part.iloc[-1]
            cards.append((label,row["gwh"],"GWh elettrici",day_label(row["gas_day"]),1,""))
    if cards:kpi_grid(cards)
    st.markdown("**Generazione elettrica per fonte**")
    visible=[LABELS[k] for k in ("Thermal","Wind","Photovoltaic","Hydro","Geothermal") if LABELS[k] in chart and chart[LABELS[k]].notna().any()]
    if visible:
        plot(timeseries(chart[visible],"GWh elettrici"),"terna_daily_generation")
    load=[LABELS[k] for k in ("load","load_forecast") if LABELS[k] in chart and chart[LABELS[k]].notna().any()]
    if load:
        st.markdown("**Fabbisogno elettrico**")
        plot(timeseries(chart[load],"GWh elettrici"),"terna_daily_load")
    if all(LABELS[k] in chart for k in ("load","Wind","Photovoltaic")):
        proxy=chart[LABELS["load"]]-chart[LABELS["Wind"]]-chart[LABELS["Photovoltaic"]]
        if proxy.notna().any():
            st.markdown("**Carico al netto di eolico e fotovoltaico**")
            plot(timeseries(proxy.rename("Carico residuo parziale").to_frame(),"GWh elettrici"),"terna_daily_proxy")
            st.caption("Proxy consuntiva; non sottrae importazioni e altre fonti, non misura il consumo di gas.")
    st.caption("Intervalli mancanti o in conflitto escludono il totale del giorno per quella metrica. Thermal include più combustibili; non è solo gas. Idroelettrico non identificato come rinnovabile puro.")
    if gas is not None:
        st.markdown("**Relazione con i prelievi termoelettrici SRG**")
        st.caption("ENTSOG · "+acquisition_label(gas["acquired"]))
        if gas["failed"]:
            st.warning("Aggiornamento ENTSOG non riuscito: ultima cache disponibile.")
        elif gas["cached"]:
            st.caption("ENTSOG: dati da cache; aggiornamento non richiesto.")
        if gas["metadata_warning"]:
            st.warning("ENTSOG: totale dichiarato discordante; completezza delle revisioni non certificata.")
        if gas["failed"] or gas["metadata_warning"]:
            st.caption("Confronto sospeso fino alla verifica della fonte ENTSOG.")
        review=power_gas_review(power,gas)
        pairs=review["pairs"]
        r=review["level_r"]
        a,b=st.columns(2)
        a.metric("Giorni confrontabili",f"{len(pairs)}/{review['expected_days']}")
        b.metric("Correlazione Pearson",numero(r,2) if r is not None else "Non calcolabile")
        if pairs:
            pair=pd.DataFrame(pairs)
            st.scatter_chart(pair,x="thermal_gwh",y="sr_gas_gwh",x_label="Terna · termoelettrico GWh elettrici",
                             y_label="ENTSOG · prelievi SRG GWh gas")
        with st.expander("Qualità del confronto Power–Gas"):
            st.metric("Correlazione variazioni giornaliere",numero(review["change_r"],2) if review["change_r"] is not None else "Non calcolabile")
            st.caption(str(review["change_n"])+" variazioni tra giorni consecutivi; minimo 7. Nessun collegamento attraverso giorni mancanti.")
            if review["missing_days"]:st.caption("Giorni non confrontabili: "+", ".join(review["missing_days"]))
            st.caption("Correlazione descrittiva, non prova predittiva. Pubblicazione originaria dei prelievi non verificata. Thermal include tutti i combustibili; perimetri diversi.")
        st.caption("Minimo 7 coppie valide. Nessun dato assunto zero, nessun input al forecast.")
    else:
        st.caption("Confronto ENTSOG non disponibile per il periodo acquisito.")
    with st.expander("Copertura temporale e download"):
        st.dataframe(frame.assign(metric=frame.metric.map(LABELS)).rename(columns={"gas_day":"Giorno gas","metric":"Indicatore","gwh":"GWh elettrici","valid_slots":"Intervalli validi","expected_slots":"Intervalli attesi"}),hide_index=True,width="stretch")
        st.download_button("CSV Terna con fonte",frame.assign(source="Terna",source_url=PORTAL,
            acquired_at=power["acquired"],time_convention="assumed interval start; Rome 06:00 gas day").to_csv(index=False),
            "igor-terna-giorni-gas.csv","text/csv")
        st.caption("Dati API in sessione; prelievi pubblici ENTSOG in cache SQLite. Le analisi AI possono consultare aggregati pubblici, non archivi importati automaticamente.")
        st.markdown(f"[Terna]({PORTAL}) · [ENTSOG]({ENTSOG_URL})")
    history_panel()
