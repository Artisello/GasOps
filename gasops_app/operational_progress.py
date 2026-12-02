"""Display progress and refresh the page when shared evidence becomes available."""
from time import monotonic
import streamlit as st

from .freshness import timestamp
from .models import utc_now
from .operational_acquisition import NAMES, journal
from .visuals import local_time


PARTIAL_RERUN_SECONDS=20


def watch(store, job, connections, *, on_done=None, retry_at=None, flow_attempts=None):
    if job is None and retry_at is None:
        return

    rendered_at=monotonic()

    @st.fragment(run_every=4 if job is not None else 15)
    def progress():
        if job is None:
            if utc_now()>=retry_at:
                st.rerun()
            st.caption("Ripresa automatica dopo le "+local_time(retry_at)+".")
            return
        if job.done():
            if job.exception():
                st.caption("Aggiornamento interrotto · ultime copie valide, se disponibili.")
                return
            if on_done:
                on_done(job.result())
            st.rerun()
            return
        connections_due=monotonic()-rendered_at>=PARTIAL_RERUN_SECONDS
        if connections_due or flow_attempts is not None:
            saved=journal(store)
            if ((connections_due and saved.get("connections",{})!=connections)
                or (flow_attempts is not None and saved.get("bulk_flow_attempts",{})!=flow_attempts)):
                st.rerun()
                return
        st.caption("Fonti in aggiornamento…")

    progress()


def connection_status(connections, *, gie):
    for source,label in NAMES.items():
        status = connections.get(source)
        if source in ("agsi","alsi") and not gie:
            detail = "Chiave API assente"
        elif not status:
            detail = "In attesa di verifica"
        else:
            good, expected = status["valid"], status["expected"]
            connection = ("Risposta verificata" if good==expected and not status.get("partial") else
                          "Risposta parziale" if good else "Aggiornamento non riuscito")
            detail = f"{connection} · {good}/{expected} richieste · {local_time(timestamp(status['at']))}"
        st.caption(label+" · "+detail)
        if status and source in ("srg","network") and status.get("publication_counts"):
            counts=status["publication_counts"]
            confirmed=counts.get("confirmed",0)
            total=sum(counts.values())
            st.caption(f"Pubblicazioni confermate con cronologia verificata: {confirmed}/{total} · finestra {status['first']} – {status['last']} · diagnostica acquisizione, non qualifica del bilancio.")
