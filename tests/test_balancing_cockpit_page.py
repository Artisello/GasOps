"""Consultation-only route, with retained backend evidence and no file workflows."""
from datetime import date,datetime,timezone
from pathlib import Path

import pytest
import requests
from streamlit.testing.v1 import AppTest

from gasops_app import balancing_cockpit_page as page,session
from gasops_app.operations_ledger import sample_rows
from gasops_app.settlement_desk import merge_csv,archive_csv

ROOT=Path(__file__).resolve().parents[1]
NOW=datetime(2026,11,23,12,tzinfo=timezone.utc)
SCRIPT="from gasops_app.workbench import balancing\nbalancing()"


@pytest.fixture
def offline(monkeypatch,tmp_path):
    monkeypatch.setenv("GASOPS_STATE_DIR",str(tmp_path))
    monkeypatch.setattr(page,"utc_now",lambda:NOW)
    monkeypatch.setattr(session,"_configuration",lambda:None)
    def forbidden(*a,**kw):raise AssertionError("No fetch in the cockpit")
    monkeypatch.setattr(requests,"get",forbidden)
    monkeypatch.setattr(requests.Session,"request",forbidden)


def imported():
    return {**merge_csv(None,archive_csv(sample_rows()).encode(),acquired=NOW),
            "authorized":True,"origin":"user_upload","name":"synthetic-test-upload.csv"}


def test_default_public_view_is_gas_day_first_and_not_an_official_balance(offline):
    app=AppTest.from_string(SCRIPT,default_timeout=30).run()
    assert not app.exception
    assert app.session_state["balancing_view"]=="Cockpit"
    assert app.session_state["cockpit_context"]=="SYSTEM VIEW"
    assert app.date_input(key="cockpit_day_system").value==date(2026,11,20)
    assert any("Non calcolabile" in c.value and "Nessun saldo ufficiale" in c.value for c in app.caption)
    assert any("Settlement" in e.proto.body and "Non disponibile" in e.proto.body for e in app.get("html"))
    assert len(app.get("plotly_chart"))==1
    assert not app.get("file_uploader")
    table=app.dataframe[0].value
    assert "Flusso fisico" in table and table["Flusso fisico"].notna().sum()==11


def test_day_filter_updates_reconciliation_provenance_and_audit_together(offline):
    app=AppTest.from_string(SCRIPT,default_timeout=30).run()
    initial=app.dataframe[0].value.copy()
    app.date_input(key="cockpit_day_system").set_value(date(2026,11,18)).run()
    assert not app.exception and not initial.equals(app.dataframe[0].value)
    app.radio(key="cockpit_readout").set_value("Pubblicazioni").run()
    assert not app.exception and not app.get("plotly_chart")
    assert set(app.dataframe[0].value.gas_day)=={date(2026,11,18)}
    app.date_input(key="cockpit_day_system").set_value(date(2026,11,21)).run()
    assert any("Nessuna pubblicazione" in c.value for c in app.caption)
    app.radio(key="cockpit_readout").set_value("Riconciliazione").run()
    assert not app.exception and app.dataframe[0].value["Flusso fisico"].isna().all()
    assert not app.get("plotly_chart") and not app.get("download_button")


@pytest.mark.parametrize("authorized",[False,True])
def test_previous_shipper_state_does_not_open_actions_or_mix_portfolio_with_system(offline,authorized):
    saved=imported();saved["authorized"]=authorized
    app=AppTest.from_string(SCRIPT,default_timeout=30)
    for key,value in {"settlement_desk_csv_v1":saved,"cockpit_context":"PORTFOLIO / SHIPPER VIEW",
                      "daily_desk_demo":True,"daily_desk_data_mode":"Esempio guidato"}.items():
        app.session_state[key]=value
    app.run()
    assert not app.exception and app.session_state["cockpit_context"]=="SYSTEM VIEW"
    assert app.session_state["settlement_desk_csv_v1"]["sha"]==saved["sha"]
    assert "Flusso fisico" in app.dataframe[0].value
    assert not app.number_input and not app.text_input and not app.get("file_uploader")
    assert not any(b.key in ("cockpit_import","cockpit_settlement") for b in app.button)


@pytest.mark.parametrize("mode",["demo","workbench"])
def test_real_readonly_route_opens_the_same_map_point(offline,monkeypatch,mode):
    monkeypatch.setenv("GASOPS_APP_MODE",mode)
    app=AppTest.from_file(ROOT/"app.py",default_timeout=30)
    app.session_state["balancing_view"]="Cockpit"
    # Existing intent routes to the same page before native navigation.
    app.session_state["bso_workspace_intent"]="balancing"
    app.run()
    links={e.proto.page:e.proto.page_script_hash for e in app.get("page_link")}
    app._page_hash=links["balancing"]
    app.run()
    assert not app.exception and app.session_state["balancing_view"]=="Cockpit"
    point=app.selectbox(key="cockpit_point").value
    app.button(key="cockpit_map").click().run()
    assert not app.exception and app.selectbox(key="operational_platform").value=="MAP"
    assert app.session_state["net_direction"]==("exit" if point.endswith("exit") else "entry")


