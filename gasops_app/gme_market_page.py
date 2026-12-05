"""GME workspace and session-only observations shared with existing views."""
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import date, timedelta
from threading import BoundedSemaphore
from time import monotonic
from decimal import Decimal as D

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from . import gme_market as g
from . import gme_history as history
from .gas_calendar import closed_gas_day
from .gme_briefing import price_change as _price_change, previous_price, D1_REASONS, price_observation
from .italiano import data_it, numero
from .models import utc_now
from .public_data import network_allowed
from .visuals import BLUE, TEAL, kpi_grid, local_time, mini_chart, plot

STATE = "gme_private_market_v2"
REFRESH_STATE = "gme_automatic_refresh_v1"
RECENT_TTL = timedelta(hours=1)
HISTORICAL_TTL = timedelta(hours=12)
ERROR_TTL = timedelta(minutes=30)
_WORKER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="gasops-gme")
_SLOT = BoundedSemaphore()
CACHE_SIZE = 12
FIELDS = {
    "MaxPurchaseSRGPrice": "Massimo acquisto SRG", "MinSaleSRGPrice": "Minimo vendita SRG",
    "WeightedAveragePrice": "Prezzo medio di remunerazione", "MGASVolumes": "Volumi MGAS",
    "Price": "Prezzo", "Volumes": "Volumi", "SRGPurchases": "Acquisti SRG", "SRGSales": "Vendite SRG",
    "Participants": "Operatori", "SRGVolumes": "Volume abbinato SRG", "PurchasesTSO": "Acquisti SRG",
    "SalesTSO": "Vendite SRG", "MWhVolumes": "Scambi", "MWVolumes": "Scambi",
    "TotalVolumesMWh": "Volume accettato", "TotalVolumesMW": "Volume accettato",
    "FirstPrice": "Primo prezzo", "LastPrice": "Ultimo prezzo", "MinPrice": "Prezzo minimo",
    "MaxPrice": "Prezzo massimo", "AveragePrice": "Prezzo medio",
    "CheckPrice": "Prezzo di controllo", "AuctionPrice": "Prezzo d’asta",
    "PurchasingPrice": "Prezzo di acquisto", "SellingPrice": "Prezzo di vendita",
    "OTCMWVolumes": "Scambi OTC", "OTCMWhVolumes": "Scambi OTC",
    "OpenPositions": "Posizione aperta", "Matches": "Abbinamenti",
    "VolumeOfferedByGSE": "Volume offerto da GSE", "RemunerationPrice": "Prezzo di remunerazione",
    "VolumeOfferedByParticipants": "Volume offerto dagli operatori", "VolumeAllocated": "Volume assegnato",
    "NumberOfAllocates": "Operatori assegnatari",
    "FlowDate": "Data di flusso", "SessionDate": "Data sessione", "GasDay": "Giorno gas",
    "Date": "Data sessione", "Market": "Mercato", "Product": "Prodotto",
    "StorageCompany": "Impresa di stoccaggio", "Type": "Tipo", "OfferPoint": "Punto di offerta",
    "Reason": "Motivazione", "Zone": "Zona", "Hour": "Ora di flusso",
}
PREFERRED = {"prices": "WeightedAveragePrice", "continuous": "AveragePrice", "pgr": "RemunerationPrice"}


def _history_allowed():
    from .access import profile,PRIVATE_DEMO,private_access
    return g.api_configured() and (profile()==PRIVATE_DEMO or private_access())


def _session_cache():
    # The ordinary GME API/cache remains secrets-only. Revalidate the
    # separate private history permission only if that feature was activated.
    active=history.STATE in st.session_state or "gme_backfill_job_v1" in st.session_state
    if active and not _history_allowed():
        st.session_state.pop(history.STATE,None)
        st.session_state.pop("gme_backfill_job_v1",None)
        st.session_state.pop("gme_history_repair_attempts_v1",None)
    cache = st.session_state.setdefault(STATE, {})
    if not g.api_configured():
        for key in tuple(cache):
            if cache[key]["origin"] == "api":
                del cache[key]
    return cache


def snapshot(kind, segment=None, *, api_only=False):
    item = _session_cache().get((kind, segment or g.DATASETS[kind].segments[0]))
    return item if item and (not api_only or item["origin"] == "api") else None


def _save(item):
    cache = _session_cache()
    from .access import profile,PRIVATE_DEMO
    if (profile()==PRIVATE_DEMO or history.STATE in st.session_state) and _history_allowed():
        st.session_state[history.STATE]=history.retain(st.session_state.get(history.STATE,{}),item,utc_now())
    key = item["kind"], item["segment"]
    cache.pop(key, None)
    cache[key] = item
    if len(cache) > CACHE_SIZE:
        del cache[next(iter(cache))]


def _label(field, spec, *, units=True):
    base = "IGI" if field == "Price" and spec.name == "GAS_IGIndex" else FIELDS[field]
    unit = spec.units.get(field)
    return f"{base} ({unit or 'unità n.d.'})" if units and field in spec.units else base


def _credit(item):
    source = g.DATASETS[item["kind"]].source_url(item["segment"])
    caption = (f"Fonte: {g.SOURCE} · {item['segment']} · "
               f"[{g.DATASETS[item['kind']].name}]({source})")
    if item["origin"] == "api":
        caption += f" · acquisito {local_time(item['acquired'])}"
    else:
        caption += " · estratto caricato manualmente · provenienza dichiarata"
    st.caption(caption)


def _window(kind, segment, ending, days):
    return kind, segment, max(g.FIRST_DAY, ending-timedelta(days=days-1)), ending


def _submit(window, cutoff):
    from .gme_api import session_client
    if not _SLOT.acquire(blocking=False):
        return None
    try:
        future = _WORKER.submit(session_client().fetch, *window, cutoff)
    except Exception:
        _SLOT.release()
        raise
    future.add_done_callback(lambda _: _SLOT.release())
    return future


