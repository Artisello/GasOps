"""Shared deterministic Italian calendar and period exposure.

Only information known before the forecast origin; no realized future data.
"""
from functools import lru_cache
from datetime import timedelta
import numpy as np
from dateutil.easter import easter

FIXED_HOLIDAYS=(101,106,425,501,602,815,1101,1208,1225,1226)


@lru_cache(maxsize=64)
def _easter_days(year):
    day=easter(year)
    return day,day+timedelta(days=1)


def holidays(index):
    month_day=index.month.to_numpy()*100+index.day.to_numpy()
    movable=np.fromiter((d.date() in _easter_days(d.year) for d in index),dtype=bool,count=len(index))
    return np.isin(month_day,FIXED_HOLIDAYS)|movable


def exposure(index,daily):
    """Daily totals unchanged; monthly volume converted to a mean daily rate."""
    return np.ones(len(index)) if daily else index.days_in_month.to_numpy(dtype=float)


def seasonal_reference(train,future,daily,*,allow_older=True):
    """Exact calendar seasonal lags, optionally reuse older matching seasons.

    Missing labels are not zero and observations after the training origin
    are never consulted. Monthly seasonal levels compare daily rates.
    """
    import pandas as pd
    # Python's explicit-day timedelta avoids the pandas 2.x / NumPy
    # generic timedelta conversion path (a DeprecationWarning in CI).
    offset=timedelta(days=7) if daily else pd.DateOffset(months=12)
    if train.empty:return np.full(len(future),np.nan)
    values=[]
    origin=train.index[-1]
    first=train.index[0]
    for target in future:
        lag=target-offset
        # Repeated seasonal forecasts beyond one season use the last
        # corresponding training-calendar period, not a future actual.
        while lag>origin:lag-=offset
        guess=np.nan
        while lag>=first:
            value=train.get(lag,np.nan)
            if np.isfinite(value) and value>=0:
                guess=float(value) if daily else float(value)*target.days_in_month/lag.days_in_month
                break
            if not allow_older:break
            lag-=offset
        values.append(guess)
    return np.asarray(values,dtype=float)
