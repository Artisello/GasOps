"""On-demand SRG forecast and diagnostics; acquisition only on explicit request."""
import json
import os
from .forecast import engine_revision
import streamlit as st
import plotly.graph_objects as go
from .operational_demand_forecast import build,cached_bundle,ANNUAL,ADAPTIVE,AUTOREGRESSIVE,ENSEMBLE
from .visuals import chart_style,plot
from .italiano import numero
from .gas_calendar import closed_gas_day
from .operational_snapshot import read_view

# Streamlit hashes the decorated function, not its imported dependencies.
# Include their source content so an unchanged ENTSOG snapshot cannot
# reuse an obsolete model, readiness policy or risk result after deployment.
_ENGINE_FILES=("operational_demand_forecast.py","forecast.py","forecast_calendar.py",
    "risk.py","quality.py","temporal_provenance.py","entsog.py","gas_calendar.py",
    "data.py","models.py","predictive.py")


def _engine_revision(root=None):
    return engine_revision(files=_ENGINE_FILES,root=root)


@st.cache_data(show_spinner=False,max_entries=8)
def _computed(engine_revision,fingerprint,closed,acquired,failed,history_in_progress,_bundle,_now):
    return {**build(_bundle,_now,require_annual=True,history_in_progress=history_in_progress),
            "engine_revision":engine_revision}

def _ordinary_srg_diagnostics(saved):
    """Bounded, safe journal evidence even before historical recovery starts."""
    keys=("first","last","at","outcome","reason_code","http_status",
          "observed_days","window_days","failure_streak","response_partial")
    def fields(row):
        return {key:row[key] for key in keys if key in row}
    failures=saved.get("daily_request_failures",{}).get("srg",{})
    recent=sorted(failures.items(),key=lambda item:(item[1].get("at",""),item[0]),reverse=True)
    return {"latest_request":fields(saved.get("request_attempts",{}).get("srg",{})),
            "failed_days_recorded":len(failures),
            "recent_failed_days":[{"day":day,**fields(row)} for day,row in recent[:30]]}


def current_report(store,now):
    """Same cache-only report and derived computation for forecast laboratory and assistant."""
    from .operational_acquisition import journal,acquisition_progress
    from .event_recovery import provider_paused,provider_retry_at
    from .srg_history import plan
    with read_view(store) as view:
        bundle=cached_bundle(view,now)
        saved=journal(view)
        lane=acquisition_progress(saved,now)["lanes"].get("entsog",{})
        eligibility={}
        if lane.get("state") in ("queued","running"):
            eligibility.update(state="lane_busy",next_eligible_at=None,windows=[])
        else:
            plan(view,saved,now,diagnostics=eligibility)
    batch=saved.get("srg_history_batch",{})
    # A crashed worker's old running marker must not suspend the next
    # process forever; it must belong to the current running lane.
    active=bool(batch.get("state")=="running" and lane.get("state")=="running"
                and batch.get("started_at","")>=lane.get("queued_at","~"))
    revision=_engine_revision()
    report=({"available":False,"reason":"Storico giornaliero SRG non disponibile nella cache. Nessun dato di esempio.",
             "engine_revision":revision}
            if bundle is None else _computed(revision,bundle.fingerprint,closed_gas_day(now),bundle.origin.retrieved_at,bundle.origin.refresh_failed,active,bundle,now))
    # Operational diagnostics are not cached with the numerical model.
    return {**report,"report_schema":"srg_forecast_v2_repair_diagnostics",
            "history_recovery":{"eligibility":eligibility,"last_batch":saved.get("srg_history_last_batch"),
            "attempts":saved.get("srg_history_attempts",{}),
            "slice_attempts":saved.get("srg_history_slice_attempts",{}),
            "batch":batch,"batch_active":active,
            "lane":lane,
            "ordinary_srg":_ordinary_srg_diagnostics(saved),
            "storage":{"state_directory_configured":bool(os.environ.get("GASOPS_STATE_DIR")),
                       "durability":"unverified","readable_srg_bundle":bundle is not None,
                       "acquisition_journal_present":bool(saved)},
            "provider_pause":saved.get("provider_throttle",{}).get("entsog"),
            "provider_pause_active":provider_paused(saved,"entsog",now),
            "provider_retry_at":retry.isoformat() if (retry:=provider_retry_at(saved,"entsog")) else None}}