def test_cockpit_displays_structural_type_and_separate_directions(offline):
    app=AppTest.from_string(SCRIPT,default_timeout=30).run()
    assert not app.exception
    table=app.dataframe[0].value
    gries=table.loc[table.Punto=="Passo Gries"]
    assert set(gries.Tipologia)=={"↔ Bidirezionale"}
    assert set(gries["Direzione dati"])=={"↘ Ingresso","↗ Uscita"}
    assert set(table.loc[table.Punto=="Bizzarone","Tipologia"])=={"↗ Solo uscita"}
    app.selectbox(key="cockpit_point").set_value("IT-TSO-0001ITP-00136entry").run()
    assert not app.exception
    assert any("igor-flow-pair" in e.proto.body and "↘ Ingresso" in e.proto.body and "↗ Uscita" in e.proto.body for e in app.get("html"))
    app.selectbox(key="cockpit_point").set_value("IT-TSO-0001ITP-00136exit").run()
    assert not app.exception
    assert any("↔ Bidirezionale" in e.proto.body and "↗ Uscita" in e.proto.body for e in app.get("html"))


def test_optional_delta_columns_preserve_reconciliation_without_file_operations(offline):
    app=AppTest.from_string(SCRIPT,default_timeout=30).run()
    initial=app.dataframe[0].value.copy()
    assert not app.toggle(key="cockpit_show_deltas").value
    app.toggle(key="cockpit_show_deltas").set_value(True).run()
    assert not app.exception and app.toggle(key="cockpit_show_deltas").value
    assert initial.equals(app.dataframe[0].value)
    assert len(app.get("plotly_chart"))==1 and not app.get("download_button")


@pytest.mark.parametrize("view",["Cockpit","Controllo giornaliero","Stato sistema","Sbilanciamento del partecipante","Scenario di mercato"])
def test_all_legacy_route_states_remain_consultation_only(offline,monkeypatch,view):
    from gasops_app import workbench,operational_sources_page
    def forbidden(*a,**kw):raise AssertionError("Operational/import form reached")
    monkeypatch.setattr(workbench,"_settlement_panel",forbidden)
    monkeypatch.setattr(workbench,"_scenario_panel",forbidden)
    monkeypatch.setattr(operational_sources_page,"_jarvis_panel",forbidden)
    app=AppTest.from_string(SCRIPT,default_timeout=30)
    app.session_state["balancing_view"]=view
    app.run()
    for readout in ("Riconciliazione","Pubblicazioni","Eventi","Fonti"):
        app.radio(key="cockpit_readout").set_value(readout).run()
        assert not app.exception
        assert not app.get("file_uploader") and not app.get("download_button")
        assert not app.number_input and not app.text_input
        assert not any("Confermo" in c.label for c in app.checkbox)
        assert not app.get("form")
    assert app.session_state["balancing_view"]=="Cockpit"


def test_gme_readout_is_automatic_and_has_no_manual_valuation_or_upload(offline,monkeypatch):
    from gasops_app import gme_market as g,gme_market_page as gp
    calls=[]
    monkeypatch.setattr(g,"api_configured",lambda:True)
    monkeypatch.setattr(gp,"_automatic_sources",lambda windows:calls.extend(windows))
    monkeypatch.setattr(gp,"snapshot",lambda *a,**kw:None)
    app=AppTest.from_string(SCRIPT,default_timeout=30).run()
    app.radio(key="cockpit_readout").set_value("Prezzi e interventi GME").run()
    assert not app.exception and calls
    assert calls[-1][-1]==app.date_input(key="cockpit_day_system").value
    assert len(app.date_input)==1 and not app.get("file_uploader") and not app.get("download_button")
    assert not app.number_input and not app.text_input and not app.checkbox and not app.get("form")
    assert not any(s.key=="cockpit_point" for s in app.selectbox)


def test_missing_points_remain_selectable_and_selection_survives_source_views(offline):
    network,_,snapshots=page.assets()
    data=page.collect(network,snapshots,{},NOW)
    rows=page.m.public_reconciliation(network,data,date(2026,11,20))
    missing=next(r["point_direction"] for r in rows if not r["available"])
    app=AppTest.from_string(SCRIPT,default_timeout=30).run()
    assert len(app.selectbox(key="cockpit_point").options)==len(rows)
    app.selectbox(key="cockpit_point").set_value(missing).run()
    assert not app.exception and not app.get("plotly_chart")
    assert any("Nessuna quantità pubblicata" in c.value for c in app.caption)
    app.radio(key="cockpit_readout").set_value("Fonti").run()
    assert not app.exception and not any(s.key=="cockpit_point" for s in app.selectbox)
    app.radio(key="cockpit_readout").set_value("Riconciliazione").run()
    assert not app.exception and app.selectbox(key="cockpit_point").value==missing


def test_exact_d1_and_provenance_remain_available_after_date_rerun(offline):
    app=AppTest.from_string(SCRIPT,default_timeout=30).run()
    app.date_input(key="cockpit_day_system").set_value(date(2026,11,19)).run()
    assert not app.exception
    assert any("Δ flusso · D−1" in e.proto.body or "GWh/d · D−1" in e.proto.body for e in app.get("html"))
    evidence=app.dataframe[1].value
    assert "Flusso fisico · D−1" in set(evidence.Indicatore)
    assert {"Fonte","ID fonte","Pubblicato","Acquisito","Dal","Al"}<=set(evidence)
    assert set(evidence.Unità)=={"GWh/d"}


def test_previous_gme_readout_recovers_if_configuration_becomes_unavailable(offline,monkeypatch):
    from gasops_app import gme_market
    monkeypatch.setattr(gme_market,"api_configured",lambda:False)
    app=AppTest.from_string(SCRIPT,default_timeout=30)
    app.session_state["cockpit_readout"]="Prezzi e interventi GME"
    app.run()
    assert not app.exception and app.radio(key="cockpit_readout").value=="Riconciliazione"