def _next_window(windows, cache, attempts, now, cutoff):
    for kind, segment, first, last in windows:
        item = cache.get((kind,segment))
        covered = item and item["origin"]=="api" and item["first"]<=first<=last<=item["last"]
        if covered:
            first, last = item["first"], item["last"]
        window = kind, segment, first, last
        ttl = RECENT_TTL if last >= cutoff-timedelta(days=6) else HISTORICAL_TTL
        checked, error = attempts.get(window, (None,None))
        if checked and ((error and now-checked<ERROR_TTL) or (covered and now-checked<ttl)):
            continue
        if covered and not error and now-item["acquired"]<ttl:
            continue
        return window
    return None


def _finished(window, result, attempts):
    # Preserve the previous edition if the publisher returns an empty response.
    previous = snapshot(*window[:2], api_only=True)
    error = None
    try:
        item = result.result()
        if item["rows"] or not previous or not previous["rows"]:
            _save(item)
        else:
            error = "Nessuna osservazione nel nuovo periodo."
    except ValueError as exc:
        error = str(exc)
    attempts[window] = (utc_now(),error)
    if len(attempts)>32:
        del attempts[next(iter(attempts))]


@st.fragment(run_every=15)
def _automatic_sources(windows):
    if not g.api_configured() or not windows:
        st.session_state.pop(REFRESH_STATE, None)
        return
    state = st.session_state.setdefault(REFRESH_STATE, {"attempts":{}})
    attempts = state["attempts"]
    if state.get("working"):
        window, job = state["working"]
        if not job.done():
            st.caption("Acquisizione GME in corso.")
            return
        state.pop("working")
        _finished(window,job,attempts)
        st.rerun()
    now = utc_now()
    cutoff = closed_gas_day(now)
    window = _next_window(windows,_session_cache(),attempts,now,cutoff)
    if window and network_allowed():
        try:
            job = _submit(window,g.pun_closed_day(now) if window[0]=="pun" else cutoff)
        except ValueError as exc:
            attempts[window] = (now,str(exc))
        else:
            if job is not None:
                state["working"] = (window,job)
                st.caption("Acquisizione GME in corso.")
                return
    for request in windows:
        errors = [error for key, (_,error) in attempts.items()
                  if key[:2]==request[:2] and key[2]<=request[2]<=request[3]<=key[3]]
        if errors and errors[-1]:
            st.caption(g.DATASETS[request[0]].label + " · " + errors[-1])


@st.fragment(run_every=15)
def _history_panel(kind,segment):
    """One explicit backfill request per click; existing single worker and quota checks."""
    if not _history_allowed():return
    key="gme_backfill_job_v1"
    saved=st.session_state.get(key)
    if saved:
        window,job=saved
        if not job.done():
            st.caption("Recupero storico GME in corso.")
            return
        st.session_state.pop(key,None)
        try:
            item=job.result()
            st.session_state[history.STATE]=history.retain(st.session_state.get(history.STATE,{}),item,utc_now())
        except (ValueError,RuntimeError):
            st.session_state["gme_backfill_error_at"]=utc_now()
            st.warning("Recupero storico non riuscito; verifica quote e disponibilità GME.")
        else:
            st.rerun()
    now=utc_now();cutoff=closed_gas_day(now)
    archive=st.session_state.get(history.STATE,{})
    # Seed with the current validated window upon explicit history activation.
    current=st.session_state.get(STATE,{}).get((kind,segment))
    if current is not None:archive=history.retain(archive,current,now)
    st.session_state[history.STATE]=archive
    e=history.evidence(archive,kind,segment,cutoff)
    st.caption(f"Storico privato di sessione · {e['requested']}/{e['expected']} giorni richiesti · {e['windows']} finestre. Non equivale a giorni osservati.")
    if e["coverage"]:st.dataframe(e["coverage"],hide_index=True,width="stretch")
    if e["conflicting_days"]:st.caption(f"{e['conflicting_days']} edizioni ambigue escluse.")
    from .gme_history_validation import validate
    audit=validate(archive,kind,segment,now)
    st.caption(f"Validazione locale: {audit['status']} · {audit['invalid_windows']} finestre non valide · {audit['ambiguous_windows']} ambigue.")
    if audit["series"]:st.dataframe(audit["series"],hide_index=True,width="stretch")
    window=history.next_window(archive,kind,segment,cutoff)
    last_error=st.session_state.get("gme_backfill_error_at")
    cooling=last_error is not None and now-last_error<ERROR_TTL
    if window:
        st.caption("Prossima finestra: "+data_it(window[2])+" – "+data_it(window[3]))
        if st.button("Recupera prossima finestra",key="gme_history_"+kind+"_"+segment,
                     disabled=cooling or not network_allowed() or key in st.session_state):
            try:job=_submit(window,cutoff)
            except ValueError:
                st.session_state["gme_backfill_error_at"]=now
                st.warning("Richiesta non disponibile; verifica quote e accesso GME.")
            else:
                if job is not None:st.session_state[key]=(window,job)
                else:st.caption("Un’altra acquisizione GME è in corso.")
    else:st.caption("Finestra obiettivo già richiesta; eventuali misure mancanti restano mancanti.")
    st.caption(f"Giorni richiesti senza prezzo principale: {audit['requested_days_without_primary_price']}.")
    overlap=audit["retained_overlap"]
    if overlap["different_acquisition_cells"]:
        st.caption(f"Confronto copie sovrapposte: {overlap['changed_cells']} celle variate / {overlap['different_acquisition_cells']} con acquisizioni distinte. Non è lo storico completo delle revisioni.")
    from .gme_history_validation import next_repair
    repair_attempts=st.session_state.setdefault("gme_history_repair_attempts_v1",{})
    repair=next_repair(audit,kind,segment,now,repair_attempts)
    if audit["repair_candidates"]:
        st.caption("Verifica mirata delle finestre già richieste con prezzo principale mancante o conflitti. I parametri SRG accessori possono essere legittimamente assenti.")
        if repair:
            st.caption("Finestra da verificare: "+data_it(repair[2])+" – "+data_it(repair[3]))
            if st.button("Riprova finestra incompleta",key="gme_history_repair_"+kind+"_"+segment,
                         disabled=cooling or not network_allowed() or key in st.session_state):
                try:job=_submit(repair,cutoff)
                except (ValueError,RuntimeError):
                    repair_attempts[repair]=now
                    st.session_state["gme_backfill_error_at"]=now
                    st.warning("Verifica non riuscita; riprova dopo la pausa.")
                else:
                    if job is not None:
                        repair_attempts[repair]=now
                        st.session_state[key]=(repair,job)
                    else:st.caption("Un’altra acquisizione GME è in corso.")
                # Bound the session journal independently of archive retention.
                if len(repair_attempts)>2*history.MAX_WINDOWS:
                    for old in sorted(repair_attempts,key=repair_attempts.get)[:-2*history.MAX_WINDOWS]:
                        repair_attempts.pop(old)
        else:st.caption("Verifica mirata in pausa (12 ore per finestra).")
    st.caption("Nessuna persistenza o esportazione. La sessione conserva solo le finestre disponibili.")

