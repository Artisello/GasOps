from datetime import datetime, timezone

import pandas as pd
import pytest

from gasops_app import assistant_query as q, assistant_sources as src
from gasops_app.data_analyst import Series

NOW=datetime(2026,11,28,12,tzinfo=timezone.utc)


def test_relative_month_query_selects_national_imports_only():
    question="Come sono cambiate le importazioni di gas negli ultimi 12 mesi?"
    assert q.query_intent(question)
    p=q.build_plan(question,NOW)
    assert p=={"operation":"change","grain":"month","from":"2025-11-01","to":"2026-10-01",
               "metrics":[[src.MONTHLY,"imports_gwh"]]}


def test_range_query_selects_daily_srg():
    question="Media dei prelievi SRG dal 2026-11-01 al 2026-11-20"
    assert q.query_intent(question)
    p=q.build_plan(question,NOW)
    assert p["metrics"]==[[src.DAILY,"demand_gwh"]]
    assert p["from"]=="2026-11-01" and p["to"]=="2026-11-20"


@pytest.mark.parametrize("question",[
    "Media dei consumi nazionali negli ultimi 30 giorni",
    "Totale delle scorte negli ultimi 30 giorni",
    "Media del prezzo PSV negli ultimi 12 mesi",
    "Media e totale dei prelievi SRG negli ultimi 30 giorni",
    "Media del prezzo dell'elettricità negli ultimi 12 mesi",
    "Media delle importazioni in Germania negli ultimi 12 mesi",
    "Media dei prelievi SRG negli ultimi 91 giorni",
    "Media del CMEM,m negli ultimi 30 giorni",
    "Media delle importazioni da settembre 2026 a novembre 2026",
])
def test_unsupported_query_fails_closed(question):
    assert q.query_intent(question)
    with pytest.raises(ValueError):
        q.build_plan(question,NOW)


@pytest.mark.parametrize("question",[
    "Prezzo medio dell'elettricità ottobre 2026",
    "/scorte",
    "Previsione della domanda di gas nei prossimi 30 giorni",
    "Confronta le importazioni di ottobre 2026 e settembre 2026",
])
def test_other_paths_not_intercepted(question):
    assert not q.query_intent(question)


def item(source,field,dates,values,grain="month"):
    m=next(m for m in src.METRIC_CATALOG[source] if m.field==field)
    key=source+"|"+field
    return key,Series(key,m.label,m.unit,grain,"Italia",source,"https://example.org",
                     "Fixture","fixture",pd.Series(values,index=dates,dtype=float),False)


def test_sum_requires_full_window_and_uses_energy_unit():
    p=q.build_plan("Totale delle importazioni negli ultimi 3 mesi",NOW)
    k,s=item(src.MONTHLY,"imports_gwh",["2026-08-01","2026-09-01","2026-10-01"],[12,18,30])
    row=q.calculate(p,{k:s},{})["rows"][0]
    assert row["value"]==60 and row["unit"]=="GWh" and row["n"]==3
    k,s=item(src.MONTHLY,"imports_gwh",["2026-08-01","2026-10-01"],[12,30])
    row=q.calculate(p,{k:s},{})["rows"][0]
    assert row["value"] is None and row["n"]==2 and row["expected"]==3


def test_storage_ratio_change_is_percentage_points():
    p=q.build_plan("Variazione del riempimento degli stoccaggi negli ultimi 3 giorni",NOW)
    k,s=item("AGSI+","fill_pct",["2026-11-25","2026-11-26","2026-11-27"],[80,82,85],"gas_day")
    row=q.calculate(p,{k:s},{})["rows"][0]
    assert row["value"]==5 and row["unit"]=="p.p." and row["change_pct"] is None


def test_correlation_uses_exact_pair_of_metrics_and_complete_dates():
    p=q.build_plan("Correlazione tra prelievi SRG e riempimento degli stoccaggi negli ultimi 30 giorni",NOW)
    assert p["metrics"]==[["AGSI+","fill_pct"],[src.DAILY,"demand_gwh"]]
    dates=pd.date_range(p["from"],p["to"]).strftime("%Y-%m-%d")
    a,x=item("AGSI+","fill_pct",dates,range(30),"gas_day")
    b,y=item(src.DAILY,"demand_gwh",dates,range(0,60,2),"gas_day")
    result=q.calculate(p,{a:x,b:y},{})
    assert result["correlations"][0]["pearson"]==pytest.approx(1)
    assert result["correlations"][0]["n"]==30
    b,y=item(src.DAILY,"demand_gwh",dates[:-1],range(29),"gas_day")
    assert not q.calculate(p,{a:x,b:y},{})["correlations"]


