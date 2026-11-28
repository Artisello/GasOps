from datetime import datetime,timezone
import pandas as pd
import pytest
from gasops_app import assistant_query as q,assistant_sources as src
from gasops_app.anomaly_detection import assess,scan
from gasops_app.data_analyst import Series
from gasops_app.assistant_charts import series_figure

NOW=datetime(2026,11,28,12,tzinfo=timezone.utc)

def test_mad_preserves_signed_direction_and_zero_dispersion():
    result=assess(30,[9,10,10,11,12,8])
    assert result["flagged"] and result["direction"]=="above" and result["score"]>3.5
    assert assess(1,[9,10,10,11,12,8])["direction"]=="below"
    assert assess(15,[10]*8)["method"]=="zero_mad_relative"
    assert assess(15,[10]*8)["flagged"]
    assert assess(1,[0]*8)["flagged"] is None
    assert assess(float("nan"),[10]*8) is None

def fixture_series(values,dates,grain="gas_day"):
    source,field=(src.DAILY,"demand_gwh") if grain=="gas_day" else (src.PRICE,"value")
    metric=q.query_metric(source,field)
    key=source+"|"+field
    return Series(key,metric.label,metric.unit,grain,"Italia",source,"https://example.org",
                  "Fixture","fixture",pd.Series(values,index=dates,dtype=float),False)

def test_same_weekday_baseline_excludes_current_and_future_values():
    p=q.build_plan("Anomalie nei prelievi SRG negli ultimi 90 giorni",NOW)
    dates=pd.date_range(p["from"],p["to"],freq="D")
    v=[100+20*d.weekday() for d in dates]
    v[-2]=400
    s=fixture_series(v,dates.strftime("%Y-%m-%d"))
    payload=q.calculate(p,{s.id:s},{})
    result=payload["anomalies"][0]
    assert result["warmup"]==42 and result["tested"]==48
    assert len(result["alerts"])==1
    alert=result["alerts"][0]
    assert alert["period"]==dates[-2].date().isoformat()
    assert alert["baseline_to"]<alert["period"] and alert["baseline_n"]==8
    assert alert["baseline"]==100+20*dates[-2].weekday()
    fig=series_figure(payload["chart_series"][0],p["grain"],alerts=result["alerts"])
    assert list(fig.data[1].y)==[400]

def test_monthly_baseline_requires_twelve_prior_months():
    p=q.build_plan("Anomalie CMEM,m negli ultimi 24 mesi",NOW)
    dates=pd.date_range(p["from"],p["to"],freq="MS").strftime("%Y-%m-%d")
    s=fixture_series([40]*23+[80],dates,"month")
    result=q.calculate(p,{s.id:s},{})["anomalies"][0]
    assert result["warmup"]==12 and result["tested"]==12
    assert len(result["alerts"])==1 and result["alerts"][0]["baseline"]==40

def test_missing_period_does_not_authorize_zero_anomalies():
    p=q.build_plan("Anomalie nei prelievi SRG negli ultimi 90 giorni",NOW)
    dates=pd.date_range(p["from"],p["to"],freq="D").strftime("%Y-%m-%d")
    s=fixture_series([100]*89,dates[:-1])
    payload=q.calculate(p,{s.id:s},{})
    assert payload["anomalies"]==[]
    assert payload["rows"][0]["reason"]

def test_zero_baseline_is_unscorable_not_zero_alerts():
    p=q.build_plan("Anomalie CMEM,m negli ultimi 24 mesi",NOW)
    dates=pd.date_range(p["from"],p["to"],freq="MS").strftime("%Y-%m-%d")
    s=fixture_series([0]*24,dates,"month")
    result=q.calculate(p,{s.id:s},{})["anomalies"][0]
    assert result["status"]=="unavailable" and result["tested"]==0 and result["unscorable"]==12

@pytest.mark.parametrize("question",[
    "Anomalie nei prelievi SRG negli ultimi 30 giorni",
    "Anomalie CMEM,m negli ultimi 12 mesi",
    "Anomalie del prezzo PSV negli ultimi 24 mesi",
])
def test_bad_anomaly_plans_do_not_acquire(question,monkeypatch):
    assert q.query_intent(question)
    monkeypatch.setattr(q,"acquire",lambda *a,**k:pytest.fail("Unexpected acquisition"))
    assert "assistant_query_evidence" not in q.query_report(question,None,NOW).assumptions
