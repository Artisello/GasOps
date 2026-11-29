"""Strict public-data winter sensitivity matrix, not a physical network model."""
from decimal import Decimal as D,localcontext
from datetime import timedelta
from .finance import SecurityStress,scenario,SECURITY_COMPONENTS
from .gas_calendar import gas_day_bounds
from .italian_network import (security_scenario_case,validated_observations,merge_observations,
                              applicable_observations)
from .entsog_publication import classify

LIMIT=("Sensibilità ipotetiche su aggregati pubblici e ingressi mappati. "
       "Non probabilità, deficit nazionale, capacità erogabile o previsione meteo. "
       "Il contributo incrementale non è il saldo di rete; nessuna risposta del linepack o redispatch.")
PRESETS=(
    ("cold","Freddo: −5 °C",dict(demand_pct=0,cold_deviation_c=5,cold_sensitivity_pct_c=2),0),
    ("imports","Ingressi mappati: −20%",dict(demand_pct=0,border_reduction_pct=20),0),
    ("lng","Send-out GNL: −25%",dict(demand_pct=0,lng_reduction_pct=25),0),
    ("combined","Combinato invernale",dict(demand_pct=0,cold_deviation_c=5,cold_sensitivity_pct_c=2,
                                            border_reduction_pct=15,lng_reduction_pct=20),20),
)


def qualified_case(network,snapshots,status,now,*,failures=(),ttl_hours=12):
    """Filter the existing scenario adapter without changing exploratory mode."""
    day=status.gas_day
    start,stop=gas_day_bounds(day)
    snapshots=tuple(s for s in snapshots if s.acquired<=now)
    case=security_scenario_case(network,snapshots,status,now,demand_basis="OBSERVED")
    observations=validated_observations(network,merge_observations(snapshots),now,nonnegative=True)
    by_key={c.id:c.measure for c in status.components}
    measures={"demand":status.demand_actual,"lng":status.lng_sendout,
              "storage":by_key.get("withdrawal"),"production":by_key.get("production"),
              "exports":by_key.get("exports"),"injection":by_key.get("injection")}
    usable=[];reasons={}
    for i in case.inputs:
        if i.key not in (*case.entry_keys,*SECURITY_COMPONENTS):continue
        reason=None
        if stop>now:reason="giorno_non_concluso"
        elif i.classification not in ("OBSERVED","MODEL OUTPUT") or i.value is None or not i.complete:
            reason="base_non_osservata_o_incompleta"
        elif i.response_partial or i.unit!="GWh/d" or i.retrieved_at is None or i.retrieved_at>now:
            reason="qualita_non_verificata"
        elif i.key in case.entry_keys:
            copies=[s for s in snapshots if s.point_direction==i.key and s.first<=day<=s.last]
            latest=[s for s in copies if s.acquired==max(x.acquired for x in copies)] if copies else []
            rows=applicable_observations(observations,i.key,day,"Physical Flow")
            if i.key in failures or not latest or any(s.partial or getattr(s,"failed",False) for s in latest):
                reason="copia_non_qualificata"
            elif not rows or any(classify(o.indicator,o.publication_status)!="confirmed"
                                or o.quality_status!="valid" or now-o.retrieved_at>timedelta(hours=ttl_hours)
                                for o in rows):
                reason="flusso_non_confermato_o_non_recente"
        else:
            m=measures[i.key]
            if (m is None or m.status not in ("observed","historical") or m.freshness!="fresh"
                or m.gas_day!=day or m.coverage.expected<=0 or m.coverage.valid!=m.coverage.expected):
                reason="aggregato_non_qualificato"
            elif ((i.key in ("storage","injection") and "agsi" in failures)
                  or (i.key=="lng" and "alsi" in failures)
                  or (i.key=="demand" and "srg" in failures)):
                reason="aggiornamento_fallito"
        if reason:reasons[i.key]=reason
        else:usable.append(i)
    for k in (*case.entry_keys,*SECURITY_COMPONENTS):
        if k not in {i.key for i in usable}:reasons.setdefault(k,"misura_mancante")
    return case.model_copy(update={"inputs":tuple(usable)}),reasons


