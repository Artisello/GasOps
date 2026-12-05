"""Local readout of the exact SRG forecast used in Panoramica.

Derived public-data output, never a new remote inference or a national/price
risk estimate. The full briefing keeps this annex outside the LLM payload.
"""
from datetime import datetime
from math import fsum
import re
import sqlite3

from .italiano import numero
from .models import Kind,Origin,Run

KEY="assistant_srg_forecast_v1"
DIRECT="assistant_srg_readout"
QUESTION="Qual è la prossima previsione dei prelievi SRG?"
LIMIT=("Perimetro: prelievi SRG, non consumi nazionali. Rischio volumetrico a sette giorni, "
       "non deficit fisico, VaR monetario o settlement. Backtest retrospettivo su dati revisionabili.")

# Intentionally narrow readout commands. Explicit dates, other horizons,
# hypothetical shocks, financial risk and mixed questions retain their routes.
def intent(question):
    text=re.sub(r"\s+"," ",question.casefold().strip().rstrip("?.!"))
    return text==QUESTION.casefold().rstrip("?") or bool(re.fullmatch(
        r"(?:mostra(?:mi)? |dammi |qual è (?:il |la )?)?"
        r"(?:prevision[ei](?: del | dei | di | )?(?:fabbisogno gas |prelievi |domanda |domanda gas )?"
        r"|forecast(?:ing)? |monte carlo |var(?: e cvar)? |cvar |rischio (?:domanda |volumetrico )?)"
        r"(?:srg|della panoramica)(?: (?:dei |del )?prossimi 7 giorni)?",text))


def capture(store,now):
    from .operational_demand_forecast_page import current_report
    try:
        return current_report(store,now)
    except (ValueError,TypeError,KeyError,AttributeError,OSError,RuntimeError,ArithmeticError,sqlite3.Error):
        return {"available":False,"reason":"Previsione SRG non disponibile nella cache; nessun valore sostitutivo."}


