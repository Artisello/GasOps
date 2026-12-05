"""Native Streamlit navigation with an independent overview entry."""
import streamlit as st

PRIMARY=("","operations","market","security-of-supply","balancing")
SPECIALIST=("ledger","risk","regulatory","kpi","connections")
LABELS={"security-of-supply":"Rete e forniture",
        "market":"Mercato e previsioni",
        "operations":"Assistente AI",
        "balancing":"Bilanciamento",
        "connections":"Fonti e API","kpi":"Attività e indicatori"}
HINTS={"":"Mappa della rete, flussi e avvisi.","balancing":"Confronta quantità programmate e misurate; verifica i saldi.",
       "ledger":"Esplora fatture, garanzie e scadenze con esempi dichiarati.",
       "kpi":"Segui attività, scadenze e indicatori operativi.","market":"Leggi i consumi e calcola una previsione quando serve.",
       "security-of-supply":"Esplora la rete, le scorte e i dati già disponibili.",
       "risk":"Confronta uno scenario di stress con la situazione di partenza.",
       "regulatory":"Esplora i codici per tema e leggi i passaggi nei documenti.",
       "operations":"Genera un report o fai una domanda all’assistente.",
       "connections":"Controlla quali fonti sono configurate e verificate."}


def sidebar_navigation(pages,current):
    """Use real page links; explicitly mark the current route in CSS."""
    def link(index):
        page=pages[index]
        active=page.url_path==current.url_path
        name="home" if page.url_path=="" else f"item_{index}"
        state="active" if active else "idle"
        with st.container(key=f"gas_nav_{name}_{state}"):
            st.page_link(page,**({"label":LABELS[page.url_path]} if page.url_path in LABELS else {}),
                         help=HINTS.get(page.url_path))

    by_route = {page.url_path:index for index,page in enumerate(pages)}
    for route in PRIMARY:
        if route in by_route:
            link(by_route[route])
    # Preserve real links and URLs; open the specialist group when its route is active.
    other=[route for route in SPECIALIST if route in by_route]
    other.extend(route for route in by_route if route not in PRIMARY and route not in SPECIALIST)
    if other:
        with st.expander("Altri strumenti",expanded=current.url_path in other):
            for route in other:
                link(by_route[route])