def matrix(case,*,reasons=None):
    """Reuse the availability arithmetic; expose only comparable shock deltas."""
    if case.mode!="PUBLIC" or any(i.classification not in ("OBSERVED","MODEL OUTPUT") for i in case.inputs):
        raise ValueError("Serve una base pubblica osservata senza ipotesi sostitutive")
    # Defence in depth for callers other than the public-data adapter.
    # A missing or unsuitable input remains missing; do not silently reuse
    # exploratory stale/partial observations accepted by the manual engine.
    start,stop=gas_day_bounds(case.gas_day)
    excluded=dict(reasons or {})
    accepted=[]
    for i in case.inputs:
        if (i.key not in (*case.entry_keys,*SECURITY_COMPONENTS)
            or i.value is None or not i.complete or i.response_partial
            or i.quality not in ("valid","fresh","observed","historical")
            or i.unit!="GWh/d" or (i.period_from,i.period_to)!=(start,stop)
            or stop>case.reference_time or i.retrieved_at is None
            or i.retrieved_at>case.reference_time
            or i.observed_at is not None and i.observed_at>i.retrieved_at):
            excluded.setdefault(i.key,"base_non_qualificata")
        else:accepted.append(i)
    for k in (*case.entry_keys,*SECURITY_COMPONENTS):
        if k not in {i.key for i in accepted}:excluded.setdefault(k,"misura_mancante")
    case=case.model_copy(update={"inputs":tuple(accepted)})
    with localcontext() as ctx:
        ctx.prec=28
        base=scenario(case,SecurityStress(demand_pct=0))
        values=base["components"]["baseline"]
        rows=[]
        for key,label,settings,storage_pct in PRESETS:
            params=dict(settings)
            if storage_pct and values["storage"] is not None:
                params["storage_withdrawal_limit"]=values["storage"]*(1-D(storage_pct)/100)
            changes=SecurityStress(**params)
            result=scenario(case,changes)
            target=result["components"]["stress"]
            groups={}
            if changes.cold_deviation_c or changes.demand_pct:groups["domanda"]=("demand",)
            if changes.border_reduction_pct:groups["ingressi"]=case.entry_keys
            if changes.lng_reduction_pct:groups["gnl"]=("lng",)
            if storage_pct:groups["stoccaggi"]=("storage",)
            contributions=[]
            for group,keys in groups.items():
                missing=[k for k in keys if values[k] is None or target[k] is None]
                deltas=[(target[k]-values[k] if k=="demand" else values[k]-target[k])
                        for k in keys if k not in missing]
                contributions.append({"group":group,"expected":len(keys),"valid":len(deltas),
                                      "missing":missing,"known_contribution":sum(deltas,D(0)) if deltas else None,
                                      "contribution":sum(deltas,D(0)) if not missing else None})
            observed=[r["known_contribution"] for r in contributions if r["known_contribution"] is not None]
            complete=all(r["contribution"] is not None for r in contributions)
            rows.append({"id":key,"label":label,"assumptions":changes.model_dump(mode="json"),
                         "storage_reduction_pct":storage_pct,"contributions":contributions,
                         "known_increment":sum(observed,D(0)) if observed else None,
                         "increment":sum(observed,D(0)) if complete else None,
                         "affected_valid":sum(r["valid"] for r in contributions),
                         "affected_expected":sum(r["expected"] for r in contributions),
                         "status":"complete_affected_scope" if complete else "partial" if observed else "unavailable",
                         "baseline_balance":result["baseline"]["balance"],"scenario_balance":result["stress"]["balance"],
                         "additional_storage_requirement":result["stress"]["additional_storage_requirement"]})
        return {"version":1,"gas_day":str(case.gas_day),"as_of":case.reference_time.isoformat(),
                "classification":"MODEL OUTPUT","unit":"GWh/d","rows":rows,"coverage":base["coverage"],
                "inputs":case.model_dump(mode="json"),"excluded":excluded,"limitation":LIMIT,
                "national_balance_certified":False}