def _panel_period(kind, segment, prefix, cutoff, day):
    spec = g.DATASETS[kind]
    ending = min(day or cutoff,cutoff)
    _,_,first,last = _window(kind,segment,ending,31 if kind in ("igi","prices","pun") else 7)
    if kind=="pun":
        first=max(first,g.PUN_FIRST_DAY)
        last=max(last,first)
    context = f"{prefix}_{kind}_{segment}" + (f"_{day.isoformat()}" if day else "")
    period = st.date_input("Periodo · "+FIELDS[spec.date_field].lower(),value=(first,last),
        min_value=g.PUN_FIRST_DAY if kind=="pun" else g.FIRST_DAY,max_value=cutoff,format="DD/MM/YYYY",key=context+"_period")
    if len(period)!=2 or not 0 <= (period[1]-period[0]).days < 31:
        st.caption("Seleziona un intervallo fino a 31 giorni.")
        return None
    return period


def panel(kind=None, *, prefix="gme", day=None, fixed_day=False):
    if kind is None:
        st.subheader("Mercato GME · gas ed elettricità")
        kind = st.selectbox("Dataset", tuple(k for k in g.DATASETS if k!="pun")+("pun",),
                            format_func=lambda k: g.DATASETS[k].label, key="gme_dataset")
    spec = g.DATASETS[kind]
    cutoff = g.pun_closed_day(utc_now()) if kind=="pun" else closed_gas_day(utc_now())
    segment = spec.segments[0]
    if len(spec.segments) > 1:
        segment = st.selectbox("Segmento", spec.segments, key=prefix+"_segment_"+kind)
    if g.api_configured():
        if fixed_day and day is not None:
            ending=min(day,cutoff)
            period=_window(kind,segment,ending,31 if kind in ("igi","prices","pun") else 7)[2:] if ending>=g.FIRST_DAY else None
        else:
            period = _panel_period(kind,segment,prefix,cutoff,day)
        if period:
            _automatic_sources(((kind,segment,*period),))
        item = snapshot(kind,segment,api_only=True)
        if item:
            _credit(item)
            if period:
                rows = tuple(row for row in item["rows"] if
                             period[0].isoformat() <= row[spec.date_field] <= period[1].isoformat())
                _results({**item,"rows":rows,"first":period[0] if kind=="pun" else max(period[0],item["first"]),
                          "last":period[1] if kind=="pun" else min(period[1],item["last"])},prefix=prefix,day=day)
        if kind == "pgr":
            st.caption("PGR indicato come inattivo nel manuale API.")
    else:
        st.info("Fonte API GME non configurata. Consulta gli esiti ufficiali.")
    if prefix == "gme" and kind in history.KINDS and _history_allowed():
        with st.expander("Storico GME · recupero progressivo"):
            _history_panel(kind,segment)
    if prefix == "gme":
        with st.expander("Fonti e quote"):
            if g.api_configured():
                from .gme_api import QUOTAS, session_client
                try:
                    quota = session_client().last_quota
                except ValueError:
                    quota = None
                if quota is not None:
                    counts,checked = quota
                    st.caption("Quote verificate alle "+local_time(checked))
                    st.dataframe([{"Quota":label,"Uso":counts[field][0],"Limite":counts[field][1]}
                                  for field,_,label in QUOTAS],hide_index=True,width="stretch")
            st.markdown(f"[Riferimento GME]({spec.source_url(segment)}) · "
                        f"[Manuale API]({g.MANUAL}) · [Condizioni GME]({g.TERMS})")


