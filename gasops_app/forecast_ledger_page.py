"""Minimal explicit prospective capture; public data only, no API or LLM calls."""
import json
import sqlite3

import streamlit as st

from .agents import MarketContext
from .forecast import AUTOMATIC
from .forecast_ledger import capture,observe,report,series_id
from .models import utc_now
from .session import database,public_series


def panel():
    with st.expander("Registro previsioni reali"):
        st.caption("Previsioni registrate prima dell’inizio del periodo · confronto successivo con i dati acquisiti.")
        bundles={grain:b for grain,b in public_series(st.session_state).items() if series_id(b)}
        if bundles:
            grain=st.selectbox("Serie",list(bundles),format_func=lambda g:"Prelievi SRG giornalieri" if g=="daily" else "Consumi Eurostat mensili",key="ledger_grain")
            bundle=bundles[grain]
            a,b=st.columns(2)
            if a.button("Registra previsione",key="ledger_capture"):
                try:
                    with st.spinner("Calcolo e registrazione…"):
                        n=capture(database(),MarketContext(bundle,AUTOMATIC,utc_now()))
                    st.success(f"{n} nuovi target registrati." if n else "Nessun nuovo target futuro registrabile.")
                except (ValueError,OSError,sqlite3.Error,RuntimeError) as error:
                    st.caption("Registrazione non disponibile ("+type(error).__name__+").")
            if b.button("Registra osservazioni",key="ledger_observe"):
                try:
                    n=observe(database(),bundle)
                    st.success(f"{n} nuove edizioni osservate.")
                except (ValueError,OSError,sqlite3.Error,RuntimeError) as error:
                    st.caption("Osservazioni non registrate ("+type(error).__name__+").")
        else:
            st.caption("Carica prima una serie pubblica ENTSOG o Eurostat dalla vista Domanda e previsioni.")
        try:
            evidence=report(database())
        except (ValueError,OSError,sqlite3.Error,RuntimeError):
            st.caption("Registro non disponibile.")
            return
        st.caption(f'{len(evidence["forecasts"])} previsioni · {len(evidence["actual_vintages"])} edizioni osservate')
        rows=[r for r in evidence["scores"] if r["issued"] and r["vintage"]=="first"]
        if rows:
            qualified={(r["series"],r["horizon"]):r["n"] for r in evidence["qualified_scores"] if r["vintage"]=="first_qualified"}
            st.dataframe([{"Serie":r["series"],"Orizzonte":r["horizon"],"Unità":r["unit"],"Confronti":r["n"],
                           "Qualificati":qualified[(r["series"],r["horizon"])],
                           "In attesa":r["pending"],"Mancanti":r["missing"],"MAE":r["mae"],
                           "MAE stagionale":r["baseline_mae"],"Copertura 80%":r["coverage_80_pct"]}
                          for r in rows],hide_index=True,width="stretch")
            st.caption("MAE sulla prima evidenza registrata, anche provvisoria. Qualificati: training e consuntivo conformi ai controlli di provenienza; dettagli nell’export. Soglia diagnostica 30 target, non certificazione.")
        st.download_button("Esporta registro JSON",json.dumps(evidence,ensure_ascii=False,indent=2),
                           "igor-forecast-ledger.json","application/json",key="ledger_export",on_click="ignore")
