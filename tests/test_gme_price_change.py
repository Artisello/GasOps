from datetime import date,timedelta
from decimal import Decimal as D
import pytest
from gasops_app.gme_market_page import _price_change
from gasops_app.visuals import _kpi_markup

DAY=date(2026,11,25)

def row(day,price,product="IG Index"):
    return {"FlowDate":day.isoformat(),"Product":product,"Price":D(price) if price is not None else None}

@pytest.mark.parametrize("price,previous,expected,direction",[
    ("96","93.5","↑ +2,500 €/MWh (+2,67%) · D−1","up"),
    ("90","100","↓ -10,000 €/MWh (-10,00%) · D−1","down"),
    ("96","96","→ 0,000 €/MWh (0,00%) · D−1","neutral"),
    ("1","0","↑ +1,000 €/MWh · D−1","up"),
    ("-1","-2","↑ +1,000 €/MWh · D−1","up"),
])
def test_direction_amount_and_percentage(price,previous,expected,direction):
    current=row(DAY,price)
    item={"rows":[current,row(DAY-timedelta(days=1),previous)]}
    assert _price_change(item,current,"Price",DAY,"igi")== (expected,direction)

@pytest.mark.parametrize("previous",[
    [],
    [row(DAY-timedelta(days=2),"90")],
    [row(DAY-timedelta(days=1),"90","Other")],
    [row(DAY-timedelta(days=1),None)],
    [row(DAY-timedelta(days=1),"90"),row(DAY-timedelta(days=1),"91")],
])
def test_missing_or_ambiguous_previous_is_not_zero(previous):
    current=row(DAY,"96")
    assert _price_change({"rows":[current,*previous]},current,"Price",DAY,"igi")==("D−1 non disponibile","neutral")

def test_movement_is_separate_from_metadata():
    markup=_kpi_markup("IGI",D("96"),"€/MWh","25 nov 2026",3,"",("↑ +2,500 €/MWh (+2,67%) · D−1","up"))
    assert 'class="gas-price-change rose"' in markup
    assert markup.index("↑ +2,500")<markup.index("25 nov 2026")
    assert "gas-price-change" not in _kpi_markup("Old",1,"u","metadata")


@pytest.mark.parametrize("case,expected",[
    ("window","outside_window"),("day","missing_day"),("scope","scope_mismatch"),
    ("duplicate","ambiguous"),("null","missing_measure"),("invalid","invalid_measure"),
    ("valid","available"),
])
def test_previous_price_diagnostic(case,expected):
    from gasops_app.gme_briefing import previous_price
    current=row(DAY,"96")
    previous=row(DAY-timedelta(days=1),"93")
    item={"first":DAY-timedelta(days=2),"last":DAY,"rows":[current,previous]}
    if case=="window":item["first"]=DAY
    elif case=="day":item["rows"].pop()
    elif case=="scope":previous["Product"]="Other"
    elif case=="duplicate":item["rows"].append(previous.copy())
    elif case=="null":previous["Price"]=None
    elif case=="invalid":previous["Price"]=D("NaN")
    value,status=previous_price(item,current,"Price",DAY,"igi")
    assert status==expected
    assert value==(D("93") if expected=="available" else None)


def test_srg_minimum_missing_does_not_hide_other_valid_price_changes(monkeypatch):
    from gasops_app import gme_market_page as page
    from datetime import datetime,timezone
    previous={"FlowDate":str(DAY-timedelta(days=1)),"MinSaleSRGPrice":None,
              "MaxPurchaseSRGPrice":D("94"),"WeightedAveragePrice":D("90")}
    current={"FlowDate":str(DAY),"MinSaleSRGPrice":D("81.5"),
             "MaxPurchaseSRGPrice":D("95"),"WeightedAveragePrice":D("91")}
    item={"first":DAY-timedelta(days=1),"last":DAY,"rows":[previous,current],
          "acquired":datetime(2026,11,26,12,tzinfo=timezone.utc)}
    monkeypatch.setattr(page,"snapshot",lambda kind,**kwargs:item if kind=="prices" else None)
    diagnostics=[]
    cards=page._prices(DAY,include_extremes=True,diagnostics=diagnostics)
    assert len(cards)==3
    assert cards[-1][1]==D("81.5")
    assert cards[-1][-1]==("D−1 non disponibile","neutral")
    assert cards[0][-1][1]==cards[1][-1][1]=="up"
    assert diagnostics==[("Minimo vendita SRG","giorno presente, misura assente nella risposta")]
