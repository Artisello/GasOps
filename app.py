"""Streamlit entry point for the I.G.O.R. desktop dashboard."""

from pathlib import Path
from importlib import import_module
import logging
import sqlite3

import streamlit as st
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent

st.set_page_config(
    page_title="I.G.O.R.",
    page_icon=":material/monitoring:",
    layout="wide",
    initial_sidebar_state="auto",
)
load_dotenv(ROOT / ".env", override=False)
st.html(ROOT / "gasops_app" / "theme.css")


def demo_home():
    from gasops_app.italian_network_page import panel
    from gasops_app.visuals import header
    with st.container(key="network_home_title"):
        header("I.G.O.R. - Sistema Gas Italiano", "")
    panel(mode="overview")


def application(demo=True):
    """One operational application tree; examples remain inside their tools."""
    from gasops_app.access import guard_application
    guard_application()
    from gasops_app.navigation import sidebar_navigation
    from gasops_app import demo_application

    def lazy(module, function):
        def render():
            getattr(import_module("gasops_app." + module), function)()
        return render

    pages = [
        st.Page(demo_home if demo else lazy("dashboard", "overview"), title="Panoramica", icon=":material/home:", default=True),
        st.Page(lazy("dashboard", "market"), title="Mercato e previsioni", icon=":material/monitoring:", url_path="market"),
        st.Page(lazy("operational_sources_page", "operational_context"), title="Security of Supply", icon=":material/shield:", url_path="security-of-supply"),
        st.Page(lazy("workbench", "balancing"), title="Bilanciamento", icon=":material/balance:", url_path="balancing"),
        st.Page(lazy("operations_page", "operations_ledger"), title="Fatture e garanzie", icon=":material/receipt_long:", url_path="ledger"),
        st.Page(demo_application.risk if demo else lazy("risk_page", "risk_page"), title="Simulazione rischi", icon=":material/query_stats:", url_path="risk"),
        st.Page(demo_application.regulatory if demo else lazy("workbench", "regulatory"), title="Norme e documenti", icon=":material/menu_book:", url_path="regulatory"),
        st.Page(lazy("workbench", "operations"), title="Assistente AI", icon=":material/hub:", url_path="operations"),
        st.Page(lazy("bso_kpi_page", "page"), title="Operazioni gas", icon=":material/monitoring:", url_path="kpi"),
    ]
    if demo:
        pages.extend([
            st.Page(demo_application.connections, title="Fonti e API", icon=":material/cable:", url_path="connections"),
        ])
    current = st.navigation(pages, position="hidden")
    with st.sidebar:
        st.html("""
        <div class="gas-brand">
          <div class="gas-mark" aria-hidden="true"><span></span><span></span><span></span></div>
          <div><strong>I.G.O.R.</strong><small>Intelligent Gas Operations &amp; Risk</small></div>
        </div>
        """)
        sidebar_navigation(pages, current)
        if not demo and current.url_path!="operations":
            from gasops_app import session
            st.html('<div class="gas-nav-group gas-nav-settings">Analisi</div>')
            session.sidebar()
        else:
            st.caption("Fonti automatiche" if current.url_path=="operations" else "Fonti pubbliche")
        st.html('<div class="gas-byline"><strong>Prototipo per Snam · creato da Igor</strong><small>Progetto indipendente, non ufficiale.</small></div>')
    if demo:
        demo_application.prepare(current.url_path)
    elif current.url_path=="kpi":
        st.session_state.setdefault("bso_view","Registro operativo")
    if current.url_path and "operational_resume_checked" not in st.session_state:
        from gasops_app import operational_acquisition as acquisition
        if acquisition.network_allowed():
            from gasops_app.store import Store
            store=Store()
            if acquisition.interrupted(acquisition.journal(store)):
                from gasops_app.italian_network import load_network_assets
                from gasops_app.operational_sources_page import configured_key
                from gasops_app.models import utc_now
                from gasops_app.weather_source import enabled
                acquisition.schedule(store,load_network_assets(),utc_now(),api_key=configured_key(),
                                     events=True,monthly=True,secondary=True,weather=enabled(st.session_state),
                                     maintain_current=True,include_current_iip=True)
            st.session_state["operational_resume_checked"]=True
    current.run()


from gasops_app.access import demo_layout
try:
    application(demo=demo_layout())
except sqlite3.OperationalError as error:
    # Preserve the existing file, cache, history and budget. Do not retry
    # transactions or fall back to another database with a fresh quota.
    code=getattr(error,"sqlite_errorcode",None)
    primary=code & 255 if isinstance(code,int) else None
    busy=primary in (sqlite3.SQLITE_BUSY,sqlite3.SQLITE_LOCKED)
    logging.getLogger(__name__).warning("SQLite operation failed: code=%s",getattr(error,"sqlite_errorname","UNKNOWN"))
    st.warning("Database temporaneamente occupato." if busy else "Database locale non disponibile.")
    st.caption("Nessuna ricostruzione automatica del database. Riprova; se persiste, controlla il codice SQLite nei log dell’app.")
    if st.button("Riprova",key="sqlite_retry"):
        st.rerun()
    st.stop()
