"""Explicit aggregate operational stress requests, evaluated locally."""
from datetime import date,timedelta
from decimal import Decimal
import json
import re
import sqlite3

from .finance import SecurityStress,stress_configuration,scenario
from .gas_calendar import closed_gas_day
from .models import Kind,Origin,Run

KEY="assistant_security_scenario"
PREFIX=re.compile(r"^\s*(?:scenario\s+operativo|stress\s+test\s+operativo)\s*:?\s*",re.I)
NUM=r"(\d{1,9}(?:[.,]\d{1,6})?)"
EXAMPLE="Scenario operativo: domanda +10%; ingressi -20%; GNL -15%; Monte Carlo"
LIMIT="Simulazione condizionale sul perimetro mappato; non previsione, bilancio nazionale certificato o probabilità reale di deficit."


def intent(question):
    return bool(PREFIX.match(question))


def parse(question,now):
    if not intent(question) or len(question)>600:
        raise ValueError(EXAMPLE)
    body=PREFIX.sub("",question,count=1).strip().rstrip(".")
    values={"demand_pct":Decimal(0),"cold_sensitivity_pct_c":Decimal(0)}
    seen=set()
    day=closed_gas_day(now)
    monte=False
    patterns=(
        ("demand_pct",r"(?:domanda|prelievi SRG)\s*\+\s*"+NUM+r"\s*%"),
        ("border_reduction_pct",r"(?:ingressi(?:\s+alle\s+frontiere)?|importazioni\s+via\s+gasdotto)\s*[-−]\s*"+NUM+r"\s*%"),
        ("lng_reduction_pct",r"(?:GNL|send-out GNL|rigassificazione)\s*[-−]\s*"+NUM+r"\s*%"),
        ("cold_deviation_c",r"freddo\s+"+NUM+r"\s*°\s*C"),
        ("cold_sensitivity_pct_c",r"sensibilità\s+"+NUM+r"\s*%\s*/\s*°\s*C"),
        ("storage_withdrawal_limit",r"(?:stoccaggio|erogazione stoccaggi)\s+max\s+"+NUM+r"\s*GWh\s*/\s*(?:d|g|giorno gas)"),
    )
    for clause in re.split(r"\s*;\s*",body):
        if not clause:raise ValueError(EXAMPLE)
        day_match=re.fullmatch(r"giorno gas\s+(\d{4}-\d{2}-\d{2})",clause,re.I)
        if day_match:
            field="day"
            day=date.fromisoformat(day_match[1])
        elif re.fullmatch(r"Monte Carlo",clause,re.I):
            field="monte_carlo";monte=True
        else:
            for field,pattern in patterns:
                match=re.fullmatch(pattern,clause,re.I)
                if match:
                    values[field]=Decimal(match[1].replace(",","."))
                    break
            else:
                raise ValueError("Parametro non riconosciuto; nessuna simulazione eseguita. "+EXAMPLE)
        if field in seen:raise ValueError("Parametro ripetuto; indica ogni shock una sola volta.")
        seen.add(field)
    if not seen.intersection({k for k,_ in patterns}):
        raise ValueError("Indica almeno uno shock quantitativo. "+EXAMPLE)
    if ("cold_deviation_c" in seen)!=("cold_sensitivity_pct_c" in seen):
        raise ValueError("Per il freddo indica sia lo scarto ipotetico in °C sia la sensibilità in %/°C.")
    closed=closed_gas_day(now)
    if not closed-timedelta(days=91)<=day<=closed:
        raise ValueError("Indica un giorno gas concluso negli ultimi 92 giorni.")
    return day,SecurityStress(**values),monte


def cached_case(store,state,day,now):
    from .italian_network import load_network_assets,security_scenario_case
    from .gas_data import source_context,MAP_STATE
    from .balancing_cockpit import inventory_state
    from .operational_acquisition import journal,failures
    from .system_status import build_status
    network=load_network_assets()
    window=source_context(network,(),state,now,store=store,first=day,last=day)
    local=inventory_state(window,state,day,history=True)
    failed=failures(journal(store),day)
    old=local.get(MAP_STATE,{})
    local[MAP_STATE]={**old,"failures":{**old.get("failures",{}),**dict.fromkeys(failed,True)}}
    local["operational_connections"]={"srg":{"failed":"srg" in failed}}
    for name,key in (("agsi","AGSI+_IT"),("alsi","ALSI_IT")):
        if name in failed and key in local:local[key]={**local[key],"error":"Aggiornamento non riuscito"}
    local.pop("last_run",None);local.pop("last_briefing",None)
    status=build_status(network,window["snapshots"],local,now,gas_day=day,interruptions=window["interruptions"])
    case=security_scenario_case(network,window["snapshots"],status,now,demand_basis="OBSERVED")
    # Chat uses a stricter baseline than the exploratory manual simulator.
    # No stale, estimated, partial or failed acquisitions can complete it.
    good=[]
    for item in case.inputs:
        entry=item.key.split(":",1)[-1] if item.key.startswith(("technical:","available:")) else item.key
        if entry in failed or (item.key in ("storage","injection") and "agsi" in failed) or (item.key=="lng" and "alsi" in failed):continue
        if item.response_partial or item.quality not in ("valid","fresh","observed","historical","capacity_interval"):continue
        if item.classification not in ("OBSERVED","MODEL OUTPUT"):continue
        if entry in case.entry_keys:
            relevant=[s for s in window["snapshots"] if s.point_direction==entry and s.first<=day<=s.last]
            if not relevant or any(s.failed or s.partial for s in relevant if s.acquired==max(x.acquired for x in relevant)):
                continue
        good.append(item)
    return case.model_copy(update={"inputs":tuple(good)})


