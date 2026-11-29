"""Local view only; never attach price or value to a report/export."""
import streamlit as st
from . import imbalance_valuation as m
from .italiano import numero,data_it
from .gas_calendar import closed_gas_day

def _gme_authorized():
    # API credentials alone are not authorization for automated analysis.
    try:return st.secrets["gme"].get("allow_indicative_valuation") is True
    except (FileNotFoundError,KeyError,TypeError,ValueError):return False

def panel(day,now,state):
    with st.expander("Valorizzazione indicativa dello sbilanciamento"):
        if day>closed_gas_day(now):
            st.caption("Serve un giorno gas concluso.")
            return
        key="indicative_"+day.isoformat()
        basis=st.radio("Quantità",("reported","expected"),format_func=lambda x:
            "Consuntivo aggregato dichiarato" if x=="reported" else "SAS atteso · ultima pubblicazione del giorno",
            horizontal=True,key=key+"_basis")
        q=m.quantity(state,day,now,basis)
        if q["value_mwh"] is None:
            st.caption("Quantità N/D: "+("importa una pubblicazione esplicita con system_imbalance_reported nell’Archivio Jarvis."
                if basis=="reported" else "importa le stime pubbliche autorizzate nella vista Jarvis."))
            st.caption("Diagnosi: "+q["status"].replace("_"," ")+". Saldo generico e residui non sostituiscono lo sbilanciamento.")
            return
        st.metric("Quantità di riferimento (MWh)",numero(q["value_mwh"],2,signed=True))
        st.caption(data_it(day)+" · "+q["status"].replace("declared_","fonte dichiarata · ")+" · "+q["evidence"]["published_at"])
        st.caption(m.LIMIT)
        if not st.checkbox("Confermo uso privato informativo autorizzato, stesso giorno gas e riferimenti compatibili",key=key+"_rights"):
            return
        from .gme_market import api_configured,SOURCE,TERMS
        from .gme_market_page import _session_cache,REFRESH_STATE
        refs=[]
        if _gme_authorized() and api_configured():
            refs=m.gme_references(_session_cache(),state.get(REFRESH_STATE,{}).get("attempts",{}),day,now,authorized=True)
        if refs:
            st.caption("Fonte: "+SOURCE+" · sole copie recenti della sessione · nessun export.")
            selected=st.radio("Prezzo di riferimento GME",range(len(refs)),format_func=lambda i:refs[i]["label"],key=key+"_gme_ref")
            if st.button("Calcola con GME",key=key+"_gme_calc"):
                ref=refs[selected];r=m.value(q,ref)
                if r:
                    a,b=st.columns(2)
                    a.metric("Valore con segno (€)",numero(r["signed_eur"],2,signed=True))
                    b.metric("Magnitudine (€)",numero(r["magnitude_eur"],2))
                    st.caption(numero(ref["value"],3)+" €/MWh · acquisito "+ref["acquired"].isoformat())
        else:
            st.caption("GME: copia qualificata assente o elaborazione non abilitata. Nessuna nuova richiesta API.")
        st.link_button("Condizioni d’uso GME",TERMS)
        with st.form(key+"_manual"):
            reference=st.text_input("Riferimento giornaliero autorizzato · fonte e prodotto")
            price_day=st.date_input("Giorno gas del prezzo",value=None,max_value=closed_gas_day(now),key=key+"_price_day")
            price=st.number_input("Prezzo del gas (€/MWh)",min_value=-1000000.,max_value=1000000.,value=None,key=key+"_price")
            submitted=st.form_submit_button("Calcola con riferimento manuale")
        if submitted:
            ref=m.manual_reference(day,price_day,price,reference,authorized=True)
            r=m.value(q,ref)
            if r is None:st.caption("Servono fonte e prodotto gas giornaliero, prezzo finito e giorno gas esatto.")
            else:
                a,b=st.columns(2)
                a.metric("Valore con segno (€)",numero(r["signed_eur"],2,signed=True))
                b.metric("Magnitudine (€)",numero(r["magnitude_eur"],2))
                st.caption("Prezzo dichiarato, non verificato indipendentemente · nessun export o invio AI.")