def _results(item, *, prefix, day=None):
    kind = item["kind"]
    spec = g.DATASETS[kind]
    rows = item["rows"]
    key = f"{prefix}_{kind}_{item['segment']}"
    if item.get("ambiguous"):
        st.warning("Osservazioni GME in conflitto: nessun valore di sintesi utilizzabile.")
        return
    if day is not None:
        day_col = spec.dates[-1]
        rows = [row for row in rows if row[day_col] == day.isoformat()]
    if not rows:
        st.info("Nessuna osservazione GME nel periodo selezionato.")
        return
    if kind=="pun":
        first,last=item["first"],item["last"]
        value=g.pun_mean(item,first,last)
        if value is not None:
            kpi_grid([("PUN Index GME · media oraria",value,g.EUR_MWH,
                       data_it(first)+" – "+data_it(last),2,"")])
        else:
            st.info("Media non disponibile: periodo orario incompleto.")
        with st.expander("Prezzi orari"):
            st.dataframe(pd.DataFrame(rows).rename(columns={"FlowDate":"Data","Hour":"Ora","Price":"€/MWh"}),hide_index=True,width="stretch")
        return
    if item["missing"]:
        st.caption(f"{item['missing']} misure assenti nell’estratto.")
    if kind != "curve" and spec.dimensions:
        scopes = sorted({tuple(row[field] for field in spec.dimensions) for row in rows},
                        key=lambda parts: tuple(part or "" for part in parts))
        def scope_label(parts):
            return " · ".join(part or FIELDS[field]+" non indicato" for field,part in zip(spec.dimensions,parts))
        if len(scopes)==1:
            scope=scopes[0]
            st.caption("Perimetro · "+scope_label(scope))
        else:
            if st.session_state.get(key+"_scope") not in scopes:st.session_state.pop(key+"_scope",None)
            scope=st.selectbox("Perimetro",scopes,format_func=scope_label,key=key+"_scope")
        rows = [row for row in rows if tuple(row[field] for field in spec.dimensions) == scope]
    fields = [field for field in spec.units if any(row[field] is not None for row in rows)]
    if not fields:
        st.info("Tutte le misure del perimetro sono assenti.")
    elif kind == "curve":
        selected = st.selectbox("Data di flusso", sorted({row["FlowDate"] for row in rows}, reverse=True),
                                key=key+"_curve_day")
        rows = [row for row in rows if row["FlowDate"] == selected]
        _curve(rows, key)
    elif day is not None and len(rows)>1:
        st.caption("Più pubblicazioni per il giorno e perimetro selezionati: consulta le date di sessione nel dettaglio. Nessuna sintesi arbitraria.")
    else:
        latest = rows[-1]
        main_field = PREFERRED.get(kind, "Price")
        highlights = {
            "prices": ("WeightedAveragePrice", "MaxPurchaseSRGPrice", "MinSaleSRGPrice"),
            "continuous": ("AveragePrice", "MWhVolumes"),
            "mgas": ("Price", "TotalVolumesMWh", "PurchasesTSO", "SalesTSO"),
            "mgs": ("Price", "Volumes", "SRGPurchases", "SRGSales"),
            "mpl": ("Price", "Volumes", "SRGVolumes"),
        }.get(kind, (main_field,))
        kpi_grid([(_label(field, spec, units=False), latest[field], spec.units[field] or "",
                   data_it(date.fromisoformat(latest[spec.date_field])) +
                   (" · unità non indicata" if spec.units[field] is None else ""), 3, "",
                   _price_change(item,latest,field,day,kind) if day is not None and "FlowDate" in spec.dates and spec.units[field]==g.EUR_MWH else None)
                  for field in highlights if latest[field] is not None])
        if day is None and len({row[spec.date_field] for row in rows}) == len(rows) and len(rows) > 1:
            field = st.selectbox("Serie", fields, index=fields.index(main_field) if main_field in fields else 0,
                                 format_func=lambda k: _label(k, spec), key=key+"_metric")
            _series(rows, spec, field, item, key)
    with st.expander("Osservazioni e provenienza", expanded=kind == "curve" or day is not None and len(rows)>1):
        st.dataframe(pd.DataFrame(rows).rename(columns={field: _label(field, spec) for field in rows[0]}),
                     hide_index=True, width="stretch")
        if item.get("request_id"):
            st.text("Richiesta GME · " + item["request_id"])
        if item["origin"] == "api":
            st.caption(f"Periodo richiesto {data_it(item['first'])} – {data_it(item['last'])} · data di pubblicazione assente nello schema.")
        st.caption("SHA-256 · " + item["sha"])
    if kind == "prices" and prefix == "gme":
        with st.expander("Stima dei prezzi di sbilanciamento"):
            selected = st.selectbox("Giorno gas", [row["FlowDate"] for row in reversed(rows)], key=key+"_calc_day")
            _valuation(item, date.fromisoformat(selected), key)


def _curve(rows, key):
    figure = go.Figure()
    for side, color in (("Acquisto", TEAL), ("Vendita", BLUE)):
        points = [row for row in rows if row["Type"].casefold() == side.casefold() and row["Volumes"] is not None]
        if points:
            figure.add_trace(go.Scatter(x=[float(row["Price"]) for row in points],
                                        y=[float(row["Volumes"]) for row in points],
                                        mode="markers", name=side, marker={"color": color}))
    if figure.data:
        figure.update_layout(template="plotly_dark", height=280, margin={"t": 16, "r": 16, "l": 48, "b": 50},
                             xaxis_title="Prezzo offerto (€/MWh)", yaxis_title="Volume (unità n.d.)")
        plot(figure, key+"_curve")


def _series(rows, spec, field, item, key):
    days = [date.fromisoformat(row[spec.date_field]) for row in rows]
    first, last = item.get("first", days[0]), item.get("last", days[-1])
    if (last - first).days > 3660:
        st.caption("Serie lunga. Seleziona un estratto più breve per il grafico.")
        return
    values = pd.Series([float(row[field]) if row[field] is not None else None for row in rows],
                       index=pd.to_datetime(days), dtype=float).reindex(pd.date_range(first, last, freq="D"))
    if values.notna().any():
        figure = mini_chart(values, _label(field, spec, units=False), "daily", spec.units[field] or "Unità n.d.", TEAL)
        figure.update_traces(mode="lines+markers", connectgaps=False)
        plot(figure.update_layout(height=280), key+"_series")


