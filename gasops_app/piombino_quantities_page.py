"""Read-only documentary panel; no provider I/O from rendering."""
import json
import streamlit as st

from .piombino_quantities import cached_report,PIOMBINO
from .event_recovery import scoped_attempt
from .operational_acquisition import journal

LABELS={"Firm Interruption Planned - Interrupted":"Capacità firm interrotta · pianificata",
        "Firm Interruption Unplanned - Interrupted":"Capacità firm interrotta · non pianificata"}


def panel(store,network,day,now,*,key="overview"):
    with st.expander("Piombino · capacità interrotta pubblicata"):
        st.caption("ENTSOG operationaldatas · "+str(day)+
                   " · Quantità documentarie, non elenco degli eventi né certificazione di assenza di interruzioni.")
        if store is None:return
        saved=journal(store)
        event=scoped_attempt(saved,"interruptions:"+PIOMBINO,day,now)
        if event and event["http_status"]==404:
            st.caption("Endpoint eventi: HTTP 404. La copertura degli eventi resta non verificata.")
        report=cached_report(store,network,day,now)
        if report is None:
            st.caption("Nessuna copia quantitativa valida disponibile per questo giorno gas.")
            attempt=saved.get("piombino_quantity_attempts",{}).get(str(day),{})
            if attempt.get("outcome")=="failed":
                reason=attempt.get("reason_code") or "non classificato"
                http=attempt.get("http_status")
                st.caption("Ultima acquisizione quantitativa non riuscita · "+str(reason)+
                           (" · HTTP "+str(http) if http is not None else "")+
                           " · "+str(attempt.get("at","")))
            diagnostic={"gas_day":str(day),"point_direction":PIOMBINO,"event_attempt":event,
                        "quantity_attempt":attempt,"records":[],"event_coverage_certified":False,
                        "outage_certified":False}
            st.download_button("Esporta diagnosi Piombino",json.dumps(diagnostic,ensure_ascii=False,indent=2),
                               "igor-piombino-quantities.json","application/json",key="piombino_quantities_"+key,on_click="ignore")
            return
        st.caption("Acquisito: "+report["acquired"]+
                   (" · ultimo aggiornamento non riuscito" if report["failed"] else "")+
                   (" · copia da aggiornare" if report["stale"] else "")+
                   (" · paginazione non verificata" if not report["pagination_verified"] else ""))
        if report["numeric_records"]==0:
            st.caption("Risposta acquisita, ma nessuna quantità numerica utilizzabile. N/A non significa zero.")
        st.dataframe([{"Indicatore":LABELS[r["indicator"]],"GWh/d":r["value_gwh_d"],
                       "Da":r["period_from"],"A":r["period_to"],"Stato":{"numeric":"Numerico","unavailable":"Non pubblicato (N/A)","conflict":"Conflitto"}.get(r["state"],r["state"]),
                       "Pubblicato":r["published_at"],"Giorno gas esatto":r["exact_gas_day"]}
                       for r in report["records"]],hide_index=True,width="stretch")
        st.caption("Non sommare intervalli sovrapposti. Un valore zero è una quantità pubblicata, non prova di assenza di eventi.")
        st.download_button("Esporta quantità Piombino",json.dumps(report,ensure_ascii=False,indent=2),
                           "igor-piombino-quantities.json","application/json",key="piombino_quantities_"+key,on_click="ignore")
