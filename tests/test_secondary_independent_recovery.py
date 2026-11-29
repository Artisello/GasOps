from datetime import datetime,timedelta,timezone
from decimal import Decimal
from gasops_app import live_sources as ls,mensile,terna_power
from gasops_app.models import Provider,Kind
from gasops_app.public_data import SourceUnavailable
from gasops_app.source_health import session_health

NOW=datetime(2026,11,29,12,tzinfo=timezone.utc)

def test_arera_success_independent_of_eurostat_failure(monkeypatch):
    price=mensile.Prices({"2026-10-01":Decimal("88.35")},Provider(
        name="ARERA · CMEM,m",kind=Kind.HISTORICAL,fields=("price_eur_mwh",),
        description="fixture",retrieved_at=NOW,latest_period="2026-10-01"))
    def fail(*a,**kw):raise SourceUnavailable("fixture",code="timeout")
    monkeypatch.setattr(mensile.eurostat,"load",fail)
    monkeypatch.setattr(mensile,"load_arera",lambda *a,**kw:price)
    state={}
    assert ls.refresh(state,None,NOW,["monthly"],clock=lambda:NOW)
    rows={r["source"]:r for r in session_health(state,NOW)}
    assert rows["Eurostat · consumo"]["attempt_outcome"]=="failed"
    assert rows["ARERA · CMEM,m"]["attempt_outcome"]=="acquired"
    assert rows["ARERA · CMEM,m"]["valid"]==1
    assert not rows["ARERA · CMEM,m"]["cached"]
    assert state[mensile.MONTHLY_PRICES] is price
    assert not state.get(ls.BUNDLES)

def test_legacy_joint_failure_not_attributed_to_both():
    state={ls.STATUS:{"sources":{"monthly":{"at":NOW.isoformat(),"status":"Da aggiornare","outcome":"failed"}}}}
    rows={r["source"]:r for r in session_health(state,NOW)}
    assert rows["Eurostat · consumo"]["attempt_outcome"]=="not_recorded"
    assert rows["ARERA · CMEM,m"]["attempt_outcome"]=="not_recorded"

def test_terna_partial_refresh_keeps_prior_service_vintage():
    end=terna_power.latest_day(NOW);at=NOW-timedelta(hours=2)
    old={"acquired":at.isoformat(),"rows":[{"gas_day":(end-timedelta(days=i)).isoformat(),
           "metric":m,"gwh":12,"valid_slots":slots,"expected_slots":slots}
           for i in range(14) for m,slots in (("Thermal",24),("load",96))]}
    state={}
    terna_power.remember_previous_power(state,old,NOW)
    new={"acquired":NOW.isoformat(),"rows":[{**r,"gwh":13} for r in old["rows"] if r["metric"]=="Thermal"]}
    state["terna_power_v1"]={"power":new}
    state[terna_power.POWER_DIAGNOSTICS]={
        "Actual Generation":terna_power.service_diagnostic("Actual Generation",NOW),
        "Total Load":terna_power.service_diagnostic("Total Load",NOW,
          error=terna_power.TernaHTTPError(403,"Total Load"),outcome="failed")}
    rows={r["source"]:r for r in session_health(state,NOW)}
    load=rows["Terna · fabbisogno"]
    assert load["valid"]==14 and load["acquired"]==at.isoformat()
    assert load["attempt_http_status"]==403 and load["attempt_outcome"]=="failed"
    assert rows["Terna · generazione termica"]["acquired"]==NOW.isoformat()
    assert len(state[terna_power.PREVIOUS_POWER])==2
