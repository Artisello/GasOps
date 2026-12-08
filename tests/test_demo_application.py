import ast
from pathlib import Path

import requests
from streamlit.testing.v1 import AppTest

from gasops_app.system_status_page import ARCHIVE_KEY
from gasops_app import demo_application,session
from gasops_app.llm import LLMConfig
from gasops_app.risk_page import RISK_WORKSPACE_KEY
from gasops_app.operations_ledger import sample_rows

ROOT=Path(__file__).resolve().parents[1]
PATHS=("","market","security-of-supply","balancing","ledger","risk","regulatory","operations","kpi","connections")


def test_common_cache_startup_runs_on_home_and_other_routes(monkeypatch,tmp_path):
    from gasops_app import operational_acquisition as acquisition,operational_sources,public_data
    monkeypatch.setenv("GASOPS_STATE_DIR",str(tmp_path))
    monkeypatch.setattr(acquisition,"network_allowed",lambda:True)
    monkeypatch.setattr(acquisition,"schedule",lambda *a,**kw:None)
    monkeypatch.setattr(operational_sources,"gie_key",lambda *a:"fixture")
    calls=[]
    monkeypatch.setattr(acquisition,"start_background",lambda store,**kw:calls.append(store.path))
    def forbid(*a,**kw):raise AssertionError("Unexpected provider call")
    monkeypatch.setattr(requests,"get",forbid)
    app=AppTest.from_file(ROOT/"app.py",default_timeout=30)
    app.session_state[ARCHIVE_KEY]=True
    with public_data.cached_only():
        app.run()
        assert not app.exception
        links={x.proto.page:x.proto.page_script_hash for x in app.get("page_link")}
        for path in ("security-of-supply","balancing"):
            app._page_hash=links[path]
            app.run()
            assert not app.exception
    assert len(calls)==3 and set(calls)=={tmp_path/"state.sqlite3"}


def test_home_has_no_standalone_demo_route(monkeypatch):
    monkeypatch.delenv("GASOPS_APP_MODE",raising=False)
    app=AppTest.from_file(ROOT/"app.py",default_timeout=30)
    app.session_state[ARCHIVE_KEY]=True
    app.run()
    assert not app.exception
    assert app.title[0].value=="I.G.O.R. - Sistema Gas Italiano"
    assert {link.proto.page for link in app.get("page_link")}==set(PATHS)
    assert not any(b.key and b.key.startswith("demo_example_") for b in app.button)
    assert {chart.key for chart in app.get("plotly_chart")}=={"net_overview_entsog_history"}


def test_home_does_not_call_a_cached_callback_from_the_previous_release(monkeypatch):
    def stale_home():
        raise ImportError("cannot import name 'home' from 'gasops_app.presentation'")
    monkeypatch.setattr(demo_application,"home",stale_home,raising=False)
    monkeypatch.delenv("GASOPS_APP_MODE",raising=False)
    app=AppTest.from_file(ROOT/"app.py",default_timeout=30).run()
    assert not app.exception
    assert app.title[0].value=="I.G.O.R. - Sistema Gas Italiano"
    assert len(app.get("page_link"))==10


def test_ready_assistant_respects_local_mode_and_does_not_regenerate_after_clear(monkeypatch):
    monkeypatch.setattr(session,"_configuration",lambda:LLMConfig("fixture-model","https://api.example.com/v1","fixture"))
    def forbidden(*args,**kwargs):raise AssertionError("Local mode must not activate a model")
    monkeypatch.setattr(session,"CompatibleReasoner",forbidden)
    app=AppTest.from_string("from gasops_app.demo_application import prepare\nprepare('operations')",default_timeout=30)
    app.session_state["execution_mode"]="Deterministic"
    app.run()
    assert not app.exception
    assert app.session_state["execution_mode"]=="Deterministic"
    assert app.session_state["assistant_view"]=="Assistente operativo"
    assert app.session_state["assistant_history_v1"]==[]
    app.session_state["assistant_history_v1"]=[]
    app.run()
    assert not app.exception and app.session_state["assistant_history_v1"]==[]


