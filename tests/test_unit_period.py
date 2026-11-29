from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal as D
from zoneinfo import ZoneInfo
from types import SimpleNamespace
import pytest

from gasops_app.unit_period import convert_prefix, exact_gas_day, gas_day_duration, comparable_daily_periods
from gasops_app.gas_calendar import gas_day_bounds, closed_gas_day
from gasops_app.system_status import Measure, Coverage, BalanceComponent
from gasops_app.physical_balance import diagnostics
from gasops_app.operational_reporting import project

NOW=datetime(2026,11,29,12,tzinfo=timezone.utc)
DAY=closed_gas_day(NOW)


@pytest.mark.parametrize("value,source,target,expected",[
    ("1234567.89","kWh/d","GWh/d","1.23456789"),
    ("1.25","TWh","MWh","1250000"),
    ("-0.125","GWh","MWh","-125"),
    ("0","MWh/d","GWh/d","0"),
])
def test_prefix_conversion_preserves_dimension(value,source,target,expected):
    assert convert_prefix(D(value),source,target)==D(expected)


@pytest.mark.parametrize("source,target",[
    ("GWh/d","GWh"),("GWh","GWh/d"),("Sm³","MWh"),
    ("€/MWh","MWh"),("MW","MWh"),("GWh/mese","GWh/d"),
])
def test_no_implicit_dimension_or_grain_conversion(source,target):
    with pytest.raises(ValueError):
        convert_prefix(D(1),source,target)


@pytest.mark.parametrize("day,hours",[(date(2026,3,28),23),(date(2026,10,24),25),(DAY,24)])
def test_exact_gas_day_and_duration(day,hours):
    start,stop=gas_day_bounds(day)
    assert gas_day_duration(day)==timedelta(hours=hours)
    zone=ZoneInfo("Europe/Rome")
    assert exact_gas_day(day,start.astimezone(zone),stop.astimezone(zone))
    assert not exact_gas_day(day,start+timedelta(hours=1),stop+timedelta(hours=1))
    assert not exact_gas_day(day,start.replace(tzinfo=None),stop)
    assert comparable_daily_periods("GWh/d",day,day-timedelta(days=1))==(hours==24)
    assert comparable_daily_periods("TWh",day,day-timedelta(days=1))
    assert not comparable_daily_periods("€/MWh",day,day-timedelta(days=1))


def measure(day,unit="GWh/d",value=D(100)):
    return Measure(value,unit,day,"fixture","fixture",retrieved_at=NOW-timedelta(hours=1),
                   scope="fixture",status="historical",freshness="fresh",coverage=Coverage(1,1))


@pytest.mark.parametrize("key,unit,value,reason",[
    ("imports","GWh",D(100),"wrong_unit"),
    ("imports","TWh",D(100),"wrong_unit"),
    ("imports","GWh/d",D("NaN"),"invalid_value"),
    ("imports","GWh/d",D(-1),"invalid_value"),
    ("linepack","GWh/d",D(1),"wrong_unit"),
    ("linepack","GWh",D(-1),None),
])
def test_balance_requires_component_dimension(key,unit,value,reason):
    data=diagnostics([BalanceComponent(key,key,"outflow",measure(DAY,unit,value))],DAY,now=NOW)
    assert data["components"][0]["primary_reason"]==reason
    assert data["qualified"]==int(reason is None)


def test_open_gas_day_not_qualified():
    day=DAY+timedelta(days=1)
    data=diagnostics([BalanceComponent("imports","imports","supply",measure(day))],day,now=NOW)
    assert data["components"][0]["primary_reason"]=="open_gas_day"


def status(day,m):
    missing=replace(m,value=None)
    return SimpleNamespace(gas_day=day,source_coverage=Coverage(1,9),source_status="partial",
        demand_actual=m,entry_flow_observed=missing,lng_sendout=missing,storage_level=missing,
        components=(),reconcilable=False,balance_message="Bilancio non riconciliabile",attention=(),
        event_coverage=Coverage(0,16),event_monitoring={})


@pytest.mark.parametrize("unit",["TWh","GWh","MWh/d","€/MWh","Sm³"])
def test_same_wrong_unit_cannot_make_comparable_report(unit):
    prior=DAY-timedelta(days=1)
    row=project(status(DAY,measure(DAY,unit)),status(prior,measure(prior,unit)),NOW)["indicators"][0]
    assert row["unit_value_issue"]==row["d1_unit_value_issue"]=="wrong_unit"
    assert row["delta_d1"] is None and row["d1"] is None


def test_delta_calculated_before_float_projection():
    prior=DAY-timedelta(days=1)
    row=project(status(DAY,measure(DAY,value=D("10000000000000000.1"))),
                status(prior,measure(prior,value=D("10000000000000000"))),NOW)["indicators"][0]
    assert row["delta_d1"]==0.1