def lines(data,*,compact=False):
    if not data.get("available"):
        return ["Previsione SRG: "+data.get("reason","Non disponibile.")+
                (" · "+str(data["observed_days"])+" giorni validi." if "observed_days" in data else "")]
    from .operational_demand_forecast import ENSEMBLE,MIN_EVALUATION_WINDOWS
    pts=data["points"]
    risk=data["risk"]
    fmt=lambda v:numero(v,1)
    output=["Previsione prelievi SRG · "+pts[0]["day"]+" – "+pts[-1]["day"]+" · "+data["model"]+".",
            "Input del modello: "+data["model_training_first"]+" – "+data["model_training_last"]+
            " · "+str(data["model_training_days"])+" giorni validi; storico disponibile: "+
            str(data["observed_days"])+" giorni, "+str(data["provisional_inputs"])+" non confermati.",
            "Fonte ENTSOG · acquisizione "+data["source_acquired"]+
            (" · aggiornamento fallito, copia conservata." if data["refresh_failed"] else "."),
            "Totale stimato dei sette giorni: "+fmt(fsum(p["estimate"] for p in pts))+" GWh."]
    if data.get("publication_state")=="evaluated_reference":
        output.append("Riferimento settimanale prevalente nel confronto cronologico: ripete la settimana precedente, non è una previsione stagionale.")
        for model,decision in data.get("selection_decision",{}).get("candidates",{}).items():
            if decision["failed_checks"]:
                output.append(model+" · criteri di promozione non superati: "+", ".join(decision["failed_checks"])+".")
    elif data.get('short_term_only'):
        output.append('Modello di breve periodo: candidato congelato sulla selezione e verificato sul blocco successivo. Copertura annuale insufficiente; rischio non pubblicato.')
    elif data.get("reference_only"):
        output.append("Solo riferimento settimanale non validato: ripete la settimana precedente. Storico insufficiente per selezionare un modello.")
    if data.get("selection_decision",{}).get("ensemble_weights") and data["model"]==ENSEMBLE:
        output.append("Combinazione stagionale e Ridge con pesi fissi 50/50, selezionata prima della calibrazione.")
    for p in (pts[:1] if compact else pts):
        label="Stima giorno chiuso senza osservazione" if p["period_state"]=="closed_unobserved" else "Riferimento settimanale" if data.get("reference_only") or data.get("publication_state")=="evaluated_reference" else "Previsione"
        output.append(label+" "+p["day"]+": "+fmt(p["estimate"])+" GWh/d.")
    replay=data.get("replay_history",{})
    if replay.get("calibration_first"):
        output.append("Archivio errori retrospettivi: "+replay["calibration_first"]+" – "+
            replay["calibration_last_target"]+" · "+str(data["calibration_paths"])+" percorsi prima del filtro stagionale.")
    if risk["available"]:
        lo,hi=risk["p80_total_gwh"]
        conditioning=risk.get("conditioning",{})
        output.append("Monte Carlo: "+str(risk["simulations"])+" estrazioni da "+str(risk["calibration_paths"])+
                      " percorsi storici · "+str(risk["nonoverlapping_paths"])+" finestre non sovrapposte · "+
                      ("campione stagionale" if conditioning.get("method")=="seasonal_calendar" else "campione complessivo")+
                      ". Intervallo empirico P10–P90 del totale: "+fmt(lo)+"–"+fmt(hi)+" GWh.")
        if mc:=risk.get("monte_carlo_diagnostics"):
            output.append("Errore Monte Carlo sulla media: "+fmt(mc["mean_total_error_gwh"])+
                " GWh rispetto al supporto esatto; più estrazioni non aggiungono osservazioni storiche.")
        for level in ("90","95","99"):
            t=risk["tails"][level]
            if t["available"] and t["var"] is not None and t["cvar"] is not None:
                output.append("Domanda sopra previsione · VaR "+level+"%: "+fmt(t["var"])+" GWh; CVaR "+level+"%: "+fmt(t["cvar"])+" GWh · esplorativi.")
            else:
                output.append("VaR/CVaR "+level+"%: non disponibili (supporto storico insufficiente).")
            if "required_nonoverlapping_paths" in t:
                output.append("Supporto "+level+"%: "+str(risk["nonoverlapping_paths"])+"/"+
                    str(t["required_nonoverlapping_paths"])+" settimane non sovrapposte · "+
                    ("soglia minima raggiunta, indipendenza non verificata." if not t["additional_nonoverlapping_paths"] else
                     str(t["additional_nonoverlapping_paths"])+" settimane aggiuntive minime; supporto insufficiente."))
        for level in (("90",) if compact else ("90","95","99")):
            lower=risk.get("downside_tails",{}).get(level,{})
            if lower.get("available"):
                output.append("Domanda sotto previsione · VaR "+level+"%: "+fmt(lower["var"])+" GWh; CVaR "+level+"%: "+
                              fmt(lower["cvar"])+" GWh · stessi limiti di supporto storico, non un costo monetario.")
    else:
        output.append("Monte Carlo e VaR/CVaR non disponibili: "+risk.get("reason","Campione insufficiente."))
    back=risk.get("backtest",{})
    if back:
        coverage=back.get("interval80_coverage")
        output.append("Replay rischio: "+str(back["windows"])+" settimane valutate · copertura 80%: "+
                      ("N/D" if coverage is None else fmt(coverage*100)+"%")+
                      " · "+("campione insufficiente" if back["interval_status"]=="insufficient_evaluation_support"
                              else "diagnostica descrittiva")+".")
        horizons=[row for row in back.get("horizon_diagnostics",[]) if row["n"]>=MIN_EVALUATION_WINDOWS]
        if horizons:
            weakest=min(horizons,key=lambda row:row["coverage"])
            output.append("Copertura giornaliera minima nel replay: D+"+str(weakest["horizon"])+" · "+
                          fmt(100*weakest["coverage"])+"% per la fascia nominale 80%; diagnostica retrospettiva.")
        for level,t in back.get("tails",{}).items():
            if "required_evaluation_windows" in t:
                output.append("Replay VaR/CVaR "+level+"%: "+str(t["windows"])+"/"+
                    str(t["required_evaluation_windows"])+" settimane valutabili · "+
                    ("supporto insufficiente." if t["additional_evaluation_windows"] else "solo diagnostica descrittiva."))
    output.append(LIMIT+" Nessuna probabilità calibrata o certificazione statistica.")
    return output


def report(question,store,now):
    data=capture(store,now)
    acquired=datetime.fromisoformat(data["source_acquired"]) if data.get("source_acquired") else now
    return Run(question=question,source=Origin(name="ENTSOG · prelievi SRG / previsione locale",
        kind=Kind.FORECAST,grain="daily",fields=(),description=LIMIT,retrieved_at=acquired,
        latest_period=data.get("last_observed"),refresh_failed=data.get("refresh_failed",False),
        cached=bool(data.get("source_acquired"))),
        input_sha256=data.get("source_fingerprint",""),started_at=now,finished_at=now,
        assumptions={KEY:data,DIRECT:True,"ai_mode_reason":"Risultati locali condivisi con il laboratorio previsionale · nessuna chiamata al modello"},
        summary="\n".join(lines(data)))
