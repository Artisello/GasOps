from datetime import date,datetime,timedelta,timezone
from decimal import Decimal
import pytest
from gasops_app import terna_power as p
from gasops_app.terna_quantity_review import compare

NOW=datetime(2026,11,30,12,tzinfo=timezone.utc)
DAY=date(2026,11,27)

def fixture(first=DAY,factor=Decimal("0.25"),unit="MW"):
    last=first+timedelta(days=1)
    rows=[]
    ref=["interval_start,metric,value,unit"]
    for day in (first,last):
        slots=max(p.expected_slot_counts(day,"Thermal"))
        for metric in p.SOURCES:
            rows.append({"gas_day":str(day),"metric":metric,"gwh":Decimal("2")*slots,
                         "valid_slots":slots,"expected_slots":slots})
            energy=Decimal("2")*factor
            value=energy*(4000 if unit=="MW" else 1000 if unit=="MWh" else 1)
            for i in range(slots):
                stamp=p._start(day)+timedelta(minutes=15*i)
                ref.append(f"{stamp.isoformat()},{metric},{value},{unit}")
    return {"rows":rows,"acquired":NOW.isoformat()},("\n".join(ref)+"\n").encode(),first,last

@pytest.mark.parametrize("factor,unit",[(Decimal("0.25"),"MW"),(Decimal("1"),"GWh"),(Decimal("0.25"),"MWh")])
def test_distinguishes_quantity_basis(factor,unit):
    item,raw,first,last=fixture(factor=factor,unit=unit)
    before=[dict(r) for r in item["rows"]]
    result=compare(item,raw,first,last,NOW)
    assert result["conclusion"]=="compatible_"+str(factor)
    assert len(result["rows"])==10 and result["reference_intervals"]==960
    assert not result["factor_applied"] and not result["operational_certification"]
    assert item["rows"]==before and not any(p.quantity_usable(r) for r in before)

@pytest.mark.parametrize("day,expected",[(date(2026,3,28),940),(date(2026,10,24),980)])
def test_dst_grid(day,expected):
    item,raw,first,last=fixture(first=day)
    assert compare(item,raw,first,last,NOW)["reference_intervals"]==expected

@pytest.mark.parametrize("defect",["missing","duplicate","naive","wrong_unit","incomplete_api","future","wrong_scope"])
def test_rejects_bad_reference_or_api(defect):
    item,raw,first,last=fixture()
    lines=raw.splitlines()
    if defect=="missing":raw=b"\n".join(lines[:-1])
    elif defect=="duplicate":raw+=lines[1]+b"\n"
    elif defect=="naive":raw=raw.replace(b"+00:00",b"")
    elif defect=="wrong_unit":raw=raw.replace(b",MW",b",kW")
    elif defect=="incomplete_api":item["rows"][0]["valid_slots"]-=1
    elif defect=="future":item["acquired"]=(NOW+timedelta(seconds=1)).isoformat()
    elif defect=="wrong_scope":raw=raw.replace(b",Thermal,",b",Self-consumption,")
    with pytest.raises(ValueError):compare(item,raw,first,last,NOW)

def test_neither_factor_matches():
    item,raw,first,last=fixture(factor=Decimal("0.5"))
    assert compare(item,raw,first,last,NOW)["conclusion"]=="inconclusive"


def test_reference_comparison_uses_original_sum_after_integration():
    item,raw,first,last=fixture()
    for r in item["rows"]:
        r["gwh"]*=Decimal("0.25")
        r["quantity_basis"]=p.GENERATION_BASIS_V1
    assert compare(item,raw,first,last,NOW)["conclusion"]=="compatible_0.25"
