from datetime import datetime,timezone,timedelta
from decimal import Decimal as D
import json

import pytest

from gasops_app import assistant_scenario as a
from gasops_app.finance import SecurityScenarioCase,SecurityStress,StressDatum,scenario
from gasops_app.gas_calendar import closed_gas_day,gas_day_bounds
from gasops_app.balancing_charts import security_comparison

NOW=datetime(2026,11,28,12,tzinfo=timezone.utc)
DAY=closed_gas_day(NOW)
POINT="IT-TSO-0001ITP-00093entry"


def case(missing=None):
    start,stop=gas_day_bounds(DAY)
    values={POINT:100,"lng":20,"storage":10,"production":5,"demand":120,"exports":5,"injection":0}
    return SecurityScenarioCase(gas_day=DAY,reference_time=NOW,entry_keys=(POINT,),inputs=tuple(
        StressDatum(key=k,value=v,source_id="fixture:"+k,period_from=start,period_to=stop,
                    retrieved_at=NOW-timedelta(minutes=1)) for k,v in values.items() if k!=missing))


def test_combined_aggregate_scenario_preserves_distinct_components():
    day,changes,monte=a.parse("Scenario operativo: domanda +10%; ingressi -20%; GNL -25%; freddo 5 °C; sensibilità 2%/°C; stoccaggio max 4 GWh/d; Monte Carlo",NOW)
    assert day==DAY and monte
    payload=a.calculate(case(),changes,monte)
    out=payload["configuration"]["model_output"]
    assert D(out["baseline"]["balance"])==10
    assert D(out["stress"]["supply"])==104
    assert D(out["stress"]["demand"])==D("150.2")
    assert D(out["stress"]["balance"])==D("-46.2")
    assert payload["monte_carlo"]["status"]=="available"
    assert payload["monte_carlo"]["summary"]["gross_cost_tail_eur"] is None
    assert a.calculate(case(),changes,monte)==payload
    fig=security_comparison(out,aggregate=True)
    assert list(fig.data[0].x)==[135.,125.,10.]
    assert "Flusso ingresso scelto" not in list(fig.data[0].y)


def test_missing_baseline_does_not_authorize_balance_or_probability():
    _,changes,monte=a.parse(a.EXAMPLE,NOW)
    result=a.calculate(case("production"),changes,monte)
    assert result["configuration"]["model_output"]["stress"]["balance"] is None
    assert result["monte_carlo"]["status"]=="unavailable"
    assert "probability_deficit" not in result["monte_carlo"]


def test_no_implicit_demand_or_temperature_sensitivity():
    day,changes,monte=a.parse("Scenario operativo: GNL -15%",NOW)
    assert changes.demand_pct==0 and changes.cold_sensitivity_pct_c==0 and not monte
    assert scenario(case(),changes)["demand_factor"]==1


@pytest.mark.parametrize("question",[
    "Scenario operativo: freddo 5 °C",
    "Scenario operativo: domanda +10%; domanda +20%",
    "Scenario operativo: GNL -101%",
    "Scenario operativo: importazioni -20%",
    "Scenario operativo: domanda +10%; prezzo +5 €/MWh",
    "Scenario operativo: domanda +10%; giorno gas 2026-12-01",
    "Scenario operativo: Monte Carlo",
    "Scenario operativo: domanda +300%; freddo 10 °C; sensibilità 2%/°C",
])
def test_bad_request_does_not_acquire_or_fall_back(question,monkeypatch):
    monkeypatch.setattr(a,"cached_case",lambda *args:pytest.fail("Unexpected data read"))
    report=a.scenario_report(question,None,{},NOW)
    assert report.assumptions[a.KEY]
    assert "security_scenario_evidence" not in report.assumptions


def test_no_double_shock_aggregate_and_point():
    with pytest.raises(ValueError):
        SecurityStress(border_reduction_pct=20,entry_key=POINT,entry_outage=True)


def test_report_preserves_config_and_json_without_llm(monkeypatch):
    monkeypatch.setattr(a,"cached_case",lambda *args:case())
    report=a.scenario_report(a.EXAMPLE,None,{},NOW)
    config=report.assumptions["security_scenario_evidence"]["configuration"]
    assert report.input_sha256==config["input_sha256"]
    assert config["gas_day"]==DAY.isoformat()
    assert report.source.kind.value=="SIMULATION"
    assert report.mode=="Deterministic"
    assert json.loads(report.model_dump_json())["assumptions"][a.KEY]
