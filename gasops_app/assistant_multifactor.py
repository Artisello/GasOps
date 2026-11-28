"""Bounded descriptive multiple regression. No causal or trading inference."""
import math
import re
import numpy as np

from . import assistant_sources as src

INTENT=re.compile(r"\b(?:regressione\s+multipla|analisi\s+multifattoriale)\b",re.I)
WEATHER_METRICS={
    "hdd":src.Metric("hdd","HDD base 18 °C","°C · giorno","flow"),
    "temperature_c":src.Metric("temperature_c","Temperatura media proxy","°C","level"),
}


def metric(source,field):
    if source==src.WEATHER:return WEATHER_METRICS[field]
    return next(m for m in src.METRIC_CATALOG[source] if m.field==field)


def select(question,grain,metric_keys):
    # Require explicit target and predictors, not a guessed direction.
    parts=re.split(r"\s+(?:su|in funzione di)\s+",question,flags=re.I)
    if len(parts)!=2:
        raise ValueError("Indica la variabile da analizzare e due fattori: regressione multipla dei prelievi SRG su HDD e riempimento degli stoccaggi.")
    left,right=parts
    target=metric_keys(left,grain)
    if len(target)!=1 or target[0] not in ((src.MONTHLY,"demand_gwh"),
          (src.DAILY,"demand_gwh"),(src.DAILY,"distribution_gwh"),
          (src.DAILY,"industry_gwh"),(src.DAILY,"power_gwh")):
        raise ValueError("Specifica un solo consumo nazionale mensile o indicatore di prelievo SRG giornaliero come variabile dipendente.")
    # Strip the explicit window before splitting factors.
    right=re.split(r"\s+(?:negli|nelle|dal|dall[’']|da|tra|fra)\s+(?=\d|ultim|gennaio|febbraio|marzo|aprile|maggio|giugno|luglio|agosto|settembre|ottobre|novembre|dicembre)",right,maxsplit=1,flags=re.I)[0]
    clauses=re.split(r"\s+e\s+|;\s*",right,flags=re.I)
    factors=[]
    for clause in clauses:
        if re.fullmatch(r"\s*(?:hdd|temperatura(?:\s+media)?)\s*",clause,re.I):
            if grain!="gas_day":raise ValueError("HDD e temperatura richiedono giorni gas.")
            factors.append((src.WEATHER,"hdd" if "hdd" in clause.casefold() else "temperature_c"))
        else:
            keys=metric_keys(clause,grain)
            if len(keys)!=1:raise ValueError("Specifica due fattori distinti, uno per termine.")
            factors.append(keys[0])
    allowed={(src.WEATHER,"hdd"),(src.WEATHER,"temperature_c"),("AGSI+","fill_pct"),
             ("AGSI+","stock_twh"),("AGSI+","withdrawal_gwh_d"),("AGSI+","injection_gwh_d"),
             (src.PRICE,"value"),(src.MONTHLY,"imports_gwh"),(src.MONTHLY,"production_gwh")}
    if len(factors)!=2 or len(set(factors))!=2 or any(k not in allowed for k in factors):
        raise ValueError("Servono due fattori distinti supportati. Esclusi componenti SRG dello stesso totale e identità contabili dirette.")
    if all(k[0]==src.WEATHER for k in factors) or set(factors)=={("AGSI+","fill_pct"),("AGSI+","stock_twh")}:
        raise ValueError("Fattori potenzialmente ridondanti: scegli due grandezze differenti.")
    return (*target,*factors)


def fit(series,rows):
    """Fit on first 80%, evaluate on last 20% without shuffling."""
    if len(series)!=3 or len(rows)!=3 or any(s["id"]!=r["id"] for s,r in zip(series,rows)):
        return {"status":"unavailable","reason":"Servono tre serie complete e compatibili."}
    dates=[[p["period"] for p in s["points"]] for s in series]
    if dates[0]!=dates[1] or dates[0]!=dates[2] or len(dates[0])<30:
        return {"status":"unavailable","reason":"Servono almeno 30 periodi completi e allineati."}
    if dates[0]!=sorted(set(dates[0])):
        return {"status":"unavailable","reason":"Sequenza temporale non valida."}
    n=len(dates[0]);split=int(n*.8)
    matrix=np.array([[p["value"] for p in s["points"]] for s in series],dtype=float).T
    if not np.isfinite(matrix).all():
        return {"status":"unavailable","reason":"Valori non finiti."}
    y=matrix[:,0];x=matrix[:,1:]
    mu=x[:split].mean(axis=0);sd=x[:split].std(axis=0)
    ym=y[:split].mean();ys=y[:split].std()
    if min(sd)<=1e-10 or ys<=1e-10:
        return {"status":"unavailable","reason":"Serie costante nel campione di stima."}
    z=(x-mu)/sd
    design=np.column_stack([np.ones(n),z])
    train=design[:split]
    if not np.isfinite(design).all():
        return {"status":"unavailable","reason":"Standardizzazione non valida."}
    r=float(np.corrcoef(z[:split].T)[0,1])
    vif=1/(1-r*r) if abs(r)<1 else math.inf
    if not math.isfinite(vif) or vif>10 or np.linalg.matrix_rank(train)<3:
        return {"status":"unavailable","reason":"Collinearità elevata: coefficienti non interpretabili."}
    coef=np.linalg.lstsq(train,y[:split],rcond=None)[0]
    pred=design@coef
    t=y[split:];p=pred[split:]
    denom=float(np.sum((t-t.mean())**2))
    r2=1-float(np.sum((t-p)**2))/denom if denom>1e-10 else None
    mae=float(np.mean(abs(t-p)));baseline=float(np.mean(abs(t-ym)))
    factors=[{"id":s["id"],"metric":s["metric"],"unit":s["unit"],
              "beta_standardized":float(coef[i+1]/ys),"coefficient":float(coef[i+1]/sd[i]),
              "vif":vif} for i,s in enumerate(series[1:])]
    result={"status":"available","target":series[0]["metric"],"unit":series[0]["unit"],
        "n":n,"train_n":split,"test_n":n-split,"train_to":dates[0][split-1],"test_from":dates[0][split],
        "test_r2":r2,"test_mae":mae,"baseline_mae":baseline,"factors":factors,
        "limitation":"Associazione condizionale descrittiva; non causalità. Fattori contemporanei osservati, non previsione ex ante. Stagionalità, autocorrelazione, endogeneità e relazioni di bilancio possono distorcere i coefficienti; nessun test di significatività."}
    numeric=[mae,baseline,*[v for f in factors for v in (f["coefficient"],f["beta_standardized"],f["vif"])]]
    if not all(math.isfinite(v) for v in numeric) or r2 is not None and not math.isfinite(r2):
        return {"status":"unavailable","reason":"Risultato numerico non valido."}
    return result