def calculate(case,changes,monte):
    if case.mode!="PUBLIC" or changes.input_assumptions or changes.entry_key or changes.entry_outage or changes.capacity_reduction_pct:
        raise ValueError("Serve una base pubblica aggregata, senza ipotesi sostitutive o shock puntuali.")
    config=stress_configuration(case,changes)
    output=config["model_output"]
    risk=None
    if monte:
        if output["status"]=="Calcolabile sul perimetro dichiarato" and all(output["stress"][k] is not None for k in ("supply","demand")):
            from .risk import simulate,RiskSettings
            risk={"status":"available","summary":simulate(float(output["stress"]["demand"]),float(output["stress"]["supply"]),None,RiskSettings()).summary}
        else:risk={"status":"unavailable","reason":"Servono tutte le componenti compatibili per il Monte Carlo."}
    return json.loads(json.dumps({"configuration":config,"monte_carlo":risk,"limitation":LIMIT},default=str,allow_nan=False))


def scenario_report(question,store,state,now):
    def result(summary,payload=None,day=None):
        config=payload["configuration"] if payload else {}
        return Run(question=question,source=Origin(name="Stress Test · dati pubblici in cache",
            kind=Kind.SIMULATION,grain="daily",fields=(),description=LIMIT,retrieved_at=now,
            latest_period=day.isoformat() if day else None),input_sha256=config.get("input_sha256",""),
            assumptions={KEY:True,**({"security_scenario_evidence":payload} if payload else {})},
            summary=summary,started_at=now,finished_at=now,validated_at=now)
    try:day,changes,monte=parse(question,now)
    except ValueError as error:return result(str(error))
    try:payload=calculate(cached_case(store,state,day,now),changes,monte)
    except (ValueError,TypeError,KeyError,AttributeError,OSError,RuntimeError,ArithmeticError,sqlite3.Error):
        return result("Base operativa non disponibile o incompatibile; nessun valore sostitutivo.",day=day)
    return result("Scenario ipotetico · "+payload["configuration"]["model_output"]["status"]+". "+LIMIT,payload,day)


def render(report):
    import streamlit as st
    from .italiano import numero
    from .visuals import plot
    from .balancing_charts import security_comparison
    payload=report.assumptions.get("security_scenario_evidence")
    if not payload:
        st.info(report.summary)
        return
    config=payload["configuration"];output=config["model_output"]
    st.caption("SIMULAZIONE · giorno gas "+config["gas_day"]+" · "+output["status"])
    assumptions=config["assumptions"]
    labels={"demand_pct":("Domanda","+","%"),
        "border_reduction_pct":("Ingressi mappati","−","%"),
        "lng_reduction_pct":("GNL","−","%"),
        "cold_deviation_c":("Freddo","−"," °C"),
        "cold_sensitivity_pct_c":("Sensibilità","+","%/°C"),
        "storage_withdrawal_limit":("Erogazione stoccaggi max",""," GWh/d")}
    parts=[label+" "+sign+numero(float(assumptions[k]),2)+unit for k,(label,sign,unit) in labels.items()
           if assumptions.get(k) is not None and (float(assumptions[k])!=0 or k=="storage_withdrawal_limit")]
    st.caption("Ipotesi · "+(" · ".join(parts) or "nessuna variazione"))
    def fmt(v):
        return "N/A" if v is None else numero(float(v),1)+" GWh/d"
    a,b=st.columns(2)
    a.metric("Saldo base",fmt(output["baseline"]["balance"]))
    b.metric("Saldo simulato",fmt(output["stress"]["balance"]))
    c=output["coverage"]
    st.caption(f'Copertura: {c["valid"]}/{c["expected"]} componenti. N/A non significa zero.')
    # Compare only totals of compatible components; no plot of partial sums
    # as if they were total supply or demand.
    if all(output[k][f] is not None for k in ("baseline","stress") for f in ("supply","demand")):
        plot(security_comparison(output,aggregate=True),key="assistant_security_"+report.id)
    if output["missing"]:
        st.info("Saldo completo non calcolabile: mancano componenti compatibili. Dettagli nelle evidenze.")
    risk=payload.get("monte_carlo")
    if risk and risk["status"]=="available":
        m=risk["summary"]
        st.metric("Deficit nelle simulazioni",numero(100*m["probability_deficit"],1)+"%")
        st.caption("Frequenza condizionale a "+str(m["settings"]["simulations"])+" estrazioni gaussiane; ipotesi illustrative non calibrate. Non probabilità reale.")
        st.caption("CVaR 95% del deficit simulato: "+fmt(m["deficit_tail_gwh"]["95"]["cvar"]))
    elif risk:st.info(risk["reason"])
    st.caption(payload["limitation"])
    with st.expander("Ipotesi, fonti e risultati"):
        st.json(payload,expanded=False)
    st.download_button("Scarica scenario JSON",json.dumps(payload,ensure_ascii=False,indent=2),
        "igor-scenario-"+report.id[:10]+".json","application/json",key="assistant_security_export_"+report.id)
