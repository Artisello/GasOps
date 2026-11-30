"""Bounded state-space forecasting; no imputation and no future demand inputs."""
from dataclasses import dataclass
import warnings

import numpy as np
import pandas as pd
from statsmodels.tsa.statespace.sarimax import SARIMAX
from statsmodels.tools.sm_exceptions import ConvergenceWarning
from threadpoolctl import threadpool_limits

from .forecast import BacktestPoint, Forecast, ForecastPoint, horizon_point

FIXED_HOLIDAYS = (101, 106, 425, 501, 602, 815, 1101, 1208, 1225, 1226)


def exposure(index, daily):
    return np.ones(len(index)) if daily else index.days_in_month.to_numpy(dtype=float)


def calendar(index, daily):
    # Known at the forecast origin; no measured future weather.
    if not daily:
        return None
    days = (index - pd.Timestamp("2020-01-01")).days.to_numpy()
    phase = 2*np.pi*days/365.2425
    month_day = index.month.to_numpy()*100 + index.day.to_numpy()
    return np.column_stack((np.sin(phase), np.cos(phase), np.sin(2*phase),
                           np.cos(2*phase), np.isin(month_day, FIXED_HOLIDAYS).astype(float)))


@dataclass
class State:
    fit: object
    scale: float
    daily: bool
    model: str
    order: tuple
    seasonal: tuple
    optimizer: str = "lbfgs"

    def exog(self, dates):
        return calendar(dates, self.daily) if self.model == "SARIMAX" else None

    def predict(self, dates):
        kwargs = {} if self.exog(dates) is None else {"exog": self.exog(dates)}
        pred = self.fit.get_forecast(steps=len(dates), **kwargs)
        scale = self.scale * exposure(dates, self.daily)
        mean = np.asarray(pred.predicted_mean) * scale
        interval = np.asarray(pred.conf_int(alpha=.2)) * scale[:, None]
        point = np.maximum(mean, 0)
        lower = np.maximum(np.minimum(interval[:, 0], point), 0)
        upper = np.maximum(interval[:, 1], point)
        return point, lower, upper

    def advance(self, observation):
        values = observation.to_numpy(dtype=float) / exposure(observation.index, self.daily) / self.scale
        self.fit = self.fit.extend(values, exog=self.exog(observation.index))


def fit_state(history, daily, model):
    # Daily 2-year window, monthly 10-year maximum; fit only the training prefix.
    train = history.iloc[-730 if daily else -120:]
    values = train.to_numpy(dtype=float) / exposure(train.index, daily)
    observed = values[np.isfinite(values)]
    if len(observed) < (120 if daily else 36) or np.std(observed) < 1e-10:
        return None
    scale = max(float(np.mean(np.abs(observed))), 1.0)
    season = 7 if daily else 12
    if model == "ARIMA":
        candidates = [((1, 1, 1), (0, 0, 0, 0), "n"), ((1, 1, 0), (0, 0, 0, 0), "n")]
        exog = None
    else:
        candidates = [((1, 0, 0), (1, 0, 0, season), "c"),
                      ((1, 0, 0), (0, 1, 0, season), "n")]
        exog = calendar(train.index, daily)
    attempts=[(*candidate,"lbfgs") for candidate in candidates]
    if model=="SARIMAX":
        # Retry the same likelihood on the same prefix if line search fails.
        attempts.append((*candidates[0],"powell"))
    for order, seasonal, trend, optimizer in attempts:
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", ConvergenceWarning)
                with threadpool_limits(limits=1):
                    fit = SARIMAX(values/scale, exog=exog, order=order,
                                  seasonal_order=seasonal, trend=trend,
                                  enforce_stationarity=True, enforce_invertibility=True).fit(
                                      method=optimizer,disp=False,maxiter=80)
            if fit.mle_retvals.get("converged", False) and np.isfinite(fit.params).all() and np.isfinite(fit.llf):
                return State(fit, scale, daily, model, order, seasonal, optimizer)
        except (ValueError, RuntimeError, ArithmeticError, np.linalg.LinAlgError):
            continue
    return None