def _prices(day, *, include_extremes=False, kinds=("igi","prices"), diagnostics=None, as_of=None):
    as_of=as_of or utc_now()
    attempts=st.session_state.get(REFRESH_STATE,{}).get("attempts",{})
    fields = [("igi","Price","IGI · GME"),("prices","WeightedAveragePrice","Prezzo medio di remunerazione · GME")]
    if include_extremes:
        fields.extend(("prices",field,FIELDS[field]) for field in ("MaxPurchaseSRGPrice","MinSaleSRGPrice"))
    cards = []
    for kind, field, label in fields:
        if kind not in kinds:
            continue
        item = snapshot(kind,api_only=True)
        if not item:
            continue
        evidence=price_observation(item,attempts,day,as_of,kind,field)
        if evidence["value"] is None:
            if diagnostics is not None and evidence["status"] in ("ambiguous","outside_snapshot"):
                diagnostics.append((label,"perimetro ambiguo" if evidence["status"]=="ambiguous" else "copia fuori dalla fotografia temporale"))
            continue
        metadata=[evidence["product"],data_it(day),f"Acquisito {local_time(evidence['acquired'])}",
                  "Copia da aggiornare" if evidence["status"]=="stale" else None]
        if diagnostics is not None and evidence["d1_reason"]!="available":
            diagnostics.append((label,D1_REASONS[evidence["d1_reason"]]))
        cards.append((label,evidence["value"],g.EUR_MWH," · ".join(filter(None,metadata)),3,"",evidence["change"]))
    return cards


def _headline_windows(day, kinds=("igi","prices")):
    ending = min(day,closed_gas_day(utc_now()))
    return tuple(_window(kind,g.DATASETS[kind].segments[0],ending,31) for kind in kinds)


def overview_kpis(day, *, compact=False):
    if not g.api_configured():
        return
    st.markdown("**Prezzi gas**")
    _automatic_sources(_headline_windows(day))
    diagnostics=[]
    cards = _prices(day,include_extremes=True,diagnostics=diagnostics)
    if cards:
        primary=[r for r in cards if r[0] in ("IGI · GME","Prezzo medio di remunerazione · GME")]
        secondary=[r for r in cards if r[0] not in ("IGI · GME","Prezzo medio di remunerazione · GME")]
        if compact:
            if primary:kpi_grid(primary)
            if secondary:
                with st.expander("Prezzi di acquisto e vendita SRG"):
                    kpi_grid(secondary)
        else:kpi_grid(cards)
        st.caption("Fonte: " + g.SOURCE)
        if diagnostics:
            with st.expander("D−1 · dati non confrontabili"):
                st.caption("Giorno precedente: "+data_it(day-timedelta(days=1))+". Nessuna sostituzione con date diverse.")
                for label,reason in diagnostics:st.caption(label+" · "+reason+".")
    else:
        st.caption("Nessun prezzo GME disponibile per il giorno gas selezionato.")


def daily_context(period):
    """Pair a dated Italian operating readout with market evidence in the browser."""
    if not g.api_configured():
        return
    try:
        day = date.fromisoformat(period or "")
    except (TypeError,ValueError):
        return
    if not g.FIRST_DAY<=day<=closed_gas_day(utc_now()):
        return
    with st.expander("Prezzi GME del giorno gas · consultazione locale"):
        _automatic_sources(_headline_windows(day))
        cards = _prices(day)
        if cards:
            kpi_grid(cards)
            st.caption("Fonte: " + g.SOURCE)
        else:
            st.caption("Nessun prezzo GME disponibile per "+data_it(day)+".")


def _briefing_auto_allowed():
    # New automatic acquisitions are restricted to the private deployment
    # boundary; server secrets alone do not authorize a new public workflow.
    from .access import terna_session_allowed
    return g.api_configured() and terna_session_allowed()


def _acquire_briefing_prices(day, *, wait_budget=15., clock=utc_now, timer=monotonic):
    """Reuse the market worker and quota checks, only on explicit report launch.

    No queued duplicate requests. A bounded UI wait does not cancel an
    already submitted HTTP request; keep its handle for the existing market
    refresh path rather than pretending it completed or retrying it.
    """
    now=clock()
    if not _briefing_auto_allowed() or not network_allowed():
        return "disabled"
    cutoff=closed_gas_day(now)
    if not g.FIRST_DAY<=day<=cutoff:
        return "invalid_day"
    state=st.session_state.setdefault(REFRESH_STATE,{"attempts":{}})
    attempts=state["attempts"]
    deadline=timer()+wait_budget
    windows=tuple(_window(kind,g.DATASETS[kind].segments[0],day,31) for kind in ("igi","prices"))
    started=set()
    pending=state.get("working")
    if pending:
        window,job=pending
        if not job.done():
            return "busy"
        state.pop("working")
        _finished(window,job,attempts)
        if attempts[window][1]:
            return "failed"
    for _ in windows:
        window=_next_window(windows,_session_cache(),attempts,clock(),cutoff)
        if window is None:
            return "checked"
        if window[:2] in started or timer()>=deadline:
            return "bounded"
        started.add(window[:2])
        try:
            job=_submit(window,cutoff)
        except (ValueError,RuntimeError):
            attempts[window]=(clock(),"Acquisizione GME non riuscita.")
            return "failed"
        if job is None:
            return "busy"
        state["working"]=(window,job)
        done,_=wait((job,),timeout=max(0.,deadline-timer()))
        if not done:
            return "pending"
        state.pop("working")
        try:
            _finished(window,job,attempts)
        except RuntimeError:
            attempts[window]=(clock(),"Acquisizione GME non riuscita.")
            return "failed"
        if attempts[window][1]:
            return "failed"
    return "checked"


