"""Private session acquisition UI; no background shared cache for Terna."""
import streamlit as st
from . import terna_recovery as recovery
from .access import profile,PRIVATE_DEMO,private_access
from .models import utc_now
from .terna_power import credentials


def permitted():
    return profile()==PRIVATE_DEMO or private_access()


def launch(*,force=False):
    if not permitted():
        st.session_state.pop(recovery.JOB,None)
        return
    from .operational_acquisition import network_allowed
    if not network_allowed():return
    try:client,secret=credentials(st.secrets)
    except (ValueError,KeyError,FileNotFoundError):client,secret=credentials()
    if not client or not secret:return
    state=st.session_state
    if recovery.JOB not in state:
        work=recovery.plan(state,utc_now(),force=force)
        if work:
            job=recovery.submit(client,secret,work)
            if job is not None:state[recovery.JOB]=job
    if recovery.JOB in state:
        _progress()


@st.fragment(run_every=4)
def _progress():
    if not permitted():
        st.session_state.pop(recovery.JOB,None)
        return
    job=st.session_state.get(recovery.JOB)
    if job is None:return
    if not job.done():
        st.caption("Terna · aggiornamento in corso…")
        return
    st.session_state.pop(recovery.JOB,None)
    try:result=job.result()
    except Exception:
        st.caption("Terna · recupero interrotto, ultimi dati conservati.")
        return
    recovery.apply(st.session_state,result,utc_now())
    st.rerun()
