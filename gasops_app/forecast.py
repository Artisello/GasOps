"""Previsioni a calendario e confronto cronologico su osservazioni comuni."""

from dataclasses import dataclass
from typing import Literal

import numpy as np
import pandas as pd
from pydantic import BaseModel, Field
from .forecast_calendar import holidays, exposure, seasonal_reference

BAYESIAN = "Bayesian seasonal"
AUTOREGRESSIVE = "Ridge autoregressive"
AUTOMATIC = "Automatic"
ModelName = Literal["Bayesian seasonal", "Seasonal regression", "Seasonal naive", "ARIMA", "SARIMAX", "Ridge autoregressive"]
ModelChoice = Literal["Automatic", "Bayesian seasonal", "Seasonal regression", "Seasonal naive", "ARIMA", "SARIMAX", "Ridge autoregressive"]
MODELS: tuple[ModelName, ...] = (BAYESIAN, "Seasonal regression", "Seasonal naive", "ARIMA", "SARIMAX", AUTOREGRESSIVE)
MODEL_CHOICES: tuple[ModelChoice, ...] = (AUTOMATIC, *MODELS)

_ENGINE_FILES=("forecast.py","forecast_calendar.py","predictive.py","predictive_validation.py",
               "bayesian.py","econometrics.py","agents.py","quality.py","data.py","models.py")


def engine_revision(*,files=None,root=None):
    """Version derived calculations by local numerical/validation source content."""
    from hashlib import sha256
    from pathlib import Path
    root=Path(__file__).parent if root is None else Path(root)
    digest=sha256()
    for name in _ENGINE_FILES if files is None else files:
        digest.update(name.encode("utf-8"));digest.update(b"\0")
        digest.update(sha256((root/name).read_bytes()).digest())
    return digest.hexdigest()


class ForecastPoint(BaseModel):
    period: str
    estimate: float
    lower_80: float | None = None
    upper_80: float | None = None
    interval_samples: int = 0


class BacktestPoint(BaseModel):
    period: str
    train_end: str
    actual: float
    estimate: float


class HorizonBacktestPoint(BacktestPoint):
    horizon: int
    lower_80: float | None = None
    upper_80: float | None = None


def horizon_point(train_end,period,horizon,actual,estimate,low=None,high=None):
    if not all(np.isfinite(v) and v>=0 for v in (actual,estimate)):
        return None
    if low is None or high is None or not all(np.isfinite(v) for v in (low,high)) or not 0<=low<=estimate<=high:
        low=high=None
    return HorizonBacktestPoint(train_end=train_end.date().isoformat(),
        period=period.date().isoformat(),horizon=horizon,actual=float(actual),estimate=float(estimate),
        lower_80=float(low) if low is not None else None,upper_80=float(high) if high is not None else None)


class Forecast(BaseModel):
    model: ModelName
    points: list[ForecastPoint] = Field(default_factory=list)
    backtest: list[BacktestPoint] = Field(default_factory=list)
    horizon_backtest: list[HorizonBacktestPoint] = Field(default_factory=list)
    horizon_diagnostics: dict = Field(default_factory=dict)
    mae: float | None = None
    rmse: float | None = None
    interval_kind: Literal["posterior", "empirical", "model_based"] = "empirical"
    interval_coverage: float | None = None
    coverage_samples: int = 0
    details: str | None = None
    selection_validation: dict = Field(default_factory=dict)


@dataclass(frozen=True)
class Score:
    mae: float
    rmse: float
    periods: int
    wape: float | None = None
    bias: float | None = None


def compare(projections: dict[ModelName, Forecast]) -> dict[ModelName, Score]:
    """Measure one-period errors on exactly the same observed dates."""
    from .predictive_validation import common_rows
    rows,common=common_rows(projections)
    errors={model:{d:p.actual-p.estimate for d,p in values.items()} for model,values in rows.items()}
    if len(common) < 12:
        return {}
    scores = {}
    actual_by_period = next(iter(rows.values()))
    denominator = sum(abs(actual_by_period[day].actual) for day in common)
    for model, series in errors.items():
        residuals = np.array([series[day] for day in common])
        scores[model] = Score(float(np.abs(residuals).mean()), float(np.sqrt(np.square(residuals).mean())), len(common), float(100*np.abs(residuals).sum()/denominator) if denominator else None,
                              float(-residuals.mean()))
    return scores