def briefing_prices(report_id, snapshot_data, *, fresh=False):
    """Render a separate local market sidecar, never pass it to the report model."""
    from .gme_briefing import remember,STATE as BRIEFING_STATE
    from .freshness import timestamp
    authorized=g.api_configured()
    if not authorized:
        from .gme_briefing import STATE as BRIEFING_STATE
        st.session_state.pop(BRIEFING_STATE,None)
        st.caption("Prezzi GME · API non configurata.")
        return
    try:
        day=date.fromisoformat(snapshot_data["gas_day"])
        as_of=timestamp(snapshot_data["captured_at"])
        if as_of is None:raise ValueError("Timestamp mancante")
        acquisition=None
        if fresh and report_id not in st.session_state.get(BRIEFING_STATE,{}) and _briefing_auto_allowed():
            with st.spinner("Verifica prezzi GME locali…"):
                acquisition=_acquire_briefing_prices(day)
            # This is a separate market observation, NOT a revision to the
            # already frozen public gas snapshot or its exported evidence.
            as_of=utc_now()
        data=remember(st.session_state,report_id,_session_cache(),
                      st.session_state.get(REFRESH_STATE,{}).get("attempts",{}),
                      day,as_of,fresh=fresh,authorized=authorized)
    except (ValueError,TypeError,KeyError,AttributeError):
        st.caption("Prezzi GME · fotografia non confrontabile.")
        return
    _render_briefing_prices(data,day)
    if acquisition in ("pending","busy","bounded"):
        st.caption("Verifica GME non completata entro il limite della consultazione. Genera un nuovo bollettino dopo il completamento del recupero.")
    elif acquisition=="failed":
        st.caption("Verifica GME non riuscita; eventuali copie precedenti restano identificate.")


def morning_prices(snapshot_data):
    """No new request, no retained sidecar, no public report mutation."""
    from .gme_briefing import project
    from .freshness import timestamp
    if not g.api_configured():
        st.caption("Prezzi GME · API non configurata.")
        return
    try:
        day=date.fromisoformat(snapshot_data["gas_day"])
        as_of=timestamp(snapshot_data["captured_at"])
        if as_of is None:raise ValueError("Timestamp mancante")
        data=project(_session_cache(),st.session_state.get(REFRESH_STATE,{}).get("attempts",{}),day,as_of)
    except (ValueError,TypeError,KeyError,AttributeError):
        st.caption("Prezzi GME · fotografia non confrontabile.")
        return
    _render_briefing_prices(data,day)


def _render_briefing_prices(data,day):
    st.markdown("**Prezzi GME del giorno gas · solo consultazione locale**")
    if data is None:
        st.caption("Nessuna copia GME conservata per questa analisi.")
        return
    st.caption("Fotografia prezzi separata · "+local_time(data["as_of"]))
    cards=[]
    messages=[]
    for row in data["rows"]:
        if row["value"] is None:
            detail={"missing":"non disponibile","ambiguous":"perimetro ambiguo",
                    "outside_snapshot":"copia acquisita dopo la fotografia o data non verificabile"}[row["status"]]
            messages.append(row["label"]+": "+detail+".")
            continue
        metadata=" · ".join(filter(None,(row["product"],data_it(day),"Acquisito "+local_time(row["acquired"]),
                   "Copia da aggiornare" if row["status"]=="stale" else None)))
        cards.append((row["label"],row["value"],g.EUR_MWH,metadata,3,"",row["change"]))
    if cards:kpi_grid(cards)
    for message in messages:st.caption(message)
    st.caption("Fonte: "+g.SOURCE+" · esclusi dalla sintesi AI e dagli export dell’analisi.")
    if messages or any(r["status"]=="stale" for r in data["rows"]):
        st.caption("Per aggiornare, genera un nuovo bollettino privato oppure consulta Mercato e previsioni.")


def assistant_prices(request, as_of, *, report_id, refresh=False):
    """Question-specific local readout; never reacquire when reading history."""
    key="assistant_gme_readouts_v1"
    saved=st.session_state.get(key,{})
    result=saved.get(report_id)
    if refresh and result is None:
        result=_assistant_price_readout(request,as_of)
        saved={**saved,report_id:result}
        st.session_state[key]=dict(list(saved.items())[-12:])
    st.markdown("**Prezzi GME richiesti · dati locali**")
    if result is None:
        st.caption("Nessuna copia dei prezzi conservata per questa analisi.")
    elif result["cards"]:
        kpi_grid(result["cards"])
        st.caption("Fonte: "+g.SOURCE+" · dati della risposta originale")
    if result is not None and result.get("message"):
        st.caption(result["message"])
    st.markdown("[Mercato e previsioni](/market)")


def _assistant_price_readout(request, as_of):
    if not g.api_configured():
        return {"cards":[],"message":"API GME non configurata."}
    requested=request.get("day")
    pun_cards=[]
    pun_message=""
    if "pun" in request.get("kinds",()):
        item=snapshot("pun",api_only=True)
        from .freshness import timestamp
        if item and (timestamp(item.get("acquired")) is None or timestamp(item["acquired"])>as_of):
            item=None
        end=g.pun_closed_day(as_of)
        first=last=None
        if request.get("pun_unsupported"):
            pun_message="PUN Index: indica un giorno o un mese concluso; confronto e altre granularità non supportati."
        elif request.get("pun_month"):
            from calendar import monthrange
            first=date.fromisoformat(request["pun_month"])
            last=first.replace(day=monthrange(first.year,first.month)[1])
        elif requested:
            first=last=date.fromisoformat(requested)
        elif item:
            candidates=sorted({date.fromisoformat(row["FlowDate"]) for row in item["rows"]},reverse=True)
            first=last=next((d for d in candidates if d<=end and g.pun_mean(item,d,d) is not None),None)
        if not pun_message:
            value=g.pun_mean(item,first,last) if first and last and last<=end else None
            if value is not None:
                period=data_it(first) if first==last else data_it(first)+" – "+data_it(last)
                pun_cards.append(("PUN Index GME · elettricità",value,g.EUR_MWH,
                    period+" · media oraria · acquisito "+local_time(item["acquired"]),2,""))
            else:
                pun_message="PUN Index GME non disponibile per il periodo completo. Acquisisci il dataset PUN in Mercato e previsioni."
        if not any(k in request.get("kinds",()) for k in ("igi","prices")):
            return {"cards":pun_cards,"message":pun_message}
    ending=date.fromisoformat(requested) if requested else closed_gas_day(as_of)
    if not g.FIRST_DAY<=ending<=closed_gas_day(as_of):
        return {"cards":pun_cards,"message":" ".join(filter(None,(pun_message,"La data richiesta non è un giorno gas concluso del periodo supportato.")))}
    kinds=tuple(kind for kind in ("igi","prices") if kind in request.get("kinds",()))
    # Price acquisition belongs to the market workspace. Only use the existing
    # validated session cache for explicitly requested GME readouts.
    cards=[]
    for kind in kinds:
        day=ending
        if not requested:
            item=snapshot(kind,api_only=True)
            field="Price" if kind=="igi" else "WeightedAveragePrice"
            latest=max((row["FlowDate"] for row in item["rows"]
                        if row["FlowDate"]<=ending.isoformat() and row[field] is not None),default=None) if item else None
            if latest:
                day=date.fromisoformat(latest)
        cards.extend(_prices(day,include_extremes=True,kinds=(kind,),as_of=as_of))
    return {"cards":pun_cards+cards,"message":" ".join(filter(None,(pun_message,"Nessun dato gas GME già acquisito per il periodo richiesto. Aggiorna i prezzi in Mercato e previsioni." if not cards else "")))}


