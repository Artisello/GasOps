"""Local-only review inside the existing balance detail expander."""
from datetime import timedelta
import streamlit as st
from .models import utc_now
from .gas_calendar import closed_gas_day
from .physical_source_review import review,CANDIDATE
from .jarvis_archive import SOURCE,CATALOG
from .entsog_network import load_production_candidate,production_catalog_match
from .public_data import SourceUnavailable,SourceSchemaError

# Same attempt key as the existing ENTSOG desk, not a second request quota.
ATTEMPT="entsog_network_attempt_v1"
FAILED_DAY="physical_production_attempt_failed_day_v1"


def panel(day):
    st.caption("Verifica fonti mancanti · evidenze locali, separate dal bilancio")
    st.markdown(f"[Pubblicazioni pubbliche Jarvis]({SOURCE}) · [Catalogo Snam]({CATALOG})")
    now=utc_now()
    if day<=closed_gas_day(now) and st.button("Verifica produzione immessa SRG",key="physical_production_review"):
        previous=st.session_state.get(ATTEMPT)
        if previous is not None and now-previous<timedelta(seconds=60):
            st.warning("Una richiesta ENTSOG al minuto per sessione.")
        else:
            from .italian_network import load_network_assets
            from .session import database
            catalog=load_network_assets().sources["opd"]
            if not production_catalog_match(catalog):
                st.warning("Identità del punto aggregato non verificata nel catalogo conservato.")
            else:
                st.session_state[ATTEMPT]=now
                try:
                    st.session_state[CANDIDATE]=load_production_candidate(database(),catalog,day,day,now=now)
                    st.session_state.pop(FAILED_DAY,None)
                except (SourceUnavailable,SourceSchemaError,ValueError):
                    st.session_state[FAILED_DAY]=str(day)
                    st.warning("Acquisizione non riuscita; eventuale copia precedente non aggiornata.")
    data=review(st.session_state,day,utc_now())
    p=data["production"]
    if p["state"]=="documentary":
        st.write(f'Produzione immessa SRG: **{p["value_gwh_d"]} GWh/d** · {p["publication_class"]}')
        st.caption("Aggregato ENTSOG, non produzione nazionale. Acquisito: "+p["acquired_at"])
        flags={"refresh_failed":"aggiornamento fallito","pagination_unverified":"paginazione non verificata",
               "stale":"copia non recente","provisional":"provvisorio"}
        if p["flags"]:st.caption(" · ".join(flags[x] for x in p["flags"]))
    else:
        st.caption("Produzione immessa SRG: nessuna evidenza utilizzabile del giorno selezionato.")
    if st.session_state.get(FAILED_DAY)==str(day):
        st.caption("Ultimo tentativo dal bilancio non riuscito; nessuna promozione della copia precedente.")
    national=data["national_reference"]
    if national["state"]=="documentary":
        from .italiano import numero
        from decimal import Decimal
        st.write(f'Produzione nazionale MASE–UNMIG: **{numero(Decimal(national["values"]["IT"]),0)} Sm³** · {national["period"]}')
        st.caption(national["edition"]+" · "+national["limitation"])
        st.markdown("[Edizione del report MASE–UNMIG]("+national["source_url"]+")")
        if Decimal(national["reported_total_gap_sm3"])!=0:
            st.caption("Totale pubblicato diverso dalla somma terra/mare: nessuna correzione automatica.")
    else:
        st.caption("Produzione nazionale: riferimento mensile d’archivio non verificato per il periodo.")
    if data["srg_perimeter_check_ready"]:
        st.caption("Osservazione SRG confermata, recente e con paginazione verificata; resta da dimostrare la copertura nazionale.")
    native=data["native"]
    if native["rows"]:
        st.caption("Pubblicazioni originali importate · MWh · non autenticate indipendentemente")
        st.dataframe([{"Indicatore":r["metric"],"Edizione":r["edition"],"MWh":r["value_mwh"],
                       "File":r["file"],"Foglio":r["sheet"],"Riga":r["row"],
                       "Pubblicazione (come nel file)":r["slot_as_printed"],"SHA-256":r["sha256"]}
                      for r in native["rows"]],hide_index=True,width="stretch")
        if native["truncated"]:st.caption(f'Mostrate 24/{native["matches"]} righe; archivio completo nella vista Importa file.')
    else:
        st.caption("Linepack/SAS: importa il report pubblico giornaliero originale in Dati della rete Snam → Importa file.")
    st.caption("Δ Linepack fisico: N/D · mancano due giacenze ai confini 06:00–06:00, stesso perimetro e unità energetica. Le righe di Linepack dichiarato, SAS atteso e bilanciamento residuale non le sostituiscono.")
