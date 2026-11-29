"""Read-only daily exception screening of qualified aggregate observations.

No forecast-as-program, national reconciliation, dispatch or stress diagnosis.
"""
from datetime import timedelta
from decimal import Decimal
from .gas_calendar import gas_day_bounds

VERSION=1
D1_IDS=("demand","conventional","power","imports","lng","exports")
LABELS={"demand":"Prelievi SRG","conventional":"Domanda convenzionale SRG",
        "power":"Domanda termoelettrica SRG","imports":"Importazioni mappate",
        "lng":"Send-out GNL","exports":"Esportazioni mappate","withdrawal":"Erogazione stoccaggi Italia"}
LIMITATION="Soglie di screening I.G.O.R., non limiti di rete. Scostamenti descrittivi, non cause, deficit o diagnosi di stress fisico."


def _hours(day):
    start,end=gas_day_bounds(day)
    return (end-start).total_seconds()


def _why(m,day,now):
    if m is None or m.value is None:return "misura_mancante"
    if m.gas_day!=day:return "periodo_diverso"
    if not isinstance(m.value,Decimal) or not m.value.is_finite() or m.value<0:return "valore_non_valido"
    if m.unit!="GWh/d" or not m.scope:return "unita_o_perimetro_non_verificato"
    if m.status not in ("observed","historical"):return "non_osservato"
    if m.freshness!="fresh":return "qualita_o_freschezza_non_verificata"
    if m.coverage.expected<=0 or m.coverage.valid!=m.coverage.expected:return "copertura_incompleta"
    if m.retrieved_at is None or m.retrieved_at.utcoffset() is None or m.retrieved_at>now:
        return "acquisizione_non_verificata"
    if m.observed_at is not None and (m.observed_at.utcoffset() is None or m.observed_at>now):
        return "pubblicazione_non_verificata"
    if gas_day_bounds(day)[1]>now:return "giorno_non_concluso"
    return None


def _identity(m):
    return m.source_id,m.scope,m.unit,m.coverage.expected


def _evidence(m,day):
    if m is None:return {"period":str(day),"value":None}
    return {"period":m.gas_day.isoformat(),"value":str(m.value) if m.value is not None else None,
            "unit":m.unit,"source_id":m.source_id,"source":m.source,"scope":m.scope,
            "status":m.status,"freshness":m.freshness,"coverage":{"valid":m.coverage.valid,"expected":m.coverage.expected},
            "acquired":m.retrieved_at.isoformat() if m.retrieved_at else None,
            "published":m.observed_at.isoformat() if m.observed_at else None,
            "evidence_ids":list(m.evidence_ids)}


def _row(key,rule,current,history,day,now,yellow,red,unit):
    expected=1 if rule=="d1_pct" else 7
    dates=[day-timedelta(days=i) for i in range(1,expected+1)]
    row={"id":key,"label":LABELS[key],"rule":rule,"gas_day":str(day),"state":"unknown",
         "reason":None,"value":None,"baseline":None,"score":None,"score_unit":unit,
         "warning_threshold":str(yellow),"high_threshold":str(red),"baseline_n":0,
         "baseline_expected":expected,"current":_evidence(current,day),
         "comparators":[_evidence(history.get(d),d) for d in dates],
         "next_check":"Verificare il dato e le pubblicazioni comparabili."}
    reason=_why(current,day,now)
    if reason:
        row["reason"]=reason
        return row
    row["value"]=str(current.value)
    values=[];reasons=[]
    for d in dates:
        m=history.get(d)
        issue=_why(m,d,now)
        if issue is None and _identity(m)!=_identity(current):issue="perimetro_diverso"
        # Do not silently compare unequal 23/24/25-hour gas days.
        if issue is None and _hours(d)!=_hours(day):issue="durata_giorno_diversa"
        if issue:reasons.append({"period":str(d),"reason":issue})
        else:values.append(m.value)
    row["baseline_n"]=len(values)
    row["baseline_issues"]=reasons
    if len(values)!=expected:
        row["reason"]="comparatore_non_qualificato"
        return row
    baseline=sum(values)/Decimal(expected)
    row["value"]=str(current.value)
    row["baseline"]=str(baseline)
    if baseline<=0:
        row["reason"]="denominatore_nullo"
        return row
    score=(current.value-baseline)*100/baseline if rule=="d1_pct" else current.value/baseline
    magnitude=abs(score) if rule=="d1_pct" else score
    row.update(score=str(score),state="high" if magnitude>=red else "watch" if magnitude>=yellow else "normal",
               reason="soglia_superata" if magnitude>=yellow else "entro_soglia",
               next_check=("Confrontare le edizioni originali e verificare lo scostamento; non inferire la causa."
                           if magnitude>=yellow else "Nessuna verifica aggiuntiva da questa regola."))
    return row


def screen(day,now,current,prior,withdrawals,*,deviation_pct=30):
    """Same capture, exact D-1 and seven contiguous prior days, no imputation."""
    if now.utcoffset() is None:raise ValueError("Timestamp con fuso richiesto")
    red=Decimal(str(deviation_pct))
    if not red.is_finite() or not 0<red<=1000:raise ValueError("Soglia non valida")
    prev=day-timedelta(days=1)
    rows=[_row(k,"d1_pct",current.get(k),{prev:prior.get(k)},day,now,red/2,red,"%") for k in D1_IDS]
    rows.append(_row("withdrawal","withdrawal_ratio_7d",current.get("withdrawal"),withdrawals,day,now,
                     Decimal("1.25"),Decimal("1.5"),"×"))
    order={"high":0,"watch":1,"unknown":2,"normal":3}
    rows.sort(key=lambda r:order[r["state"]])
    counts={state:sum(r["state"]==state for r in rows) for state in order}
    return {"version":VERSION,"gas_day":str(day),"as_of":now.isoformat(),"counts":counts,
            "rows":rows,"scope":"Aggregati pubblici nei perimetri dichiarati",
            "limitation":LIMITATION,"national_balance_reconciled":False}
