"""Compact overview-only display; no network or private market exports."""
import streamlit as st
from .gas_market_context import power_observation,acer_observation,gas_power_measure,civil_preview
from .acer_market import cached_lng,TERMINAL
from .data import ROME
from .italiano import data_it
from .visuals import kpi_grid,local_time,info


def _detail(item,source):
    out=source+" · "+data_it(item["day"])
    if item.get("previous"):out+=" · Ultimo dato disponibile"
    if item.get("stale"):out+=" · Da aggiornare"
    if item.get("review"):out+=" · Da verificare"
    return out


def panel(status,state,store,now,*,current,terna_allowed):
    day=status.gas_day
    gas=gas_power_measure(status,now)
    power=power_observation(state,"Thermal",day,now,allow_previous=current) if terna_allowed else None
    # Only read the existing persistent ACER cache; no network or new refresh.
    try:cached=cached_lng(store,now)
    except (OSError,ValueError,TypeError,KeyError):cached=None
    results=(state.get("acer_lng_result_v1"),cached)
    lng=acer_observation(results,"eu",now,last=None if current else day)
    if not any((gas,power,lng)):return
    st.subheader("Gas · domanda termoelettrica e mercato GNL")
    cards=[]
    if gas:cards.append(("Gas per termoelettrico",gas["value"],"GWh gas/d",_detail(gas,"ENTSOG · SRG"),1,"teal"))
    if power:cards.append(("Produzione termoelettrica",power["value"],"GWh elettrici",_detail(power,"Terna · tutti i combustibili"),1,""))
    if lng:cards.append(("Prezzo GNL UE",lng["value"],"€/MWh",_detail(lng,"ACER · pubblicazione"),2,""))
    kpi_grid(cards)
    with st.expander("Approfondisci domanda elettrica e prezzi GNL"):
        rows=[]
        for label,item,unit in (("Prelievi SRG per termoelettrico",gas,"GWh gas/d"),
                                ("Produzione termoelettrica (tutti i combustibili)",power,"GWh elettrici"),
                                ("Valutazione prezzo GNL UE",lng,"€/MWh")):
            if item:rows.append({"Indicatore":label,"Valore":round(item["value"],3),"Unità":unit,
                "Periodo":data_it(item["day"]),"Acquisito":local_time(item["acquired"]),
                "Stato":"Da verificare" if item.get("review") else "Da aggiornare" if item.get("stale") else "Disponibile"})
        if terna_allowed:
            # Use the same selected gas day for supporting observations; no
            # implicit combination of distinct periods or subtraction.
            for metric,label in (("load","Fabbisogno elettrico"),("Wind","Produzione eolica"),
                                 ("Photovoltaic","Produzione fotovoltaica")):
                item=power_observation(state,metric,day,now,allow_previous=False)
                if item:rows.append({"Indicatore":label,"Valore":round(item["value"],3),"Unità":"GWh elettrici",
                                     "Periodo":data_it(item["day"]),"Acquisito":local_time(item["acquired"])})
        for field,label in (("benchmark","Differenziale GNL–TTF"),("nwe","GNL Nord-Ovest Europa"),("south","GNL Sud Europa")):
            item=acer_observation(results,field,now,last=None if current else day)
            if item:rows.append({"Indicatore":label,"Valore":round(item["value"],3),"Unità":"€/MWh",
                                 "Periodo":data_it(item["day"]),"Acquisito":local_time(item["acquired"])})
        st.dataframe(rows,hide_index=True,width="stretch")
        if current and terna_allowed:
            today=now.astimezone(ROME).date()
            previews=[]
            for kind,label in (("load","Fabbisogno previsto"),("wind","Eolico previsto")):
                item=civil_preview(state,kind,today,now)
                if item:previews.append({"Indicatore":label,"GWh elettrici":round(item["value"],3),
                    "Giorno civile":data_it(today),"Acquisito":local_time(item["acquired"])})
            if previews:
                st.caption("MSD1 · anteprime giorno civile 00–24. Emissione non verificata; escluse dal modello gas.")
                st.dataframe(previews,hide_index=True,width="stretch")
        info("Metodo e fonti","Terna misura elettricità: Thermal comprende tutti i combustibili, non soltanto il gas. "
             "I prelievi termoelettrici SRG sono energia del gas. Non sommare o dividere questi valori per stimare rendimenti. "
             "Aggregazione Terna sul giorno gas sperimentale; quantità quartorarie con metodo empirico v1. "
             "ACER è una valutazione del prezzo GNL, non PSV o prezzo TTF. Date delle pubblicazioni indipendenti.")
        st.markdown("[ACER TERMINAL]("+TERMINAL+") · Dettagli Terna in Mercato e previsioni.")
