"""Descriptive, backward-looking robust anomaly scores; no event inference."""
from datetime import date,timedelta
from statistics import median
import math
import re

INTENT=re.compile(r"\b(?:anomali[ae]|anomal[oi]|outlier|scostament[oi]\s+anomal[oi])\b",re.I)
Z_THRESHOLD=3.5
REL_THRESHOLD=30.0


def assess(value,history,*,relative_threshold=REL_THRESHOLD):
    """Median/MAD score. Constant baselines use a labelled fallback, not z."""
    if not math.isfinite(float(value)) or not history or not all(math.isfinite(float(v)) for v in history):
        return None
    values=[float(v) for v in history]
    center=median(values)
    delta=float(value)-center
    mad=median(abs(v-center) for v in values)
    relative=100*delta/abs(center) if center!=0 else None
    if not math.isfinite(delta) or not math.isfinite(mad) or relative is not None and not math.isfinite(relative):
        return None
    if mad>0:
        score=.67448975*delta/mad
        if not math.isfinite(score):return None
        method="modified_z"
        flagged=abs(score)>=Z_THRESHOLD
    else:
        score=None
        # A zero MAD is not a zero variance estimate or infinite significance.
        method="zero_mad_relative" if center else "zero_mad_unscorable"
        flagged=abs(relative)>relative_threshold if relative is not None else None
    return {"value":float(value),"baseline":center,"baseline_n":len(values),"mad":mad,
            "delta":delta,"delta_pct":relative,"score":score,"method":method,
            "flagged":flagged,"direction":"above" if delta>0 else "below" if delta<0 else "equal"}


def scan(series,grain):
    """Use only prior dates within the supplied window; no imputation."""
    points=series["points"]
    days=[date.fromisoformat(p["period"]) for p in points]
    if days!=sorted(set(days)) or grain not in ("gas_day","month"):
        return {"id":series["id"],"status":"unavailable","tested":0,"alerts":[],
                "reason":"Date non compatibili."}
    rows=[];unscorable=0;warmup=0;tested=0
    for i,(day,p) in enumerate(zip(days,points)):
        if grain=="gas_day":
            eligible=[j for j in range(i) if days[j]>=day-timedelta(days=56) and days[j].weekday()==day.weekday()]
            minimum=6
        else:
            eligible=[j for j in range(i) if 1<=(day.year-days[j].year)*12+day.month-days[j].month<=12]
            minimum=12
        if len(eligible)<minimum:
            warmup+=1
            continue
        result=assess(p["value"],[points[j]["value"] for j in eligible])
        if result is None or result["flagged"] is None:
            unscorable+=1
            continue
        tested+=1
        if result["flagged"]:
            rows.append({"period":p["period"],**result,
                         "baseline_from":points[eligible[0]]["period"],"baseline_to":points[eligible[-1]]["period"]})
    return {"id":series["id"],"metric":series["metric"],"unit":series["unit"],"source":series["source"],
            "scope":series["scope"],"provenance":series["provenance"],"status":"available" if tested else "unavailable",
            "tested":tested,"warmup":warmup,"unscorable":unscorable,"alerts":rows,
            "z_threshold":Z_THRESHOLD,"zero_mad_relative_threshold_pct":REL_THRESHOLD,
            "method":"Stesso giorno della settimana, fino a 8 settimane precedenti" if grain=="gas_day" else "12 mesi precedenti, senza correzione stagionale",
            "limitation":"Soglie euristiche, non probabilità. Le anomalie sono scostamenti statistici, non guasti, interruzioni o segnali di trading. Nessun aggiustamento per trend, festività o temperatura."}
