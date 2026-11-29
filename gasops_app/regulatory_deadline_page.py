"""Read-only public calendar in the existing document workspace."""
import json
from datetime import date
import streamlit as st
from .models import utc_now
from .italiano import data_it
from .regulatory_deadlines import calendar,SNAM_NEWS,ARERA_CONSULTATION

def panel():
    st.subheader("Scadenze operative")
    st.caption("Calendario pubblicato · aggiornamento manuale delle fonti")
    now=utc_now()
    horizon=st.selectbox("Orizzonte", (7,30,90),index=1,format_func=lambda n:f"Prossimi {n} giorni",key="reg_deadline_horizon")
    data=calendar(now,horizon_days=horizon)
    upcoming=[r for r in data["rows"] if r["kind"]=="operator_calendar" and 0<=r["days_remaining"]<=horizon]
    a,b=st.columns(2)
    a.metric("Date nel periodo",data["upcoming_count"])
    b.metric("Prossima data pubblicata",data_it(date.fromisoformat(data["next_operator_date"])) if data["next_operator_date"] else "N/D")
    if data["upcoming_review_required"]:
        st.warning("Fonte da ricontrollare: una data pubblicata può essere stata modificata.")
    if not upcoming:
        st.caption("Nessuna data nel periodo tra quelle censite; il calendario non è esaustivo.")
    for r in upcoming:
        days=r["days_remaining"]
        label="Oggi" if days==0 else f"Tra {days} giorni"
        if r["review_required"]:label+=" · fonte da ricontrollare"
        st.markdown("**"+data_it(date.fromisoformat(r["due"]))+" · "+r["activity"]+"**")
        st.caption(label+" · "+r["actor"]+" · competenza "+r["competence"])
        st.markdown("[Fonte ufficiale Snam]("+r["source_url"]+") · "+r["location"])
        if r["note"]:st.caption(r["note"])
    with st.expander("Calendario completo e fonti"):
        labels={"past":"Data trascorsa","today":"Oggi","within_7d":"Entro 7 giorni","upcoming":"Nel periodo","later":"Oltre periodo"}
        for r in data["rows"]:
            st.markdown("**"+data_it(date.fromisoformat(r["due"]))+" · "+r["activity"]+"**")
            kind="Calendario operatore" if r["kind"]=="operator_calendar" else "Consultazione · non obbligo di settlement"
            st.caption(kind+" · "+r["actor"]+" · "+labels[r["timing"]]+(" · fonte da ricontrollare" if r["review_required"] else "")+" · ultimo esame "+data_it(date.fromisoformat(r["checked"])))
            st.markdown("[Fonte]("+r["source_url"]+") · "+r["location"])
            if r["note"]:st.caption(r["note"])
        st.markdown("[Notizie commerciali Snam]("+SNAM_NEWS+") · [ARERA 306/2025]("+ARERA_CONSULTATION+") · [Portale GME](https://www.mercatoelettrico.org/)")
        st.caption("Nessuna scadenza GME o di liquidazione economica 2026 inserita senza una fonte puntuale verificata.")
        st.download_button("Scarica calendario JSON",json.dumps(data,ensure_ascii=False,indent=2),
                           "igor-regulatory-deadlines.json","application/json",key="reg_deadline_export",on_click="ignore")
    st.caption(data["limitation"]+" Ricontrollo informativo dopo 14 giorni; nessun invio di promemoria.")
