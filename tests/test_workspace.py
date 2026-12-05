from dataclasses import replace
from pathlib import Path
import pytest

from streamlit.testing.v1 import AppTest

from gasops_app import dashboard, session, workspace
from gasops_app.operations_ledger import sample_rows
from gasops_app.settlement_desk import archive_csv, merge_csv

ROOT=Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def workbench_mode(monkeypatch):
    monkeypatch.setenv("GASOPS_APP_MODE", "workbench")


def test_home_requires_no_market_or_remote_request(monkeypatch):
    import requests
    def forbidden(*args,**kwargs):
        raise AssertionError("La scrivania iniziale non deve acquisire dati.")
    monkeypatch.setattr(dashboard,"source_filters",forbidden)
    monkeypatch.setattr(requests.Session,"request",forbidden)
    monkeypatch.setattr(session,"_configuration",lambda:None)
    app=AppTest.from_file(ROOT/"app.py",default_timeout=30).run()
    assert not app.exception and app.title[0].value=="I.G.O.R. - Sistema Gas Italiano"
    assert app.radio(key="overview_workspace").value=="Nessuno"
    assert "workspace_example" not in {b.key for b in app.button}
    app.radio(key="overview_workspace").set_value("Scrivania BSO").run()
    assert not app.exception
    assert "workspace_example" not in {b.key for b in app.button}
    assert not {"workspace_open_balancing","workspace_open_settlement","workspace_open_operations"} & {b.key for b in app.button}
    assert "settlement_desk_csv_v1" not in app.session_state
    assert not any(b.key=="analysis_launch" for b in app.button)


def test_intent_opens_the_requested_scope_once_and_preserves_evidence(monkeypatch):
    evidence={"rows":sample_rows()}
    state={workspace.INTENT:"settlement_example","settlement_desk_csv_v1":evidence}
    monkeypatch.setattr(workspace.st,"session_state",state)
    workspace.apply_intent("kpi")
    assert workspace.INTENT in state
    workspace.apply_intent("balancing")
    assert workspace.INTENT not in state
    assert state["balancing_view"]=="Cockpit"
    assert state["cockpit_context"]=="SYSTEM VIEW"
    state["balancing_view"]="Stato sistema"
    workspace.apply_intent("balancing")
    assert state["balancing_view"]=="Stato sistema"
    assert state["settlement_desk_csv_v1"] is evidence


def test_home_workspace_opens_readonly_balance_without_replacing_imports(monkeypatch):
    monkeypatch.setattr(session,"_configuration",lambda:None)
    rows=sample_rows()
    imported=merge_csv(None,archive_csv([*rows,replace(rows[1],version=3,withdrawn=rows[1].withdrawn+25)]).encode())
    saved={**imported,"name":"fixture.csv"}
    app=AppTest.from_file(ROOT/"app.py",default_timeout=30)
    app.session_state["settlement_desk_csv_v1"]=saved
    app.run()
    app.radio(key="overview_workspace").set_value("Scrivania BSO").run()
    assert not any(b.key=="workspace_example" for b in app.button)
    links={e.proto.page:e.proto.page_script_hash for e in app.get("page_link")}
    app._page_hash=links["balancing"]
    app.run()
    assert not app.exception and app.session_state["balancing_view"]=="Cockpit"
    assert app.session_state["settlement_desk_csv_v1"]["sha"]==saved["sha"]
    assert not app.get("file_uploader") and not app.get("form")
    assert not app.number_input and not app.text_input


def test_navigation_uses_the_operational_scope(monkeypatch):
    captured=[]
    monkeypatch.setattr(session,"_configuration",lambda:None)
    monkeypatch.setattr(workspace.st,"switch_page",lambda page:captured.append(page.url_path))
    app=AppTest.from_string("from gasops_app.workspace import render\nrender()").run()
    app.button(key="workspace_open_operations").click().run()
    assert not app.exception and captured==["kpi"]
    assert app.session_state[workspace.INTENT]=="operations"


def test_operations_intent_opens_the_task_register(monkeypatch):
    monkeypatch.setattr(session,"_configuration",lambda:None)
    app=AppTest.from_string("from gasops_app.bso_kpi_page import page\npage()",default_timeout=30)
    app.session_state[workspace.INTENT]="operations"
    app.run()
    assert not app.exception
    assert app.radio(key="bso_view").value=="Registro operativo"
    assert app.selectbox(key="bso_register_section").value=="Scadenze"
    assert app.radio(key="bso_mode").value=="Dati importati"
    assert workspace.INTENT not in app.session_state