def test_bad_plan_never_acquires(monkeypatch):
    monkeypatch.setattr(q,"acquire",lambda *a,**k:pytest.fail("Unexpected data acquisition"))
    report=q.query_report("Totale delle scorte negli ultimi 30 giorni",None,NOW)
    assert report.assumptions["assistant_data_query"] is True
    assert "assistant_query_evidence" not in report.assumptions
    assert report.mode=="Deterministic"


def test_report_keeps_serializable_local_evidence(monkeypatch):
    dates=["2026-08-01","2026-09-01","2026-10-01"]
    k,s=item(src.MONTHLY,"imports_gwh",dates,[10,20,30])
    monkeypatch.setattr(q,"acquire",lambda *a,**k:({s.id:s},{}))
    report=q.query_report("Media delle importazioni negli ultimi 3 mesi",None,NOW)
    assert report.mode=="Deterministic"
    assert report.assumptions["assistant_query_evidence"]["rows"][0]["value"]==20
    assert report.input_sha256 and not report.ai_usage
    report.model_dump_json()


def test_chart_intent_and_complete_series():
    question="Grafico CMEM,m degli ultimi 3 mesi"
    assert q.query_intent(question)
    p=q.build_plan(question,NOW)
    assert p["operation"]=="series"
    k,s=item(src.PRICE,"value",["2026-08-01","2026-09-01","2026-10-01"],[30,40,50])
    result=q.calculate(p,{k:s},{})
    assert result["rows"][0]["value"] is None
    assert result["chart_series"][0]["unit"]=="€/MWh"
    assert [v["value"] for v in result["chart_series"][0]["points"]]==[30,40,50]
    from gasops_app.assistant_charts import series_figure
    fig=series_figure(result["chart_series"][0],"month")
    assert list(fig.data[0].y)==[30,40,50]


def test_chart_rejects_missing_dates_and_wrong_unit():
    from dataclasses import replace
    p=q.build_plan("Grafico CMEM,m degli ultimi 3 mesi",NOW)
    k,s=item(src.PRICE,"value",["2026-08-01","2026-10-01"],[30,50])
    assert not q.calculate(p,{k:s},{ }).get("chart_series")
    k,s=item(src.PRICE,"value",["2026-08-01","2026-09-01","2026-10-01"],[30,40,50])
    assert not q.calculate(p,{k:replace(s,unit="GWh")},{}).get("chart_series")


def test_chart_correlation_uses_aligned_observations_and_separate_units():
    from gasops_app.assistant_charts import correlation_figure
    p=q.build_plan("Correlazione tra prelievi SRG e riempimento degli stoccaggi negli ultimi 30 giorni",NOW)
    dates=pd.date_range(p["from"],p["to"]).strftime("%Y-%m-%d")
    a,x=item("AGSI+","fill_pct",dates,range(30),"gas_day")
    b,y=item(src.DAILY,"demand_gwh",dates,range(0,60,2),"gas_day")
    payload=q.calculate(p,{a:x,b:y},{})
    fig=correlation_figure(payload)
    assert fig is not None
    assert list(fig.data[0].x)==list(range(30))
    assert list(fig.data[0].y)==list(range(0,60,2))
    assert "%" in fig.layout.xaxis.title.text
    assert "GWh" in fig.layout.yaxis.title.text
    payload["chart_series"][0]["points"].pop()
    assert correlation_figure(payload) is None


def test_comparison_chart_only_uses_two_observed_values():
    from gasops_app.assistant_charts import comparison_figure
    row={"before":12,"after":-3,"before_day":"2026-08-01","after_day":"2026-10-01","unit":"GWh/mese"}
    fig=comparison_figure(row,monthly=True)
    assert list(fig.data[0].x)==["2026-08","2026-10"]
    assert list(fig.data[0].y)==[12,-3]
    assert comparison_figure({**row,"after":None},monthly=True) is None


def test_chart_request_does_not_convert_price_to_gas():
    assert q.query_intent("Grafico del prezzo PSV degli ultimi 12 mesi")
    with pytest.raises(ValueError):
        q.build_plan("Grafico del prezzo PSV degli ultimi 12 mesi",NOW)
