"""Conservative normalized energy units; never infer a quantity from a rate.

Provider-specific adapters establish meaning and interval. Prefix conversion
alone does not turn a daily rate into an energy total, or volume into energy.
"""
from datetime import datetime, timezone
from decimal import Decimal, localcontext

from .gas_calendar import gas_day_bounds

_PREFIX = {"kWh": 0, "MWh": 3, "GWh": 6, "TWh": 9}
REPORT_UNITS = {"demand": "GWh/d", "entry": "GWh/d", "lng": "GWh/d", "storage": "TWh"}
BALANCE_UNITS = {key: "GWh/d" for key in
                 ("imports", "lng", "withdrawal", "production", "conventional",
                  "power", "exports", "injection")}
BALANCE_UNITS["linepack"] = "GWh"


def convert_prefix(value, source, target):
    """Only decimal SI prefixes within the same energy or daily-rate family."""
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValueError("Quantità decimale finita richiesta")
    def split(unit):
        rate = unit.endswith("/d")
        base = unit[:-2] if rate else unit
        if base not in _PREFIX:
            raise ValueError("Unità energetica non supportata")
        return _PREFIX[base], rate
    a, ar = split(source)
    b, br = split(target)
    if ar != br:
        raise ValueError("Energia e portata non intercambiabili")
    with localcontext() as ctx:
        ctx.prec = max(28, len(value.as_tuple().digits)+abs(a-b)+1)
        factor = Decimal(10**abs(a-b))
        return value * factor if a>=b else value / factor


def gas_day_duration(day):
    start, stop = gas_day_bounds(day)
    return stop - start


def exact_gas_day(day, start, stop):
    """Use absolute instants, not dates or 24-hour assumptions."""
    if not all(isinstance(t, datetime) and t.utcoffset() is not None for t in (start, stop)):
        return False
    return (start.astimezone(timezone.utc), stop.astimezone(timezone.utc)) == gas_day_bounds(day)


def comparable_daily_periods(unit, day, prior):
    """Only normalized report units, no cross-DST daily rate comparison."""
    if unit == "GWh/d":
        return gas_day_duration(day) == gas_day_duration(prior)
    return unit == "TWh"


def amount_issue(value, unit, expected, *, signed=False):
    if expected is None or unit != expected:
        return "wrong_unit"
    if not isinstance(value, Decimal) or not value.is_finite() or (not signed and value<0):
        return "invalid_value"
    return None
