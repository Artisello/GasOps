"""Calendar and rate consistency across the existing forecast implementations."""
from datetime import timedelta
import numpy as np
import pandas as pd
import pytest

from gasops_app.forecast_calendar import holidays, exposure, seasonal_reference
from gasops_app.forecast import _baseline, _features
from gasops_app import econometrics, bayesian, weather, operational_demand_forecast


def test_fixed_and_movable_holidays():
    index=pd.to_datetime(["2024-03-30","2024-03-31","2024-04-01","2024-04-02",
                          "2025-04-20","2025-04-21","2026-04-05","2026-04-06","2026-12-25"])
    expected=[False,True,True,False,True,True,True,True,True]
    assert holidays(index).tolist()==expected
    assert _features(index,True)[:,-1].tolist()==expected
    assert econometrics.calendar(index,True)[:,-1].tolist()==expected
    assert bayesian._calendar(index,True)[:,-2].tolist()==expected
    assert weather.features(index)[:,-1].tolist()==expected


@pytest.mark.parametrize("model",["Seasonal naive","Seasonal regression"])
def test_monthly_constant_daily_rate_survives_leap_february(model):
    index=pd.date_range("2020-01-01","2024-01-01",freq="MS")
    train=pd.Series(100.*index.days_in_month,index=index)
    future=pd.date_range("2024-02-01",periods=3,freq="MS")
    assert _baseline(train,future,False,model)==pytest.approx([2900.,3100.,3000.])
    assert exposure(future,False).tolist()==[29,31,30]


def test_daily_exact_reference_and_optional_older_season():
    index=pd.date_range("2026-11-01",periods=21,freq="D")
    train=pd.Series(np.arange(21,dtype=float)+100,index=index)
    train.iloc[-7]=np.nan
    future=pd.date_range(index[-1]+timedelta(days=1),periods=7,freq="D")
    strict=seasonal_reference(train,future,True,allow_older=False)
    relaxed=seasonal_reference(train,future,True)
    assert np.isnan(strict[0])
    assert relaxed[0]==train.iloc[-14]
    assert np.allclose(strict[1:],train.iloc[-6:])
    assert np.allclose(_baseline(train,future,True,"Seasonal naive"),relaxed)
    assert np.allclose(operational_demand_forecast._predict(train,future,operational_demand_forecast.BASELINE),strict,equal_nan=True)


def test_second_week_reference_never_uses_future_actuals():
    index=pd.date_range("2026-11-01",periods=14,freq="D")
    train=pd.Series(np.arange(14,dtype=float)+100,index=index)
    future=pd.date_range(index[-1]+timedelta(days=1),periods=14,freq="D")
    predicted=seasonal_reference(train,future,True)
    assert np.array_equal(predicted,np.tile(train.iloc[-7:].to_numpy(),2))


def test_calendar_reference_does_not_compress_missing_dates():
    index=pd.date_range("2026-11-01",periods=21,freq="D")
    train=pd.Series(np.arange(21,dtype=float)+100,index=index).drop(index[-6])
    future=pd.date_range(index[-1]+timedelta(days=1),periods=7,freq="D")
    result=seasonal_reference(train,future,True,allow_older=False)
    assert np.isnan(result[1])
    assert result[2]==116
