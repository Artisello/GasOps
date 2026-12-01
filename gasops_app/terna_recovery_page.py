"""Private session acquisition UI; scoped observed cache for Terna."""
import streamlit as st
from . import terna_recovery as recovery
from .access import terna_session_allowed
from .models import utc_now
from .terna_power import session_credentials as credentials


def permitted():
    return terna_session_allowed()


def _gate(code,at=None):
    st.session_state[recovery.GATE]={"state":code,"at":(at or utc_now()).isoformat()}


def launch(*,force=False,current=True,now=None):
    now=now or utc_now()
    from .operational_acquisition import network_allowed
    if not network_allowed():
        _gate("offline",now);return
    if not permitted():
        st.session_state.pop(recovery.JOB,None)
        _gate("profile_not_authorized",now);return
    state=st.session_state
    if not current and recovery.JOB not in state:
        _gate("historical_selection",now);return
    try:client,secret=credentials(st.secrets)
    except (ValueError,KeyError,FileNotFoundError):client,secret=credentials()
    if not client or not secret:
        _gate("credentials_missing",now);return
    # Read before worker/cooldown gates: worker_busy does not mean data absent.
    recovery.restore_current(state,client,secret,now)
    if recovery.JOB in state:
        _gate("running",now)
        _progress()
        return
    if not current:
        _gate("historical_selection",now);return
    from .freshness import timestamp
    previous=state.get(recovery.GATE,{})
    failed_at=timestamp(previous.get("at")) if previous.get("state")=="worker_failed" else None
    if failed_at is not None and 0<=(now-failed_at).total_seconds()<3600:return
    work=recovery.plan(state,now,force=force)
    if not work:
        _gate("cooldown",now);return
    job=recovery.submit(client,secret,work,reuse=False) if force else recovery.submit(client,secret,work)
    if job is None:
        _gate("worker_busy",now);return
    state[recovery.JOB]=job
    _gate("running",now)
    _progress()


@st.fragment(run_every=4)
def _progress():
    if not permitted():
        st.session_state.pop(recovery.JOB,None)
        _gate("profile_not_authorized")
        return
    job=st.session_state.get(recovery.JOB)
    if job is None:return
    if not job.done():
        st.caption("Terna · aggiornamento in corso…")
        return
    st.session_state.pop(recovery.JOB,None)
    try:result=job.result()
    except Exception:
        _gate("worker_failed")
        st.caption("Terna · recupero interrotto, ultimi dati conservati.")
        return
    recovery.apply(st.session_state,result,utc_now())
    _gate("completed")
    st.rerun()