def balancing(day):
    kinds = ("prices", "mgas", "mgs", "mpl")
    kind = st.selectbox("Prezzi e interventi SRG", kinds,
                        format_func=lambda key: g.DATASETS[key].label, key="gme_balance_kind")
    if kind == "mpl":
        st.caption("La ricerca usa le date di sessione. Gli esiti mostrati si riferiscono al giorno gas selezionato.")
    panel(kind, prefix="gme_balance", day=day,fixed_day=True)


def _valuation(item, day, key, balance=None):
    from .gme_analysis import estimate_prices, settlement_preview
    st.caption("Stima · articolo 5 TIB e CdR XCII §4.4.1. Per volumi title inferiori a 2.000 MWh servono i 30 giorni precedenti.")
    with st.form(key+"_valuation"):
        left, right = st.columns(2)
        volume = left.number_input("Volume STSP title verificato (MWh)", min_value=0., value=None)
        rate = right.number_input("Small adjustment pubblicato (%)", min_value=0., max_value=10., value=None)
        ordinary = st.checkbox("Regime ordinario applicabile al giorno gas")
        calculate = st.form_submit_button("Calcola stima")
    if not calculate:
        return
    if volume is None or rate is None:
        st.info("Inserisci volume title e percentuale pubblicata per il periodo.")
        return
    try:
        if balance is not None:
            priced, value = settlement_preview(item, balance, D(str(volume)), D(str(rate)), ordinary=ordinary)
        else:
            priced = estimate_prices(item["rows"], day, D(str(volume)), D(str(rate)), ordinary=ordinary)
    except ValueError as error:
        st.warning(str(error))
        return
    cards = [(label, priced[field], g.EUR_MWH, priced["method"], 3, "") for label, field in (
             ("Prezzo acquisto stimato", "buy"), ("Prezzo vendita stimato", "sell"))]
    if balance is not None:
        cards.append(("Importo teorico", value, "€", "IVA esclusa · registro invariato", 2, ""))
    kpi_grid(cards)


def settlement(balance):
    if g.api_configured():
        _automatic_sources((_headline_windows(balance.day)[1],))
    item = snapshot("prices", api_only=True)
    if not item or not any(row["FlowDate"] == balance.day.isoformat() for row in item["rows"]):
        return
    with st.expander("Stima economica con parametri GME"):
        _credit(item)
        _valuation(item, balance.day, "gme_settlement", balance)