def recovery_control(store,now,recovery):
    """Explicit continuation through the existing single shared worker."""
    from .operational_acquisition import schedule,journal,network_allowed
    from .operational_progress import watch
    from .srg_history import INTERVAL
    from .freshness import timestamp
    from .visuals import local_time
    paused=recovery.get("provider_pause_active",False)
    previous=timestamp(recovery.get("last_batch"))
    cooling=previous is not None and previous<=now<previous+INTERVAL
    lane=recovery.get("lane",{})
    busy=recovery.get("batch_active",False) or lane.get("state") in ("queued","running")
    if paused:
        retry=timestamp(recovery.get("provider_retry_at"))
        st.caption("Pausa ENTSOG attiva"+(" fino alle "+local_time(retry) if retry else "")+".")
    elif cooling:
        st.caption("Prossimo lotto eleggibile dopo "+local_time(previous+INTERVAL)+".")
    eligibility=recovery.get("eligibility",{})
    if eligibility.get("state")=="retry_backoff":
        retry=timestamp(eligibility.get("next_eligible_at"))
        if retry:st.caption("Finestre storiche in backoff: prossimo tentativo non prima delle "+local_time(retry)+".")
    elif eligibility.get("state")=="eligible":
        st.caption("Finestre storiche eleggibili: "+", ".join(w["first"]+" — "+w["last"] for w in eligibility["windows"])+".")
    elif eligibility.get("state")=="no_missing_closed_months":
        st.caption("Nessuna lacuna nei mesi storici chiusi rilevata dal piano; il mese corrente segue il recupero ordinario.")
    if st.button("Recupera storico SRG",key="srg_history_recover",
                 disabled=paused or cooling or busy or not network_allowed()):
        # No network map, GIE or secondary jobs: only the existing SRG
        # recent window and due historical months. schedule deduplicates
        # concurrent sessions and honors all ordinary retry policies.
        job=schedule(store,None,now,sources=("srg",),maintain_current=True,forecast_history=True)
        if job is None:st.caption("Nessuna acquisizione SRG eleggibile in questo momento.")
        else:
            watch(store,job,journal(store).get("connections",{}))
            return True
    elif busy:
        st.caption("Acquisizione ENTSOG in corso; le copie disponibili restano consultabili.")


def _plot_series(report,label,*,reference=False):
    history,points=report["history"],report["points"]
    fig=go.Figure()
    fig.add_trace(go.Scatter(x=[r["day"] for r in history],y=[r["value"] for r in history],
        name="Prelievi osservati SRG",mode="lines+markers",connectgaps=False,line=dict(color="#64748b")))
    x=[r["day"] for r in points]
    if all(r["lower_80"] is not None for r in points):
        fig.add_trace(go.Scatter(x=x,y=[r["lower_80"] for r in points],mode="lines",line=dict(width=0),
            showlegend=False,hoverinfo="skip"))
        fig.add_trace(go.Scatter(x=x,y=[r["upper_80"] for r in points],mode="lines",line=dict(width=0),
            fill="tonexty",fillcolor="rgba(210,150,55,0.18)",name="Intervallo empirico 80%",hoverinfo="skip"))
    fig.add_trace(go.Scatter(x=x,y=[r["estimate"] for r in points],mode="lines+markers",name=label,
        line=dict(color="#94a3b8" if reference else "#D29637",dash="dot" if reference else "dash"),
        customdata=[("Riferimento per giorno chiuso" if reference else "Stima di giorno chiuso") if r["period_state"]=="closed_unobserved" else label for r in points],
        hovertemplate="%{x}<br>%{y:,.1f} GWh/d<extra>%{customdata}</extra>"))
    fig.update_layout(height=310,yaxis_title="GWh/d",xaxis_title=None,
        margin=dict(l=12,r=18,t=42,b=58),legend=dict(orientation="h",x=0,y=1.03,yanchor="bottom",traceorder="normal"),
        xaxis=dict(type="date",tickformat="%d/%m",nticks=7,automargin=True))
    plot(chart_style(fig),"overview_srg_demand_forecast")


