"""Reproducible aggregate, one-period scenario risk; not regulatory settlement."""
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal
from fractions import Fraction
from math import isfinite, sqrt

import numpy as np
from pydantic import BaseModel, Field

from .risk_bootstrap import JointHistory


class RiskSettings(BaseModel):
    simulations: int = Field(default=10000, ge=1000, le=100000)
    seed: int = Field(default=42, ge=0, le=2**32-1)
    demand_cv: float = Field(default=0.075, ge=0, le=1, allow_inf_nan=False)
    supply_cv: float = Field(default=0.04, ge=0, le=1, allow_inf_nan=False)
    price_sd: float = Field(default=8, ge=0, le=1000, allow_inf_nan=False)
    rho_ds: float = Field(default=-0.2, ge=-1, le=1, allow_inf_nan=False)
    rho_dp: float = Field(default=0.4, ge=-1, le=1, allow_inf_nan=False)
    shock_family: Literal["gaussian","student_t"] = "gaussian"
    student_df: int = Field(default=5, ge=3, le=30)


def tail_metrics(losses, confidence: float) -> dict:
    """Empirical VaR (inverse CDF) and ES: exact worst tail mass, including ties."""
    values = np.sort(np.asarray(losses, dtype=float))
    if values.ndim != 1 or not values.size or not np.isfinite(values).all():
        raise ValueError("Loss sample must be one-dimensional, finite and nonempty.")
    alpha = Fraction(str(confidence))
    if not 0 < alpha < 1:
        raise ValueError("Confidence must be between zero and one.")
    n = len(values)
    # Exact fractions avoid off-by-one errors at e.g. 95% of 10,000.
    rank = alpha * n
    index = (rank.numerator + rank.denominator - 1) // rank.denominator - 1
    mass = (1-alpha)*n
    whole = mass.numerator // mass.denominator
    remainder = float(mass-whole)
    total = float(values[-whole:].sum()) if whole else 0.0
    if remainder:
        total += remainder*float(values[n-whole-1])
    return {"var": float(values[index]), "cvar": total/float(mass),
            "tail_sample_mass": float(mass)}


def tail_diagnostics(losses, confidence, *, variance_supported=True):
    """Five disjoint iid Monte Carlo blocks; variability, not model uncertainty."""
    values=np.asarray(losses,dtype=float)
    full=tail_metrics(values,confidence)
    blocks=np.array_split(values,5)
    mass=min(len(b) for b in blocks)*(1-Fraction(str(confidence)))
    positive=int(np.count_nonzero(values>0))
    out={"status":"heavy_tail_variance_unverified" if not variance_supported else
                  "insufficient_tail_support" if mass<20 else
                  "rare_positive_loss_support" if positive<20 else "evaluated",
         "blocks":5,"minimum_tail_mass_per_block":float(mass),
         "positive_loss_runs":positive,
         "var_block_se":None,"cvar_block_se":None}
    if out["status"]=="evaluated":
        tails=[tail_metrics(b,confidence) for b in blocks]
        for metric in ("var","cvar"):
            out[metric+"_block_se"]=float(np.std([t[metric] for t in tails],ddof=1)/sqrt(len(blocks)))
    return {**full,"mc_diagnostics":out}


@dataclass(frozen=True)
class ForecastErrorPosterior:
    """Normal residual likelihood, reference prior p(mu, sigma²) ∝ 1/sigma²."""
    n: int
    mean: float
    sample_sd: float

    def __post_init__(self):
        if (type(self.n) is not int or self.n<20 or not isfinite(self.mean)
            or not isfinite(self.sample_sd) or self.sample_sd<=0):
            raise ValueError("Posterior residuale non identificabile.")

    @property
    def df(self):return self.n-1

    @property
    def predictive_sd(self):
        # t_(n-1) location mean, scale s*sqrt(1+1/n).
        return self.sample_sd*sqrt((1+1/self.n)*self.df/(self.df-2))


def forecast_error_posterior(projection,grain,last_period,target):
    """Use unique, matured exact one-step errors; revised labels are not vintages."""
    def adjacent(a,b):
        if grain=="daily":return b-a==timedelta(days=1)
        if grain=="monthly":return a.day==b.day==1 and (b.year-a.year)*12+b.month-a.month==1
        return False
    try:
        last=date.fromisoformat(last_period);future=date.fromisoformat(target)
    except (ValueError,TypeError):return None,0
    if not adjacent(last,future):return None,0
    seen=set();duplicates=set();rows={}
    for p in projection.backtest:
        try:
            day=date.fromisoformat(p.period);origin=date.fromisoformat(p.train_end)
            if day in seen:duplicates.add(day)
            seen.add(day)
            if day<=last and adjacent(origin,day) and all(isfinite(x) and x>=0 for x in (p.actual,p.estimate)):
                rows[day]=p.actual-p.estimate
        except (ValueError,TypeError,AttributeError):continue
    values=np.asarray([v for d,v in rows.items() if d not in duplicates],dtype=float)
    n=len(values)
    if n<20:return None,n
    sd=float(values.std(ddof=1));bias=float(values.mean())
    if not isfinite(sd) or sd<=0 or not isfinite(bias):return None,n
    return ForecastErrorPosterior(n,bias,sd),n


