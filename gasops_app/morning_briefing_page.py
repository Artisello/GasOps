"""One compact briefing on the existing overview, no automatic market refresh."""
import json
import streamlit as st
from .morning_briefing import build,markdown

def panel(projection,now):
    from datetime import date
    data=build(projection,now,target_day=date.fromisoformat(projection["gas_day"]))
    if data is None:return
    with st.expander("Bollettino giornaliero · dati e calcoli locali"):
        st.text(markdown(data))
        a,b=st.columns(2)
        a.download_button("Scarica bollettino",markdown(data),"igor-morning-briefing.md","text/markdown",
                          key="morning_briefing_md",on_click="ignore")
        b.download_button("Scarica evidenze",json.dumps(data,ensure_ascii=False,indent=2,allow_nan=False),
                          "igor-morning-briefing.json","application/json",key="morning_briefing_json",on_click="ignore")
        if st.checkbox("Consulta prezzi GME nella sessione privata autorizzata",key="morning_gme_view"):
            from .gme_market_page import morning_prices
            morning_prices(projection)
