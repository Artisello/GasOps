from datetime import date,datetime,timezone,timedelta
from decimal import Decimal
from dataclasses import replace
import pytest
from gasops_app.system_status import Measure,Coverage,BalanceComponent
from gasops_app.physical_balance import diagnostics,concise_diagnosis

DAY=date(2026,11,27)
NOW=datetime(2026,11,29,4,tzinfo=timezone.utc)

def component(key="imports",**kwargs):
    data=dict(value=Decimal("0"),unit="GWh/d",gas_day=DAY,source_id="ENTSOG:fixture",source="fixture",
              retrieved_at=NOW,status="observed",freshness="fresh",coverage=Coverage(6,6))
    data.update(kwargs)
    return BalanceComponent(key,key,"supply",Measure(**data))

@pytest.mark.parametrize("changes,reason",[
    ({"value":None},"no_value"),
    ({"gas_day":DAY-timedelta(days=1)},"wrong_gas_day"),
    ({"status":"estimated"},"estimated"),
    ({"coverage":Coverage(2,6)},"coverage_incomplete"),
    ({"coverage":Coverage(0,0)},"coverage_undefined"),
    ({"freshness":"stale"},"stale"),
    ({"freshness":"stale","warnings":("Aggiornamento non riuscito",)},"refresh_failed"),
    ({"freshness":"partial","warnings":("Pubblicazione provvisoria o stato non confermato",)},"publication_unconfirmed"),
    ({"freshness":"partial","warnings":("Valore da verificare",)},"source_review"),
    ({"value":None,"warnings":("Pubblicazioni giornaliere in conflitto",)},"conflicting_publications"),
])
def test_specific_reason_never_qualifies(changes,reason):
    data=diagnostics([component(**changes)],DAY)
    row=data["components"][0]
    assert data["qualified"]==0 and row["primary_reason"]==reason
    assert row["next_check"] and row["diagnosis"]
    assert sum(data["primary_reason_counts"].values())==1

def test_missing_authorized_sources_distinct_from_recoverable_gaps():
    production=component("production",value=None,source_id="MASE:daily")
    linepack=component("linepack",value=None,source_id="SNAM:physical-linepack")
    partial=component("exports",coverage=Coverage(2,6),freshness="partial",warnings=("Pubblicazione provvisoria",))
    data=diagnostics([component(),production,linepack,partial],DAY)
    assert (data["available"],data["qualified"],data["review"],data["missing"])==(2,1,1,2)
    assert data["components"][0]["reason_codes"]==[]  # observed zero qualifies
    assert data["components"][1]["primary_reason"]=="authorized_daily_source_missing"
    assert data["components"][2]["primary_reason"]=="physical_boundary_stocks_missing"
    assert data["components"][3]["reason_codes"]==["coverage_incomplete","publication_unconfirmed"]
    assert sum(data["primary_reason_counts"].values())==3
    assert concise_diagnosis(data)=="Qualificazione: 1 presenti ma da verificare · 2 mancanti."
    assert concise_diagnosis({"qualified":1}) is None