def choose(projections: dict[ModelName, Forecast], scores: dict[ModelName, Score], choice: ModelChoice) -> Forecast:
    if choice != AUTOMATIC and projections[choice].points:
        return projections[choice]
    from .predictive_validation import guarded_select, BASELINE
    selected,validation=guarded_select(projections)
    if selected is None:
        selected=BASELINE if BASELINE in projections and projections[BASELINE].points else next((m for m in MODELS if m in projections and projections[m].points),BAYESIAN)
        validation["fallback"]=selected
    return projections[selected].model_copy(update={"selection_validation":validation})


def _features(dates: pd.DatetimeIndex, daily: bool) -> np.ndarray:
    days = (dates - pd.Timestamp("2020-01-01")).days.to_numpy()
    angle = 2 * np.pi * days / 365.2425
    seasonal = [np.sin(angle), np.cos(angle), np.sin(2 * angle), np.cos(2 * angle)]
    columns = [days / 365.2425, *seasonal]
    if daily:
        columns.extend((dates.dayofweek == day).astype(float) for day in range(6))
        columns.append(holidays(dates).astype(float))
    return np.column_stack(columns)


def _baseline(train: pd.Series, future: pd.DatetimeIndex, daily: bool, model: ModelName) -> np.ndarray:
    if model == "Seasonal naive":
        if len(train) < (7 if daily else 12):
            return np.full(len(future), np.nan)
        return seasonal_reference(train,future,daily)
    usable = train.dropna()
    if len(usable) < (120 if daily else 24):
        return np.full(len(future), np.nan)
    from sklearn.linear_model import Ridge
    fitted = Ridge(alpha=2.0).fit(_features(usable.index, daily), usable.to_numpy()/exposure(usable.index,daily))
    return fitted.predict(_features(future, daily)).clip(min=0)*exposure(future,daily)


def direct_ridge_path(train,dates,*,daily=True,input_periods=7,minimum_paths=120):
    """Shared SRG/market direct Ridge; every fitted target ends by the origin.

    Exact calendar blocks, training-only scaling, no recursive future actuals.
    Monthly totals are fitted as daily rates and restored to target exposure.
    """
    from .predictive import ridge_model
    output=len(dates)
    missing=np.full(output,np.nan)
    period="days" if daily else "periods"
    evidence={"training_paths":0,"minimum_paths":minimum_paths,
              "training_first":None,"training_last":None,"training_"+period:0,
              "input_"+period:input_periods,"output_"+period:output,
              "publication_vintages_verified":False}
    freq="D" if daily else "MS"
    if (output<1 or len(train)<input_periods+output
            or not train.index.equals(pd.date_range(train.index[0],periods=len(train),freq=freq))
            or not dates.equals(pd.date_range(train.index[-1],periods=output+1,freq=freq)[1:])):
        return missing,evidence
    values=train.to_numpy(dtype=float)/exposure(train.index,daily)
    width=input_periods+output
    blocks=np.lib.stride_tricks.sliding_window_view(values,width)
    valid=np.isfinite(blocks).all(axis=1)&(blocks>=0).all(axis=1)
    target_dates=train.index[input_periods:len(train)-output+1]
    features=np.column_stack((blocks[:,:input_periods],_features(target_dates,daily)))
    if daily:
        holiday_blocks=np.lib.stride_tricks.sliding_window_view(holidays(train.index),output)[input_periods:]
        features=np.column_stack((features,holiday_blocks))
    used=np.zeros(len(train),dtype=bool)
    for offset in range(width):used[offset:offset+len(valid)]|=valid
    recent=values[-input_periods:]
    recent_ok=bool(np.isfinite(recent).all() and (recent>=0).all())
    if recent_ok:used[-input_periods:]=True
    evidence.update(training_paths=int(valid.sum()),
                    training_first=train.index[used][0].date().isoformat() if used.any() else None,
                    training_last=train.index[used][-1].date().isoformat() if used.any() else None)
    evidence["training_"+period]=int(used.sum())
    if valid.sum()<minimum_paths or not recent_ok:return missing,evidence
    point=np.column_stack((recent[None,:],_features(dates[:1],daily)))
    if daily:point=np.column_stack((point,holidays(dates)[None,:]))
    try:
        model=ridge_model()
        model.fit(features[valid],blocks[valid,input_periods:])
        estimate=np.asarray(model.predict(point)[0],dtype=float)*exposure(dates,daily)
    except (ValueError,RuntimeError,ArithmeticError,np.linalg.LinAlgError):
        return missing,evidence
    return (np.maximum(0,estimate) if np.isfinite(estimate).all() else missing),evidence