def econometric_forecast(series, grain, model, *, include_horizons=False):
    result = Forecast(model=model, interval_kind="model_based")
    if series.dropna().empty:
        return result
    daily = grain == "daily"
    freq, horizon, holdout = ("D", 14, 56) if daily else ("MS", 6, 30)
    series = series.asfreq(freq)
    cutoff = max(1, len(series)-holdout)
    # Final fit uses the whole series. Its success is not a historical
    # eligibility criterion for the opt-in retrospective trace.
    try:
        final = fit_state(series, daily, model)
        if final is None:
            result.details = "Storico insufficiente, serie costante o stima non convergente."
        else:
            future = pd.date_range(series.index[-1], freq=freq, periods=horizon+1)[1:]
            estimates, lower, upper = final.predict(future)
            if not np.isfinite(np.concatenate((estimates, lower, upper))).all():
                raise ValueError("Nonfinite forecast")
            result.points = [ForecastPoint(period=day.date().isoformat(), estimate=float(m),
                                           lower_80=float(lo), upper_80=float(hi))
                             for day,m,lo,hi in zip(future, estimates, lower, upper, strict=True)]
            result.details = f"Ordine finale {final.order}, stagionale {final.seasonal}; massima verosimiglianza; fascia predittiva condizionata ai parametri stimati."
    except (ValueError, RuntimeError, ArithmeticError, np.linalg.LinAlgError):
        result.details = "Previsione non disponibile: errore numerico."
    if not result.points and not include_horizons:
        return result
    if include_horizons:
        result.horizon_diagnostics={"final_forecast_available":bool(result.points),
                                    "historical_status":"not_started","failed_origin":None}
    # Fixed coefficients fitted once before holdout; update Kalman state one step at a time.
    state = fit_state(series.iloc[:cutoff], daily, model)
    if state is None:
        result.details += " Backtest non disponibile: stima iniziale non convergente o storico breve."
        if include_horizons:result.horizon_diagnostics["historical_status"]="initial_fit_unavailable"
        return result
    result.details += f" Backtest: parametri fissi {state.order}/{state.seasonal} stimati con {state.optimizer}, stato aggiornato dopo ogni osservazione."
    covered = []
    if include_horizons:result.horizon_diagnostics["historical_status"]="completed"
    try:
        for i in range(cutoff, len(series)):
            stage="predict"
            obs = series.iloc[i:i+1]
            targets=series.iloc[i:i+horizon] if include_horizons else obs
            mean, low, high = state.predict(targets.index)
            if include_horizons:
                for step in ((1,3,7,14) if daily else (1,2,3,6)):
                    if step>len(targets):continue
                    point=horizon_point(series.index[i-1],targets.index[step-1],step,
                        targets.iloc[step-1],mean[step-1],low[step-1],high[step-1])
                    if point is not None:result.horizon_backtest.append(point)
            actual = float(obs.iloc[0])
            if np.isfinite([actual, mean[0], low[0], high[0]]).all():
                result.backtest.append(BacktestPoint(period=obs.index[0].date().isoformat(),
                    train_end=series.index[i-1].date().isoformat(), actual=actual, estimate=float(mean[0])))
                covered.append(bool(low[0] <= actual <= high[0]))
            stage="advance"
            state.advance(obs)
    except (ValueError, RuntimeError, ArithmeticError, np.linalg.LinAlgError):
        result.details += " Backtest interrotto: errore numerico."
        if include_horizons:
            # Keep completed historical origins; future numerical failure cannot
            # retroactively delete a previously recorded forecast.
            result.horizon_diagnostics.update(historical_status="interrupted",
                failed_origin=series.index[i-1].date().isoformat(),failure_stage=stage)
            # If prediction failed mid-origin, discard that incomplete origin.
            # A subsequent state-update failure cannot delete an issued forecast.
            if stage=="predict":
                failed=result.horizon_diagnostics["failed_origin"]
                result.horizon_backtest=[p for p in result.horizon_backtest if p.train_end<failed]
            # One-step score/legacy selection retains all-or-nothing behavior.
        result.backtest.clear()
        covered.clear()
    if result.backtest:
        errors = np.array([p.actual-p.estimate for p in result.backtest])
        result.mae = float(np.abs(errors).mean())
        result.rmse = float(np.sqrt(np.square(errors).mean()))
        result.interval_coverage = float(np.mean(covered))
        result.coverage_samples = len(covered)
    return result