def panel(store,now):
    st.subheader("Previsione fabbisogno gas · SRG")
    report=current_report(store,now)
    if recovery_control(store,now,report["history_recovery"]):
        st.caption("Aggiornamento richiesto; il report sarà rivalutato al termine del lavoro condiviso.")
    if not report["available"]:
        if reference:=report.get("reference"):
            _plot_series(reference,"Riferimento settimanale · non una previsione",reference=True)
            from .freshness import timestamp
            from .visuals import local_time
            st.caption("Ripete i sette giorni osservati dal "+reference["training_first"]+
                " al "+reference["last_observed"]+" · ENTSOG · acquisizione "+local_time(timestamp(report["source_acquired"]))+".")
            st.caption(report["reason"])
        else:
            st.info(report["reason"])
        readiness=report.get("annual_readiness",{})
        n=readiness.get("valid_days",0)
        minimum=readiness.get("required_valid_days",650)
        months=readiness.get("months",[])
        passed=sum(m["missing_days"]==0 for m in months)
        st.progress(min(1.,n/minimum),text=f"Storico biennale: {n}/{minimum} giorni validi minimi.")
        if months:
            st.progress(passed/12,text=f"Copertura stagionale: {passed}/12 mesi dell’anno soddisfano la soglia.")
            deficits=[m for m in months if m["missing_days"]]
            if deficits:
                names=("Gen","Feb","Mar","Apr","Mag","Giu","Lug","Ago","Set","Ott","Nov","Dic")
                st.caption("Giorni validi ancora necessari: "+", ".join(
                    names[m["month"]-1]+" "+str(m["missing_days"]) for m in deficits)+".")
            if readiness["first"]:
                st.caption("Finestra effettiva del requisito annuale: "+readiness["first"]+" — "+readiness["last"]+".")
        st.caption(str(report.get("observed_days",0))+"/1.096 giorni completi nella finestra triennale.")
        recovery=report["history_recovery"]
        batch=recovery.get("batch",{})
        if recovery.get("batch_active"):
            st.caption(f"Lotto in corso: {batch.get('attempted',0)}/{batch.get('planned',0)} finestre tentate.")
        elif recovery.get("provider_pause_active"):
            st.caption("Recupero sospeso per rispettare la pausa del provider.")
        elif recovery.get("lane",{}).get("state") in ("queued","running"):
            lane=recovery["lane"]
            st.caption(f"Coda ENTSOG complessiva: {lane.get('attempted',0)}/{lane.get('planned',0)} attività tentate; lotto storico SRG non attivo.")
        latest=recovery["ordinary_srg"]["latest_request"]
        if latest.get("outcome")=="failed":
            reason=latest.get("reason_code") or "non classificato"
            http=latest.get("http_status")
            st.caption("Ultima richiesta SRG ordinaria: "+reason+(f" · HTTP {http}" if http else "")+".")
        if not recovery["storage"]["readable_srg_bundle"]:
            st.caption("Nessuna copia SRG leggibile nello store corrente. La persistenza tra reboot dipende dal volume del deployment; non è verificata.")
        with st.expander("Copertura mensile SRG"):
            attempts=recovery.get("attempts",{})
            rows=[]
            for month in reversed(report.get("history_months",[])):
                attempt=attempts.get(month["month"]+"-01",{})
                rows.append({"Mese":month["month"],"Giorni validi":month["valid_days"],
                    "Giorni attesi":month["expected_days"],"Ultimo esito":attempt.get("outcome","non registrato"),
                    "Motivo":attempt.get("reason_code"),"HTTP":attempt.get("http_status"),
                    "Ultimo tentativo":attempt.get("at")})
            if rows:st.dataframe(rows,hide_index=True,width="stretch")
            else:st.caption("Copertura non disponibile; consulta il registro nell’export.")
            if recovery.get("slice_attempts"):
                st.caption("Finestre brevi di riparazione · esiti per singola richiesta, non per mese.")
                st.dataframe([{"Da":v["first"],"A":v["last"],"Esito":v["outcome"],"Motivo":v.get("reason_code"),"HTTP":v.get("http_status"),"Valori validi":v.get("valid_cells"),"Valori attesi":v.get("expected_cells"),"Tentativo":v["at"]} for v in reversed(list(recovery["slice_attempts"].values()))],hide_index=True,width="stretch")
        st.download_button("Scarica diagnostica SRG",json.dumps(report,ensure_ascii=False,indent=2,allow_nan=False),
            "igor-srg-demand-forecast.json","application/json",key="overview_srg_forecast_export",on_click="ignore")
        return
    reference=report.get("reference_only",False) or report.get("publication_state")=="evaluated_reference"
    if report.get('short_term_only'):
        st.caption('Previsione a sette giorni verificata su un blocco storico separato. Modello annuale e rischio ancora in attesa della copertura biennale.')
    if reference:
        st.warning("Riferimento settimanale: nessun candidato stagionale ha superato tutti i criteri di promozione. Consulta il confronto nella sezione Qualità previsione e rischio domanda.")
    _plot_series(report,"Riferimento settimanale" if reference else "Previsione SRG",reference=reference)
    model={ANNUAL:"Regressione stagionale annuale", ADAPTIVE:"Regressione stagionale annuale · livello recente", AUTOREGRESSIVE:"Ridge autoregressivo · percorso diretto a 7 giorni", ENSEMBLE:"Combinazione stagionale e Ridge · pesi 50/50", "weekday_median":"Mediana per giorno della settimana",
           "weekly_naive":"Riferimento settimana precedente"}[report["model"]]
    st.caption(model+" · input della previsione: "+report["model_training_first"]+" — "+report["model_training_last"]+
        " ("+str(report["model_training_days"])+" giorni validi).")
    st.caption("Storico disponibile: "+report["history_first"]+" — "+report["history_last"]+
        " · "+str(report["observed_days"])+" giorni completi su finestra di 36 mesi; "+str(report["provisional_inputs"])+
        " non confermati. Perimetro SRG; i giorni conclusi senza dato restano stime.")
    if not report["annual_candidate_ready"]:
        st.caption("Storico biennale in recupero · "+str(report["observed_days_last_730"])+
            "/730 giorni completi negli ultimi 730. Candidato annuale ammesso da 650 giorni validi distribuiti nelle stagioni; nessuna validazione annuale implicita.")
    if report["refresh_failed"]:st.caption("Una o più acquisizioni precedenti sono state conservate dopo un errore.")
    if report["model"]==ADAPTIVE:st.caption("Correzione fissa del livello recente, senza previsione meteorologica.")
    risk=report["risk"]
    with st.expander("Qualità previsione e rischio domanda"):
        st.caption("Confronto cronologico su date comuni; selezione e calibrazione separate. Etichette storiche revisionabili, non vintage originali. Se il candidato annuale non migliora i risultati, resta il riferimento settimanale.")
        if report["selection_n"]:
            st.dataframe([{"Modello":m,**v} for m,v in report["selection_scores"].items() if v],hide_index=True,width="stretch")
            decision=report.get("selection_decision",{})
            if decision.get("ensemble_weights"):
                st.caption("Combinazione 50/50 dei percorsi stagionale e Ridge: pesi fissi, stessi criteri di promozione, nessun fitting aggiuntivo.")
            seasons=decision.get("selection_seasons",{})
            if seasons:
                labels={"winter":"Inverno","spring":"Primavera","summer":"Estate","autumn":"Autunno"}
                st.caption("Selezione: "+str(decision["selection_calendar_days"])+" giorni di calendario · "+
                    str(decision["seasons_represented"])+"/4 stagioni rappresentate. "+
                    ("Finestra annuale." if decision["full_year_selection"] else "Finestra parziale per preservare la calibrazione."))
                st.dataframe([{"Stagione":labels[name],"Percorsi":v["paths"],
                    "Settimane non sovrapposte":v["nonoverlapping_paths"],"Modello":model,
                    "MAE (GWh/d)":score["mae"] if score else None,
                    "RMSE (GWh/d)":score["rmse"] if score else None}
                    for name,v in seasons.items() for model,score in v["scores"].items()],hide_index=True,width="stretch")
            ridge=decision.get("autoregressive_training")
            if ridge:
                st.caption("Ridge autoregressivo · "+str(ridge["training_paths"])+" coppie input/target di sette giorni; "+
                    str(ridge["training_days"])+" giorni distinti fra training e input recente. "+
                    ("Escluso: supporto comune o previsione finale insufficiente." if decision.get("autoregressive_exclusion") else "Confronto sulle stesse origini degli altri candidati.")+
                    " Nessuna previsione meteo futura utilizzata.")
            checks=decision.get("candidates",{})
            if checks:
                names={"enough_paths":"Campione minimo","positive_baseline_mae":"MAE baseline positivo",
                    "finite_final_path":"Previsione finale finita","mae_gain_5pct":"MAE migliore di almeno 5%",
                    "rmse_no_worse":"RMSE non peggiore","mae_path_no_worse":"MAE percorso non peggiore",
                    "rmse_path_no_worse":"RMSE percorso non peggiore"}
                for candidate,decision in checks.items():
                    st.caption(candidate+": "+("criteri superati" if decision["eligible"] else
                        "criteri non superati: "+", ".join(names.get(k,k) for k in decision["failed_checks"]))+".")
                st.caption("La variante di livello recente corregge la regressione annuale con metà dell’errore medio della settimana precedente, stimato fuori campione. Nessun tuning sul blocco di calibrazione.")
        else:st.caption("Campione di selezione insufficiente: riferimento settimanale non validato.")
        recovery=report["history_recovery"]
        attempts=recovery["attempts"]
        st.caption("Recupero mensile SRG · "+str(len(attempts))+" mesi tentati · ultimo lotto: "+
                   str(recovery["last_batch"] or "non registrato")+".")
        st.caption("Copertura mensile e ultimi tentativi dettagliati nell’export JSON · "+str(len(recovery.get("slice_attempts",{})))+" finestre brevi registrate.")
        replay=report.get("replay_history",{})
        if replay.get("calibration_first"):
            st.caption("Archivio errori fuori dal training · "+replay["calibration_first"]+" — "+
                replay["calibration_last_target"]+" · "+str(report["calibration_paths"])+" percorsi prima del filtro stagionale · "+
                str(replay["calibration_nonoverlapping_paths"])+" finestre non sovrapposte.")
        conditioning=risk.get("conditioning",{})
        if conditioning:
            method=("Calendario stagionale ±45 giorni" if conditioning["method"]=="seasonal_calendar"
                    else "Campione complessivo · supporto stagionale insufficiente")
            st.caption(method+" · "+str(conditioning["seasonal_paths"])+" percorsi stagionalmente vicini su "+
                str(conditioning["available_paths"])+" disponibili; "+str(conditioning["used_paths"])+
                " utilizzati. Non è una calibrazione meteorologica.")
        if risk["available"]:
            lo,hi=risk["p80_total_gwh"]
            st.caption("Monte Carlo · "+numero(risk["simulations"],0)+" estrazioni da "+str(risk["calibration_paths"])+" percorsi storici. Totale 7 giorni, intervallo empirico 80% (supporto esatto): "+numero(lo,0)+"–"+numero(hi,0)+" GWh.")
            if (median:=risk.get("empirical_median_total_gwh")) is not None:
                st.caption("Totale del modello: "+numero(sum(p["estimate"] for p in report["points"]),0)+
                    " GWh · mediana dei percorsi empirici: "+numero(median,0)+" GWh. La mediana non sostituisce la previsione selezionata.")
            if mc:=risk.get("monte_carlo_diagnostics"):
                st.caption("Errore Monte Carlo sulla media: "+numero(mc["mean_total_error_gwh"],1)+
                    " GWh rispetto al supporto esatto · errore standard delle estrazioni: "+numero(mc["mean_total_mc_se_gwh"],1)+
                    " GWh. Più estrazioni non aggiungono settimane storiche.")
            directions=(("Sopra previsione",risk["tails"]),("Sotto previsione",risk.get("downside_tails",{})))
            st.dataframe([{"Scostamento":direction,"Livello":level+"%","VaR (GWh)":v["var"],"CVaR (GWh)":v["cvar"],
                "Massa storica in coda":v["historical_tail_mass"],"Massa non sovrapposta":v["nonoverlapping_tail_mass"],
                "Settimane aggiuntive minime":v["additional_nonoverlapping_paths"],
                "Esito":{"insufficient_nominal_support":"Non disponibile","insufficient_disjoint_support":"Esplorativo · settimane insufficienti",
                         "descriptive_disjoint_support":"Descrittivo · non validato"}[v["support_status"]]}
                for direction,tails in directions for level,v in tails.items()],hide_index=True,width="stretch")
            st.caption("Code volumetriche nei due versi rispetto al fabbisogno previsto, non deficit di mercato né costo monetario. Percorsi sovrapposti; numero non sovrapposto: "+str(risk["nonoverlapping_paths"])+". Le code sono esplorative, non probabilità calibrate. Anche settimane disgiunte possono essere correlate.")
            sensitivity=[{"Scostamento":direction,"Livello":level+"%","Fasi con supporto":v["phase_sensitivity"]["eligible_phases"],
                "VaR min–max (GWh)":v["phase_sensitivity"]["var_range_gwh"],
                "CVaR min–max (GWh)":v["phase_sensitivity"]["cvar_range_gwh"]}
                for direction,tails in directions for level,v in tails.items() if v["phase_sensitivity"]["eligible_phases"]>=2]
            if sensitivity:
                st.caption("Sensibilità alle sette possibili fasi di calendario · non intervallo di confidenza.")
                st.dataframe(sensitivity,hide_index=True,width="stretch")
        else:st.caption(risk["reason"])
        backtest=risk.get("backtest",{})
        if backtest:
            n=backtest["windows"]
            coverage=backtest["interval80_coverage"]
            st.caption("Backtest rischio · "+str(n)+" settimane non sovrapposte · copertura empirica dell’intervallo 80%: "+
                ("N/D" if coverage is None else numero(100*coverage,1)+"%")+
                " · "+("campione insufficiente" if backtest["interval_status"]=="insufficient_evaluation_support" else "diagnostica descrittiva")+".")
            if backtest.get("tails"):
                st.dataframe([{"Scostamento":direction,"Livello":level+"%","Settimane valutate":t["windows"],
                    "Superamenti VaR":t["strict_exceedances"],"Pari al VaR":t["ties_at_var"],
                    "Superamenti di riferimento":t["expected_strict_exceedances_reference"],
                    "Settimane minime":t["required_evaluation_windows"],
                    "Settimane mancanti":t["additional_evaluation_windows"],
                    "Residuo medio ES (GWh)":t["mean_es_identification_residual_gwh"],
                    "Esito":"Supporto insufficiente" if t["status"]=="insufficient_evaluation_support" else "Descrittivo"}
                    for direction,tails in (("Sopra previsione",backtest["tails"]),("Sotto previsione",backtest.get("downside_tails",{})))
                    for level,t in tails.items()],hide_index=True,width="stretch")
            diagnostics=[("Totale 7 giorni","GWh",backtest.get("total_diagnostics",{}))]+[
                ("D+"+str(row["horizon"]),"GWh/d",row) for row in backtest.get("horizon_diagnostics",[])]
            if any(row.get("n") for _,_,row in diagnostics):
                st.dataframe([{"Orizzonte":label,"Unità":unit,"Settimane":row["n"],
                    "Copertura 80%":100*row["coverage"],"MAE":row["mae"],"Bias stima−osservato":row["bias"],
                    "Ampiezza media":row["mean_width"],"Score intervallo 80%":row["mean_interval_score"]}
                    for label,unit,row in diagnostics if row.get("n")],hide_index=True,width="stretch")
                st.caption("Lo score penalizza sia intervalli ampi sia osservazioni fuori fascia; meno è meglio. Copertura descrittiva, senza ampliamento automatico delle fasce.")
            st.caption("Replay con soli errori precedenti alla settimana valutata; storico revisionabile. Nessuna certificazione statistica di VaR o CVaR.")
        st.download_button("Scarica previsione e rischio SRG",json.dumps(report,ensure_ascii=False,indent=2,allow_nan=False),
            "igor-srg-demand-forecast.json","application/json",key="overview_srg_forecast_export",on_click="ignore")