def _predict(
    train: pd.Series, dates: pd.DatetimeIndex, daily: bool, model: ModelName
) -> tuple[np.ndarray, np.ndarray | None, np.ndarray | None]:
    if model == AUTOREGRESSIVE:
        # Always fit the complete deployed path, even when only its first
        # outcomes have matured in a historical replay.
        freq,horizon,window=("D",14,730) if daily else ("MS",6,120)
        targets=pd.date_range(train.index[-1],periods=horizon+1,freq=freq)[1:]
        if not dates.equals(targets[:len(dates)]):return np.full(len(dates),np.nan),None,None
        path,_=direct_ridge_path(train.iloc[-window:],targets,daily=daily,
            input_periods=7 if daily else 12,minimum_paths=120 if daily else 24)
        return path[:len(dates)],None,None
    if model == BAYESIAN:
        from . import bayesian
        paths = bayesian.predict(train, dates, daily)
        return paths if paths is not None else (np.full(len(dates), np.nan), None, None)
    return _baseline(train, dates, daily, model), None, None


def forecast(series: pd.Series, grain: str, model: ModelName, *, include_horizons=False) -> Forecast:
    if model in ("ARIMA", "SARIMAX"):
        from .econometrics import econometric_forecast
        return econometric_forecast(series, grain, model, include_horizons=True) if include_horizons else econometric_forecast(series, grain, model)
    result = Forecast(model=model, interval_kind="posterior" if model == BAYESIAN else "empirical")
    if series.dropna().empty:
        return result
    daily = grain == "daily"
    freq, horizon, holdout = ("D", 14, 56) if daily else ("MS", 6, 30)
    series = series.asfreq(freq)
    future = pd.date_range(series.index[-1], freq=freq, periods=horizon + 1)[1:]
    if include_horizons:
        result.horizon_diagnostics={"historical_status":"completed","failed_origins":[]}
    try:
        fitted, lower_fit, upper_fit = _predict(series, future, daily, model)
    except (ValueError, RuntimeError, ArithmeticError, np.linalg.LinAlgError):
        if not include_horizons:raise
        fitted, lower_fit, upper_fit = np.full(len(future),np.nan), None, None
        result.details="Previsione finale non disponibile: errore numerico."
    if include_horizons:
        result.horizon_diagnostics["final_forecast_available"]=bool(np.isfinite(fitted).any())
    errors: list[list[float]] = [[] for _ in range(horizon)]
    covered = []
    for cutoff in range(max(1, len(series) - holdout), len(series)):
        actuals = series.iloc[cutoff:cutoff + horizon]
        train = series.iloc[:cutoff]
        try:
            estimates, low, high = _predict(train, actuals.index, daily, model)
        except (ValueError, RuntimeError, ArithmeticError, np.linalg.LinAlgError):
            if not include_horizons:raise
            result.horizon_diagnostics["historical_status"]="partial"
            result.horizon_diagnostics["failed_origins"].append(train.index[-1].date().isoformat())
            continue
        for step, (actual, estimate) in enumerate(zip(actuals.to_numpy(), estimates, strict=True)):
            if not (np.isfinite(actual) and np.isfinite(estimate)):
                continue
            if include_horizons and step+1 in ((1,3,7,14) if daily else (1,2,3,6)):
                point=horizon_point(train.index[-1],actuals.index[step],step+1,actual,estimate,
                                    low[step] if low is not None else None,high[step] if high is not None else None)
                if point is not None:result.horizon_backtest.append(point)
            if step == 0:
                result.backtest.append(BacktestPoint(
                    period=actuals.index[step].date().isoformat(),
                    train_end=train.index[-1].date().isoformat(),
                    actual=float(actual), estimate=float(estimate),
                ))
                if low is not None:
                    covered.append(low[step] <= actual <= high[step])
            errors[step].append(float(actual - estimate))
    if errors[0]:
        residuals = np.asarray(errors[0])
        result.mae = float(np.mean(np.abs(residuals)))
        result.rmse = float(np.sqrt(np.mean(np.square(residuals))))
    if covered:
        result.interval_coverage = float(np.mean(covered))
        result.coverage_samples = len(covered)

    for i, (day, estimate) in enumerate(zip(future, fitted, strict=True)):
        if not np.isfinite(estimate):
            continue
        sample_size = len(errors[i])
        lower, upper = None, None
        if lower_fit is not None:
            lower, upper = float(lower_fit[i]), float(upper_fit[i])
        elif sample_size >= 20:
            qlow, qhigh = np.quantile(errors[i], [0.10, 0.90])
            lower = max(0.0, min(float(estimate), float(estimate + qlow)))
            upper = max(float(estimate), float(estimate + qhigh))
        result.points.append(ForecastPoint(
            period=day.date().isoformat(), estimate=float(estimate),
            lower_80=lower, upper_80=upper, interval_samples=sample_size,
        ))
    return result
