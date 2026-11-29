"""Qualified AGSI+ inventory and flow trends, never a deliverability model."""
from datetime import timedelta
from decimal import Decimal as D,localcontext
from .gas_calendar import gas_day_bounds
from .early_warning import _evidence

SOURCE="GIE:AGSI+:IT"
SCOPE="Italia · aggregato GIE"
LIMIT=("Giacenza e capacità di working gas AGSI+; non capacità di erogazione. "
       "Saldo dei flussi separato dalla variazione di giacenza: non una riconciliazione fisica. "
       "Nessuna stima della durata residua, sicurezza di fornitura o pressione di rete.")
FIELDS={"stock":"TWh","capacity":"TWh","fill":"%","withdrawal":"GWh/d","injection":"GWh/d"}


def _qualification(m,day,now,unit):
    if m is None or m.value is None:return "misura_mancante"
    if m.gas_day!=day or m.unit!=unit or m.source_id!=SOURCE or m.scope!=SCOPE:return "periodo_unita_o_perimetro_diverso"
    if not isinstance(m.value,D) or not m.value.is_finite() or m.value<0:return "valore_non_valido"
    if m.status not in ("observed","historical") or m.freshness!="fresh":return "misura_non_qualificata"
    if m.coverage.expected<=0 or m.coverage.valid!=m.coverage.expected:return "copertura_incompleta"
    if m.retrieved_at is None or m.retrieved_at.utcoffset() is None or m.retrieved_at>now:return "acquisizione_non_verificata"
    if m.observed_at is not None and (m.observed_at.utcoffset() is None or m.observed_at>m.retrieved_at):
        return "pubblicazione_non_verificata"
    if gas_day_bounds(day)[1]>now:return "giorno_non_concluso"
    return None


def analyze(day,now,history):
    """Eight exact days from the existing normalized AGSI+ window, no I/O."""
    if now.utcoffset() is None:raise ValueError("Timestamp con fuso richiesto")
    rows=[];qualified={}
    with localcontext() as ctx:
        ctx.prec=28
        for offset in range(7,-1,-1):
            d=day-timedelta(days=offset)
            raw=history.get(d,{})
            values={};evidence={};issues={}
            for key,unit in FIELDS.items():
                m=raw.get(key)
                reason=_qualification(m,d,now,unit)
                evidence[key]=_evidence(m,d)
                if reason:issues[key]=reason
                values[key]=None if reason else m.value
            qualified[d]=values
            # The stock/capacity ratio is descriptive, not a physical limit.
            fill_calc=(100*values["stock"]/values["capacity"]
                       if values["stock"] is not None and values["capacity"] is not None and values["capacity"]>0 else None)
            flow=(values["withdrawal"]-values["injection"]
                  if values["withdrawal"] is not None and values["injection"] is not None else None)
            rows.append({"gas_day":str(d),"values":{k:str(v) if v is not None else None for k,v in values.items()},
                         "fill_calculated_pct":str(fill_calc) if fill_calc is not None else None,
                         "net_withdrawal_calculated_gwh_d":str(flow) if flow is not None else None,
                         "evidence":evidence,"issues":issues})
        current=qualified[day]
        def stock_delta(days):
            before=qualified[day-timedelta(days=days)]["stock"]
            return str(current["stock"]-before) if current["stock"] is not None and before is not None else None
        net_rows=rows[1:] # Seven days ending on D, not a cumulative energy integral.
        net=[D(r["net_withdrawal_calculated_gwh_d"]) for r in net_rows if r["net_withdrawal_calculated_gwh_d"] is not None]
        same_duration=len({(gas_day_bounds(day-timedelta(days=i))[1]-gas_day_bounds(day-timedelta(days=i))[0]).total_seconds() for i in range(7)})==1
        avg=str(sum(net,D(0))/D(7)) if len(net)==7 and same_duration else None
        return {"version":1,"gas_day":str(day),"as_of":now.isoformat(),"source_id":SOURCE,"scope":SCOPE,
                "rows":rows,"current":rows[-1],"stock_delta_d1_twh":stock_delta(1),
                "stock_delta_d7_twh":stock_delta(7),"stock_days_qualified":sum(v["stock"] is not None for v in qualified.values()),
                "net_mean_7d_gwh_d":avg,"net_days_qualified":len(net),"net_days_expected":7,
                "net_mean_reason":None if avg is not None else "durata_giorno_diversa" if not same_duration else "copertura_incompleta",
                "linepack":{"status":"unavailable","physical_delta_gwh":None,"opening_gwh":None,"closing_gwh":None,
                            "reason":"Misure fisiche indipendenti ai confini del giorno gas non integrate. Il linepack atteso e il residuo non sono misure fisiche."},
                "limitation":LIMIT}
