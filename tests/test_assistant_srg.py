from datetime import datetime,timezone
from contextlib import nullcontext
from types import SimpleNamespace
import pytest

from gasops_app import assistant_srg as s
from gasops_app import assistant_sources,session
from gasops_app.models import Kind
from gasops_app.reports import markdown

NOW=datetime(2026,12,1,20,tzinfo=timezone.utc)

def fixture():
    return {"available":True,"model":"weekly_naive","model_training_first":"2026-11-24",
        "model_training_last":"2026-11-30","model_training_days":7,"observed_days":90,
        "provisional_inputs":61,"source_acquired":NOW.isoformat(),"source_fingerprint":"fixture",
        "last_observed":"2026-11-30","refresh_failed":False,
        "points":[{"day":f"2026-12-0{i}","estimate":1000+i,"period_state":"forecast"} for i in range(1,8)],
        "risk":{"available":True,"simulations":10000,"calibration_paths":48,"nonoverlapping_paths":7,
            "conditioning":{"method":"seasonal_calendar"},"p80_total_gwh":[6500,8000],
            "tails":{str(i):{"available":False,"var":None,"cvar":None} for i in (90,95,99)},
            "backtest":{"windows":0,"interval80_coverage":None,"interval_status":"insufficient_evaluation_support"}}}

@pytest.mark.parametrize("question",[s.QUESTION,"Previsione fabbisogno gas SRG","Monte Carlo SRG","VaR e CVaR SRG","Forecast SRG"])
def test_scoped_intent(question):
    assert s.intent(question)

@pytest.mark.parametrize("question",["Previsione mensile domanda nazionale","VaR monetario SRG","Scenario operativo: domanda +10%; Monte Carlo SRG","Previsione SRG 2026-12-01","Previsione SRG prossimi 30 giorni","Previsione SRG e prezzi PSV","Monte Carlo"])
def test_other_intents_unchanged(question):
    assert not s.intent(question)

def test_command_uses_shared_report_and_no_model_call(monkeypatch):
    data=fixture()
    from gasops_app import operational_demand_forecast_page as page
    monkeypatch.setattr(page,"current_report",lambda store,now:data)
    monkeypatch.setattr(session,"database",lambda:object())
    monkeypatch.setattr(session,"utc_now",lambda:NOW)
    monkeypatch.setattr(session,"st",SimpleNamespace(session_state={},spinner=lambda *a,**kw:nullcontext()))
    monkeypatch.setattr(session,"automatic_selection",lambda *a,**kw:pytest.fail("Unexpected alternative acquisition"))
    # Even with a configured remote model, no inference method may run.
    monkeypatch.setattr(session,"assistant_reasoner",lambda:object())
    run=session.launch(None,"/previsioni",ai_policy="automatic")
    assert run.assumptions[s.KEY]==data
    assert run.assumptions[s.DIRECT] and run.mode=="Deterministic" and not run.ai_usage
    assert run.source.kind==Kind.FORECAST and run.source.retrieved_at==NOW
    assert run.input_sha256==data["source_fingerprint"]
    assert session.st.session_state["last_run"] is run
    assert all(f"VaR/CVaR {i}%: non disponibili" in run.summary for i in (90,95,99))
    assert "7.028,0 GWh" in run.summary
    assert "non consumi nazionali" in run.summary

def test_missing_forecast_never_invents_zero(monkeypatch):
    monkeypatch.setattr(s,"capture",lambda *a:{"available":False,"reason":"Storico insufficiente"})
    run=s.report(s.QUESTION,None,NOW)
    assert "Storico insufficiente" in run.summary and "0 GWh" not in run.summary
    assert not run.assumptions[s.KEY]["available"]

def test_full_report_annex_is_local_and_exported(monkeypatch):
    data=fixture()
    monkeypatch.setattr(s,"capture",lambda *a:data)
    run=s.report(s.QUESTION,None,NOW)
    run.assumptions.pop(s.DIRECT)
    run.summary="Bollettino nazionale mensile"
    md=markdown(run,{})
    assert "Bollettino nazionale mensile" in md
    assert "Previsione giornaliera SRG e rischio domanda · calcolo locale" in md
    assert "VaR/CVaR 99%: non disponibili" in md
    assert "Interpretazione AI" not in md

def test_available_tail_and_closed_day_labels():
    data=fixture()
    data["points"][0]["period_state"]="closed_unobserved"
    data["risk"]["tails"]["90"]={"available":True,"var":123,"cvar":150}
    summary="\n".join(s.lines(data))
    assert "Stima giorno chiuso senza osservazione" in summary
    assert "VaR 90%: 123,0 GWh; CVaR 90%: 150,0 GWh · esplorativi" in summary
    assert "VaR/CVaR 95%: non disponibili" in summary

def test_command_expansion_preserves_explicit_arguments():
    assert assistant_sources.expand_command("/previsioni")== (s.QUESTION,None)
    question,_=assistant_sources.expand_command("/previsioni 2026-12-05")
    assert not s.intent(question)


def test_assistant_discloses_insufficient_disjoint_and_replay_support():
    data=fixture()
    data["risk"]["tails"]["90"]={"available":True,"var":123,"cvar":150,
        "required_nonoverlapping_paths":50,"additional_nonoverlapping_paths":43}
    data["risk"]["backtest"]["tails"]={"99":{"windows":0,"required_evaluation_windows":500,
        "additional_evaluation_windows":500}}
    summary="\n".join(s.lines(data))
    assert "Supporto 90%: 7/50 settimane non sovrapposte" in summary
    assert "43 settimane aggiuntive minime; supporto insufficiente" in summary
    assert "Replay VaR/CVaR 99%: 0/500 settimane valutabili" in summary


def test_local_report_distinguishes_downside_and_monte_carlo_precision():
    data=fixture()
    data["risk"].update(downside_tails={"90":{"available":True,"var":12.,"cvar":18.}},
        monte_carlo_diagnostics={"mean_total_error_gwh":-.5})
    data["risk"]["backtest"]["horizon_diagnostics"]=[
        {"horizon":i,"n":20,"coverage":.9 if i<7 else .6} for i in range(1,8)]
    text="\n".join(s.lines(data,compact=True))
    assert "Domanda sotto previsione · VaR 90%: 12,0 GWh; CVaR 90%: 18,0 GWh" in text
    assert "Errore Monte Carlo sulla media: -0,5 GWh" in text
    assert "più estrazioni non aggiungono osservazioni storiche" in text
    assert "D+7 · 60,0%" in text


def test_small_horizon_replay_does_not_claim_a_worst_calibrated_horizon():
    data=fixture()
    data["risk"]["backtest"]["horizon_diagnostics"]=[{"horizon":7,"n":2,"coverage":0.}]
    assert "Copertura giornaliera minima" not in "\n".join(s.lines(data))