def quantiles(values):
    return dict(zip(("p05", "p50", "p95"), map(float, np.quantile(values, [.05,.5,.95])), strict=True))


@dataclass
class RiskSimulation:
    summary: dict
    gap: np.ndarray
    loss: np.ndarray | None


def simulate(demand_gwh: float, supply_gwh: float, price_eur_mwh: float | None,
             settings: RiskSettings | None = None, *, demand_sd: float | None = None,
             demand_sd_source: str = "Ipotesi relativa dell’operatore",
             demand_posterior: ForecastErrorPosterior | None = None,
             joint_history: JointHistory | None = None) -> RiskSimulation:
    """Correlated Gaussian or standardized Student-t shocks, clipped volumes.

    rho_ds and rho_dp are latent shock correlations. Supply-price correlation
    is implied as rho_ds*rho_dp before clipping. Student-t shares a radial shock.
    Cost proxy = unmet GWh * 1000 * max(price, 0); gross adverse expenditure,
    not signed settlement or official security-of-supply exposure.
    """
    s = settings or RiskSettings()
    demand, supply = float(demand_gwh), float(supply_gwh)
    if not all(isfinite(v) and 0 <= v <= 1e12 for v in (demand, supply)):
        raise ValueError("Domanda e offerta devono essere finite, non negative e <= 10^12 GWh.")
    price = None if price_eur_mwh is None else float(price_eur_mwh)
    if price is not None and (not isfinite(price) or abs(price) > 1e6):
        raise ValueError("Prezzo non valido.")
    if joint_history is not None and (demand_posterior is not None or demand_sd is not None):
        raise ValueError("Il bootstrap congiunto non somma altra incertezza della domanda.")
    if demand_posterior is not None and demand_sd is not None:
        raise ValueError("Non sommare due stime della stessa incertezza della domanda.")
    sd = (demand_posterior.predictive_sd if demand_posterior is not None else
          demand*s.demand_cv if demand_sd is None else float(demand_sd))
    bias=demand_posterior.mean if demand_posterior is not None else 0.
    if not isfinite(bias) or abs(bias)>1e12:raise ValueError("Bias non valido.")
    df=demand_posterior.df if demand_posterior is not None else s.student_df if s.shock_family=="student_t" else None
    if not isfinite(sd) or not 0 <= sd <= 1e12:
        raise ValueError("Deviazione standard della domanda non valida.")
    rng = np.random.default_rng(s.seed)
    history_evidence=None
    if joint_history is not None:
        # Resample entire rows, never independent marginals. Use a single
        # set of indices in both base and stress with the same seed.
        values=joint_history.values()
        chosen=rng.integers(0,len(values),size=s.simulations)
        raw_d=demand*(1+values[chosen,0])
        raw_s=supply*(1+values[chosen,1])
        price_shock=values[chosen,2]
        sd=float(demand*values[:,0].std(ddof=1))
        bias=float(demand*values[:,0].mean())
        df=None
        demand_sd_source="Errori stagionali congiunti Eurostat / ARERA"
        historical_deficit=np.maximum(demand*(1+values[:,0])-supply*(1+values[:,1]),0.)
        historical_loss=None if price is None else historical_deficit*1000*np.maximum(price+values[:,2],0.)
        def exact_reference(x):
            if x is None:return None
            return {str(level):{**tail_metrics(x,level/100),
                    "historical_tail_support":"insufficient" if len(x)*(100-level)<2000 else "descriptive",
                    "positive_history_rows":int(np.count_nonzero(x>0))}
                    for level in (95,99)}
        from .risk_evt import diagnose
        history_evidence={**joint_history.metadata(),
                          "evt_deficit":diagnose(historical_deficit,expected=joint_history.expected),
                          "evt_gross_cost":None if historical_loss is None else diagnose(historical_loss,expected=joint_history.expected),"distinct_history_rows_drawn":int(len(np.unique(chosen))),
                          "exact_empirical_deficit":exact_reference(historical_deficit),
                          "exact_empirical_gross_cost":exact_reference(historical_loss),
                          "exact_empirical_probability_deficit":float(np.mean(historical_deficit>0)),
                          "tail_limitation":"Repeated draws do not add independent historical evidence. Exact finite-history tails are descriptive only."}
    else:
        z, e_supply, e_price = rng.standard_normal((3, s.simulations))
        zs = s.rho_ds*z + sqrt(max(0, 1-s.rho_ds**2))*e_supply
        zp = s.rho_dp*z + sqrt(max(0, 1-s.rho_dp**2))*e_price
        if df is not None:
            # Shared radial scale gives a multivariate t with unit marginal SD.
            radial=np.sqrt((df-2)/rng.chisquare(df,s.simulations))
            z,zs,zp=z*radial,zs*radial,zp*radial
        raw_d = demand + bias + sd*z
        raw_s = supply + supply*s.supply_cv*zs
        price_shock=s.price_sd*zp
    d, a = np.maximum(raw_d, 0), np.maximum(raw_s, 0)
    gap = a-d
    shortage = np.maximum(-gap, 0)
    prob = float(np.mean(shortage > 0))
    # Wilson interval: simulation sampling error only, not model uncertainty.
    n = s.simulations
    w = 1.959963984540054
    den = 1+w*w/n
    center = (prob+w*w/(2*n))/den
    radius = w*sqrt(prob*(1-prob)/n+w*w/(4*n*n))/den
    loss = None if price is None else shortage*1000*np.maximum(price+price_shock, 0)
    # For shared t shocks, shortage times a stochastic price may grow
    # quadratically; df<=4 does not ensure a finite second moment.
    variance_supported=df is None or df>4 or s.price_sd==0
    tail = None if loss is None else {str(level):tail_diagnostics(loss,level/100,variance_supported=variance_supported)
                                      for level in (95,99)}
    out = {
        "kind": "SIMULATION", "horizon": "one native source period",
        "method": "joint_monthly_historical_bootstrap_v1" if joint_history is not None else
                  "correlated_gaussian_clipped_volumes_v1" if df is None else "correlated_student_t_clipped_volumes_v2",
        "historical_bootstrap":history_evidence,
        "settings": s.model_dump(mode="json"),
        "inputs": {"demand_gwh": demand, "supply_gwh": supply, "price_eur_mwh": price,
                   "demand_sd_gwh": sd, "demand_sd_source": demand_sd_source,
                   "demand_bias_gwh":bias,"shock_family":"historical_bootstrap" if joint_history is not None else "gaussian" if df is None else "student_t",
                   "student_df":df,
                   "demand_posterior":None if demand_posterior is None else
                       {"n":demand_posterior.n,"residual_mean":bias,"residual_sample_sd":demand_posterior.sample_sd,
                        "predictive_sd":sd,"df":df,"prior":"reference_normal_location_scale"},
                   "supply_price_latent_correlation": None if joint_history is not None else s.rho_ds*s.rho_dp},
        "probability_deficit": prob,
        "probability_deficit_mc_interval95": [max(0., center-radius), min(1., center+radius)],
        "expected_deficit_gwh": float(shortage.mean()),
        "conditional_deficit_gwh": float(shortage[shortage>0].mean()) if prob else None,
        "demand_gwh": quantiles(d), "supply_gwh": quantiles(a),
        "gap_gwh": quantiles(gap), "deficit_gwh": quantiles(shortage),
        "deficit_tail_gwh": {"95": tail_diagnostics(shortage,.95), "99": tail_diagnostics(shortage,.99)},
        "expected_gross_cost_eur": None if loss is None else float(loss.mean()),
        "gross_cost_tail_eur": tail,
        "clipped_demand_fraction": float(np.mean(raw_d<0)),
        "clipped_supply_fraction": float(np.mean(raw_s<0)),
        "loss_definition": "max(domanda-offerta,0) GWh × 1000 × max(prezzo EUR/MWh,0)",
        "limitations": "Ipotesi illustrative; shock non calibrati congiuntamente; un solo periodo; "
                       "nessuna valutazione ufficiale di sicurezza o regolazione economica. "
                       "Variabilità per blocchi: solo errore Monte Carlo, non incertezza del modello. "
                       "Posterior eventuale: residui storici revisionabili, ipotesi iid normale; "
                       "scala t comune a offerta/prezzo ipotetica."
    }
    if joint_history is not None:
        out["limitations"]="Bootstrap mensile contabile su dati revisionabili; shock congiunti storici, non vintage. "\
            "Valori centrali ipotetici, nessuna previsione di carenza fisica o perdita di trading. "\
            "Le estrazioni replicate non aumentano le osservazioni storiche indipendenti; code empiriche non certificate."
    return RiskSimulation(out, gap, loss)


def forecast_uncertainty(projection):
    """Use available one-step out-of-sample forecast residuals, not in-sample fit."""
    errors = np.asarray([p.actual-p.estimate for p in projection.backtest], dtype=float)
    errors = errors[np.isfinite(errors)]
    if len(errors) < 20:
        return None, len(errors)
    return float(errors.std(ddof=1)), len(errors)
