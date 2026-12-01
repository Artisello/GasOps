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
    cards=[]
    if gas:cards.append(("Gas per centrali elettriche",gas["value"],"GWh gas/d",_detail(gas,"ENTSOG · SRG"),1,"teal"))
    if lng:cards.append(("Prezzo GNL europeo",lng["value"],"€/MWh",_detail(lng,"ACER"),2,""))
    if cards:kpi_grid(cards)
    with st.expander("Fattori della domanda gas · Terna e ACER"):
        rows=[]
        def add(label,item,unit,source):
            if not item:return
            rows.append({"Indicatore":label,"Valore":round(item["value"],3),"Unità":unit,
                         "Fonte e data":_detail(item,source),"Acquisito":local_time(item["acquired"])})
        add("Prelievi SRG per termoelettrico",gas,"GWh gas/d","ENTSOG")
        add("Prezzo GNL UE",lng,"€/MWh","ACER")
        if terna_allowed:
            add("Produzione termoelettrica (tutti i combustibili)",power,"GWh elettrici","Terna")
            for metric,label in (("load","Fabbisogno elettrico"),("Wind","Produzione eolica"),
                                 ("Photovoltaic","Produzione fotovoltaica")):
                add(label,power_observation(state,metric,day,now,allow_previous=False),"GWh elettrici","Terna")
        for field,label in (("benchmark","Differenziale GNL–TTF"),("nwe","GNL Nord-Ovest Europa"),("south","GNL Sud Europa")):
            add(label,acer_observation(results,field,now,last=None if current else day),"€/MWh","ACER")
        if rows:st.dataframe(rows,hide_index=True,width="stretch")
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