def test_every_feature_route_is_reachable_offline_and_preserves_imports(monkeypatch,tmp_path):
    monkeypatch.delenv("GASOPS_APP_MODE",raising=False)
    monkeypatch.setenv("GASOPS_STATE_DIR",str(tmp_path))
    monkeypatch.setattr(session,"_configuration",lambda:None)
    monkeypatch.setattr("gasops_app.operational_sources_page.configured_key",lambda:None)
    monkeypatch.setattr("gasops_app.terna_power.credentials",lambda *a:(None,None))
    monkeypatch.setattr("gasops_app.document_page._archive_config",lambda:None)
    def forbid(*a,**k):raise AssertionError("Unexpected provider call while exploring ready cases")
    monkeypatch.setattr(requests.Session,"request",forbid)
    monkeypatch.setattr(requests,"request",forbid)
    rows=sample_rows()
    saved={"sha":"existing-evidence","rows":rows,"name":"session.csv"}
    app=AppTest.from_file(ROOT/"app.py",default_timeout=60)
    app.session_state["settlement_desk_csv_v1"]=saved
    app.session_state["selected_source"]=session.ARCHIVE  # Explicit offline test source, not production default.
    app.run()
    assert not app.exception
    links={x.proto.page:x.proto.page_script_hash for x in app.get("page_link")}
    assert set(links)==set(PATHS)
    assert "sidebar_state" not in app.session_state
    for path in ("balancing","operations","security-of-supply","risk","ledger","regulatory","kpi","connections","market",""):
        # Streamlit AppTest.switch_page only supports file pages; these are callable
        # pages. Use the actual hash exposed by each rendered native page link.
        app._page_hash=links[path]
        app.run()
        assert not app.exception,(path,[e.message for e in app.exception])
        assert len(app.get("page_link"))==10
        assert len(app.title)==1,(path,[t.value for t in app.title])
        assert app.title[0].value
        assert app.session_state["settlement_desk_csv_v1"]["sha"]==saved["sha"]
        assert app.session_state["settlement_desk_csv_v1"]["rows"]==rows
        if path=="balancing":
            assert app.session_state["balancing_view"]=="Cockpit"
            assert not app.get("file_uploader") and not app.get("form")
            assert not app.number_input and not app.text_input
        if path=="operations":
            assert app.session_state["assistant_history_v1"]==[]
            assert app.radio(key="assistant_view").value=="Assistente operativo"
            assert app.chat_input(key="assistant_question").disabled
        if path=="risk":
            assert RISK_WORKSPACE_KEY in app.session_state
        if path=="regulatory":
            assert app.text_input(key="document_library_query")
            assert not app.radio and not app.get("file_uploader")
            assert not any(b.label=="Apri PDF pubblici" for b in app.button)
        if path=="security-of-supply":
            assert app.selectbox(key="operational_platform").value=="MAP"


def test_all_page_modules_have_a_dependency_path_from_the_application():
    paths={p.stem:p for p in (ROOT/"gasops_app").glob("*.py")}
    paths["app"]=ROOT/"app.py"
    graph={name:set() for name in paths}
    for name,path in paths.items():
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node,ast.Call) and isinstance(node.func,ast.Name) and node.func.id=="lazy":
                if node.args and isinstance(node.args[0],ast.Constant) and node.args[0].value in paths:
                    graph[name].add(node.args[0].value)
            if isinstance(node,ast.ImportFrom):
                module=(node.module or "").split(".")[-1]
                if module in paths:graph[name].add(module)
                if node.module in (None,"gasops_app"):
                    graph[name].update(x.name for x in node.names if x.name in paths)
    reached=set()
    pending=["app"]
    while pending:
        name=pending.pop()
        if name in reached:continue
        reached.add(name)
        pending.extend(graph[name]-reached)
    # Legacy manual-input interfaces are intentionally outside navigation.
    manual_only={"imbalance_valuation_page","adjustments_page","interface_reconciliation_page"}
    assert {name for name in paths if name.endswith("_page")}-manual_only<=reached
    assert not manual_only&reached


def test_initial_source_and_private_registers_are_not_automatically_synthetic(monkeypatch):
    state={}
    monkeypatch.setattr(demo_application.st,"session_state",state)
    demo_application.prepare("balancing")
    demo_application.prepare("kpi")
    assert state["selected_source"]==session.PUBLIC
    assert state["daily_desk_data_mode"]=="Dati importati"
    assert state["bso_mode"]=="Dati importati"