def risk():
    from .gme_analysis import price_backtest,price_evt
    st.subheader("Rischio prezzo IGI")
    if _history_allowed():
        with st.expander("Storico IGI · recupero progressivo"):
            _history_panel("igi",g.DATASETS["igi"].segments[0])
    _automatic_sources((_headline_windows(closed_gas_day(utc_now()))[0],))
    item = snapshot("igi", api_only=True)
    if not item or not item["rows"]:
        st.info("Serie IGI in attesa di osservazioni validate.")
        return
    _credit(item)
    product = st.selectbox("Prodotto IGI", sorted({row["Product"] for row in item["rows"]}), key="gme_risk_product")
    if _history_allowed():
        from .risk_evt import diagnose
        from .gme_history_validation import validate
        archive=st.session_state.get(history.STATE,{})
        now=utc_now()
        audit=validate(archive,"igi",item["segment"],now)
        changes,expected=history.price_movements(archive,item["segment"],product,closed_gas_day(now)) if audit["status"]!="review" else ([],audit["expected_days"]-1)
        from .gme_empirical import evaluate
        with st.expander("Validazione empirica · storico IGI"):
            empirical=evaluate(archive,item["segment"],product,now)
            st.caption(f"{empirical['paired_test_changes']}/{empirical['test_calendar_days']} giorni di test confrontabili · calibrazione mobile di 180 giorni, senza dati futuri.")
            if empirical["status"]=="integrity_review":
                st.warning("Integrità storico da verificare: validazione sospesa.")
            elif empirical["metrics"] is None:
                st.caption("Campione insufficiente: almeno 144 variazioni nella finestra di calibrazione e 72 nel test.")
            else:
                m=empirical["metrics"]
                kpi_grid([
                    ("MAE · mediana storica",m["median_change_mae_eur_mwh"],g.EUR_MWH,"Test retrospettivo",3,""),
                    ("MAE · nessuna variazione",m["zero_change_mae_eur_mwh"],g.EUR_MWH,"Benchmark",3,""),
                    ("Copertura intervallo 80%",100*m["interval_coverage"],"%","Test retrospettivo",1,""),
                    ("Interval score",m["mean_interval_score_eur_mwh"],g.EUR_MWH,"Minore è meglio",3,""),
                ])
                st.caption(f"Violazioni inferiori: {m['below_interval']} · superiori: {m['above_interval']} · nessuna promozione automatica.")
            st.caption("Copie revisionabili, non vintage prospettici. Validazione locale, non backtest VaR/ES o segnale di trading.")
        with st.expander("Backtesting VaR / Expected Shortfall"):
            st.caption("IGI · variazioni avverse giornaliere · storico revisionabile, non perdite di portafoglio.")
            if st.button("Valida rischio di coda",key="igi_tail_backtest"):
                from .risk_backtest import evaluate as evaluate_tail
                result=evaluate_tail(archive,item["segment"],product,now)
                if result["status"]=="integrity_review":
                    st.warning("Integrità storico da verificare: validazione sospesa.")
                else:
                    rows=[]
                    for side,levels in result["sides"].items():
                        for level,r in levels.items():
                            uc=r["kupiec"] or {}
                            ind=r["christoffersen"] or {}
                            es=r["es_excess_diagnostic"] or {}
                            cc=r["conditional_coverage"] or {}
                            rows.append({"Direzione":"Acquisto" if side=="buy" else "Vendita",
                                "Confidenza":level+"%","Giorni":r["n"],"Violazioni":r["exceptions"],
                                "Attese":r["expected_exceptions"],"Stato":r["status"],
                                "Kupiec p":uc.get("p_value"),"Christoffersen p":ind.get("p_value"),
                                "Congiunto p":cc.get("p_value"),"ES ratio":es.get("excess_ratio")})
                    st.dataframe(rows,hide_index=True,width="stretch")
                    st.caption(f"Test: {result['test_start']} – {result['test_end']} · {result['minimum_training_changes']}/250 variazioni minime per calibrazione; {result['minimum_test_pairs']}/300 target minimi.")
                    st.caption("p-value soltanto come riferimento quando il campione lo consente. ES ratio descrittivo; N/D se supporto insufficiente. Nessuna certificazione.")
        with st.expander("Volatilità dinamica · EWMA / GARCH"):
            st.caption("Confronto locale a un giorno, su variazioni IGI consecutive. Nessuna selezione automatica.")
            if st.button("Confronta volatilità",key="igi_dynamic_volatility"):
                from .risk_volatility import evaluate as evaluate_volatility
                v=evaluate_volatility(archive,item["segment"],product,now)
                if v["status"]=="integrity_review":
                    st.warning("Integrità storico da verificare: analisi sospesa.")
                else:
                    st.caption(f"{v['common_targets']}/{v['test_days']} target comuni · {v['fit_failures']} fit non riusciti · minimo {v['minimum_contiguous_training']} variazioni consecutive per calibrazione.")
                    if v["models"] is None:
                        st.info("Campione comune insufficiente: confronto non valutabile.")
                    else:
                        st.dataframe([{"Modello":m,"QLIKE":r["qlike"],
                            "MSE varianza":r["variance_mse"],"Volatilità media (€/MWh)":r["mean_forecast_volatility"]}
                            for m,r in v["models"].items()],hide_index=True,width="stretch")
                        st.caption("Diagnostica di coda · descrittiva")
                        st.dataframe([{"Modello":m,"Direzione":side,"Confidenza":level+"%",
                                "Violazioni":r["exceptions"],"Attese":r["expected_exceptions"],
                                "Pinball":r["mean_pinball"],"Residuo ES":r["mean_es_excess_residual"]}
                                for m,metrics in v["models"].items()
                                for side,levels in metrics["tails"].items() for level,r in levels.items()],
                                hide_index=True,width="stretch")
                    latest=v["next_day"]
                    if latest["models"]:
                        st.caption("Volatilità candidata per "+latest["target"]+" · origine "+latest["origin"]+" · non promossa.")
                        st.dataframe([{"Modello":m,"Volatilità (€/MWh)":r["volatility_eur_mwh"]}
                            for m,r in latest["models"].items()],hide_index=True,width="stretch")
                    st.caption("QLIKE e MSE: minore è meglio. Media condizionale zero e code gaussiane; copie revisionabili, non vintage prospettici. Nessuna certificazione.")
        with st.expander("EVT · storico IGI acquisito"):
            st.caption(f"{len(changes)}/{expected} variazioni D−1 confrontabili · copie revisionabili, non vintage prospettici.")
            if audit["status"]=="review":st.warning("Integrità storico da verificare: stima EVT sospesa.")
            buy=diagnose(changes,expected=expected)
            sell=diagnose([-x for x in changes],expected=expected)
            st.caption("Acquisto: "+buy["status"]+" · Vendita: "+sell["status"])
            if buy["estimates"] or sell["estimates"]:
                st.json({"buy":buy,"sell":sell},expanded=False)
            else:st.caption("Nessuna stima EVT qualificata dai controlli esplorativi.")
    try:
        evt=price_evt(item,product)
        n=evt["observed_changes"]
        required=evt["buy_price_increase"]["minimum_observations"]
        if n<required:
            st.caption(f"EVT/POT · {n}/{required} variazioni giornaliere originali. Storico insufficiente: nessuna stima estrema.")
        else:
            with st.expander("Diagnostica EVT dei movimenti IGI"):
                st.json(evt,expanded=False)
        result = price_backtest(item, product)
    except ValueError as error:
        st.info(str(error))
        return
    kpi_grid([
        ("Variazione D−1 · 10° percentile", result["lower"], g.EUR_MWH, "Calibrazione", 3, ""),
        ("Variazione D−1 · 90° percentile", result["upper"], g.EUR_MWH, "Calibrazione", 3, ""),
        ("Errore assoluto medio D−1", result["mae"], g.EUR_MWH, "Verifica fuori campione", 3, ""),
    ])
    st.caption(f"{result['train_days']} variazioni di calibrazione · test dal {data_it(result['test_start'])} · "
               f"{result['covered_days']}/{result['test_days']} variazioni nel range.")
    st.caption("Verifica retrospettiva sulla copia acquisita. La fonte non espone le versioni storiche disponibili a ogni data.")


