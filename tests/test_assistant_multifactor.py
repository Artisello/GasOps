from datetime import datetime,timezone
import numpy as np
import pandas as pd
import pytest
from gasops_app import assistant_query as q,assistant_sources as src
from gasops_app.assistant_multifactor import metric
from gasops_app.data_analyst import Series

NOW=datetime(2026,11,28,12,tzinfo=timezone.utc)
QUESTION="Regressione multipla dei prelievi SRG su HDD e riempimento degli stoccaggi dal 2026-09-01 al 2026-10-31"


def fixtures():
    plan=q.build_plan(QUESTION,NOW)
    dates=pd.date_range(plan["from"],plan["to"]).strftime("%Y-%m-%d")
    t=np.arange(len(dates))
    x=8+4*np.sin(t*.3)
    z=80+5*np.cos(t*.17)
    y=300+20*x-3*z
    items={}
    for (source,field),v in zip(plan["metrics"],(y,x,z)):
        m=metric(source,field)
        key=source+"|"+field
        items[key]=Series(key,m.label,m.unit,"gas_day","Italia",source,"https://example.org",
                          "Fixture","fixture",pd.Series(v,index=dates),False)
    return plan,items


def test_explicit_multifactor_plan():
    assert q.query_intent(QUESTION)
    p=q.build_plan(QUESTION,NOW)
    assert p["operation"]=="multifactor"
    assert p["metrics"]==[[src.DAILY,"demand_gwh"],[src.WEATHER,"hdd"],["AGSI+","fill_pct"]]


def test_multifactor_recovers_coefficients_and_evaluates_later_dates():
    p,items=fixtures()
    result=q.calculate(p,items,{})["multifactor"]
    assert result["status"]=="available"
    assert result["factors"][0]["coefficient"]==pytest.approx(20)
    assert result["factors"][1]["coefficient"]==pytest.approx(-3)
    assert result["train_to"]<result["test_from"]
    assert result["test_mae"]<1e-8
    assert result["test_r2"]==pytest.approx(1)


def test_missing_period_or_collinear_factors_fail_closed():
    from dataclasses import replace
    p,items=fixtures()
    a,b,c=list(items)
    missing={**items,c:replace(items[c],values=items[c].values.iloc[:-1])}
    assert q.calculate(p,missing,{})["multifactor"]["status"]=="unavailable"
    redundant={**items,c:replace(items[c],values=items[b].values*2)}
    fit=q.calculate(p,redundant,{})["multifactor"]
    assert fit["status"]=="unavailable" and "Collinearità" in fit["reason"]


@pytest.mark.parametrize("question",[
    "Regressione multipla dei prelievi SRG su HDD e riempimento degli stoccaggi negli ultimi 60 giorni",
    "Regressione multipla dei prelievi SRG su HDD e temperatura dal 2026-09-01 al 2026-10-31",
    "Regressione multipla dei prelievi SRG su industria e termoelettrico negli ultimi 60 giorni",
    "Regressione multipla dei prelievi SRG su riempimento e giacenza degli stoccaggi negli ultimi 60 giorni",
    "Regressione multipla dei consumi nazionali su CMEM,m e importazioni negli ultimi 12 mesi",
])
def test_unsupported_or_redundant_plan_does_not_acquire(question,monkeypatch):
    monkeypatch.setattr(q,"acquire",lambda *a,**k:pytest.fail("Unexpected acquisition"))
    assert q.query_intent(question)
    report=q.query_report(question,None,NOW)
    assert "assistant_query_evidence" not in report.assumptions


def test_monthly_target_uses_explicit_monthly_factors():
    p=q.build_plan("Regressione multipla dei consumi nazionali su CMEM,m e importazioni negli ultimi 36 mesi",NOW)
    assert p["metrics"]==[[src.MONTHLY,"demand_gwh"],[src.PRICE,"value"],[src.MONTHLY,"imports_gwh"]]
