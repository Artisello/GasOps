"""Read-only system status from existing, dated evidence. No provider or store I/O.

Coverage counts observable components, never a share of the physical balance.
Sectoral withdrawals, border flows, LNG and storage remain distinct perimeters.
"""
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from statistics import median

import pandas as pd
import json

from .gas_calendar import closed_gas_day, gas_day_bounds
from .italian_network import (applicable_observations, evidence_status, map_kpis, merge_observations,
                             point_metrics, validated_observations, verified_bindings)
from .italian_network_events import iip_events, verified_events
from .models import Agent, Kind, Run
from .source_health import session_health, stamp
from .entsog_publication import classify
from .indicator_qualification import covering_copies,scope_blockers
from .measure_qualification import CONSTITUENT_CHRONOLOGY_WARNING
from .temporal_provenance import closed_measure_chronology

BALANCE = (
    ("imports", "Importazioni", "supply"), ("lng", "Send-out GNL", "supply"),
    ("withdrawal", "Erogazione stoccaggi", "supply"), ("production", "Produzione nazionale", "supply"),
    ("conventional", "Domanda convenzionale", "outflow"), ("power", "Domanda termoelettrica", "outflow"),
    ("exports", "Esportazioni", "outflow"), ("injection", "Iniezione stoccaggi", "outflow"),
    ("linepack", "Δ linepack fisico", "outflow"),
)
ENTSOG = "https://transparency.entsog.eu/"


@dataclass(frozen=True)
class StatusPolicy:
    capacity_pct: float = 90
    deviation_pct: float = 30
    baseline_days: int = 28
    baseline_min_days: int = 14
    network_ttl_hours: float = 12
    inventory_ttl_hours: float = 24
    event_ttl_hours: float = 2

    def __post_init__(self):
        if not (0 < self.capacity_pct <= 200 and 0 < self.deviation_pct <= 1000
                and 3 <= self.baseline_min_days <= self.baseline_days <= 90
                and 0 < self.network_ttl_hours <= 168 and 0 < self.inventory_ttl_hours <= 168
                and 0 < self.event_ttl_hours <= 168):
            raise ValueError("Soglie diagnostiche non valide")


@dataclass(frozen=True)
class Coverage:
    valid: int = 0
    expected: int = 0


@dataclass(frozen=True)
class Measure:
    value: Decimal | None
    unit: str
    gas_day: date
    source_id: str
    source: str
    observed_at: datetime | None = None
    retrieved_at: datetime | None = None
    status: str = "unavailable"
    freshness: str = "unavailable"
    coverage: Coverage = field(default_factory=Coverage)
    scope: str = ""
    warnings: tuple[str, ...] = ()
    evidence_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class BalanceComponent:
    id: str
    label: str
    side: str
    measure: Measure


@dataclass(frozen=True)
class Attention:
    id: str
    category: str
    severity: str
    description: str
    rule: str
    threshold: Decimal | None
    observed_value: Decimal | None
    unit: str
    source_id: str
    observed_at: datetime | None
    retrieved_at: datetime | None
    infrastructure_id: str | None = None
    direction: str | None = None
    evidence_ids: tuple[str, ...] = ()
    baseline: Decimal | None = None
    baseline_n: int = 0
    deviation_details: dict = field(default_factory=dict)


@dataclass(frozen=True)
class OverviewStatus:
    gas_day: date
    gas_day_status: str
    active_gas_day: date
    last_completed_gas_day: date
    latest_observed_gas_day: date | None
    observed_at: datetime | None
    retrieved_at: datetime | None
    source_id: tuple[str, ...]
    source_status: str
    source_coverage: Coverage
    entry_flow_observed: Measure
    storage_level: Measure
    lng_sendout: Measure
    demand_actual: Measure
    demand_forecast: Measure
    active_events: tuple[dict, ...]
    quality_flags: tuple[str, ...]
    components: tuple[BalanceComponent, ...]
    attention: tuple[Attention, ...]
    source_health: tuple[dict, ...]
    event_coverage: Coverage
    hours: int
    reconcilable: bool = False
    balance_message: str = "Bilancio non riconciliabile con i dati disponibili"
    event_monitoring: dict = field(default_factory=dict)
    balance_diagnostics: dict = field(default_factory=dict)
    snapshot_id: str | None = None
    captured_at: datetime | None = None
    snapshot_scope: str | None = None
    snapshot_policy_id: str | None = None
    early_warning: dict = field(default_factory=dict)
    programmed_actual: dict = field(default_factory=dict)
    revision_reconciliation: dict = field(default_factory=dict)
    storage_intelligence: dict = field(default_factory=dict)
    operational_priorities: dict = field(default_factory=dict)
    cross_source_reconciliation: dict = field(default_factory=dict)
    indicator_qualifications: dict = field(default_factory=dict)
    qualification_schema: int | None = None
    acquisition_progress: dict = field(default_factory=dict)


def _stamp(value):
    try:
        return stamp(value) if value is not None else None
    except (ValueError, TypeError):
        return None


def _number(value):
    try:
        result = Decimal(str(value))
        return result if not isinstance(value, bool) and result.is_finite() and result >= 0 else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def _day(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(value)
    except (ValueError, TypeError):
        return None


def _missing(day, source_id, source, warning, *, unit="GWh/d", expected=1, scope=""):
    return Measure(None, unit, day, source_id, source, coverage=Coverage(0, expected),
                   scope=scope, warnings=(warning,))


def _network_measure(bindings, observations, snapshots, day, now, policy, code, label, *, network=None):
    records, values = [], []
    for binding in bindings:
        rows = applicable_observations(observations, binding.point_direction, day, "Physical Flow")
        if rows:
            values.append(rows[0].value)
            records.extend(rows)
    if not records:
        return _missing(day, code, label, "Nessun flusso valido nella copia disponibile", expected=len(bindings))
    points = {r.point_direction for r in records}
    latest = {point:covering_copies(snapshots,point,day,now) for point in points}
    confirmed = all(classify(r.indicator,r.publication_status)=="confirmed" for r in records)
    estimated = any(r.publication_status.casefold() == "estimated" for r in records)
    missing_points = len(values) < len(bindings)
    partial_response = any(scope_blockers(copies,day,("Physical Flow",)) for copies in latest.values())
    published = [_stamp(r.observed_at) for r in records]
    constituent_chronology_bad=any((r.observed_at and p is None) or
        closed_measure_chronology(day,now,r.retrieved_at,p) for r,p in zip(records,published))
    partial = missing_points or partial_response or not confirmed or constituent_chronology_bad
    failed = any(s.failed for copies in latest.values() for s in copies)
    dates = evidence_status(records, day, now, complete=not partial, current_day=closed_gas_day(now))
    stale = failed or now-dates["oldest"] > timedelta(hours=policy.network_ttl_hours)
    warnings = tuple(t for t, active in (("Copertura parziale dei punti mappati", missing_points),
        ("Risposta della fonte parziale", partial_response),
        ("Ultima copia valida · da aggiornare", stale), ("Aggiornamento non riuscito", failed),
        ("Pubblicazione provvisoria o stato non confermato", not confirmed),
        (CONSTITUENT_CHRONOLOGY_WARNING, constituent_chronology_bad)) if active)
    # Border imports use the existing map KPI; other directions/categories are
    # new balance components. Only physical-flow records date this measure.
    if network is not None:
        ids = {b.infrastructure_id for b in bindings}
        visible = tuple(i for i in network.infrastructure if i.id in ids)
        value = map_kpis(network, visible, observations, day)["entry_flow_gwh_d"]
    else:
        value = sum(values)
    return Measure(value, "GWh/d", day, code, label,
        min(published) if all(published) else None, dates["oldest"],
        "estimated" if estimated else "historical" if day < closed_gas_day(now) else "observed",
        "stale" if stale else "partial" if partial else "fresh", Coverage(len(values), len(bindings)),
        "Punti italiani mappati · perimetro parziale", warnings, tuple(sorted({r.source_id for r in records})))


def _inventory(state, platform, column, day, now, policy, *, unit="GWh/d", previous=False):
    code, label = "GIE:"+platform+":IT", "GIE "+platform
    saved = state.get(platform+"_IT", {})
    result = saved.get("result")
    absent = _missing(day, code, label, "Aggregato Italia non disponibile per il giorno gas", unit=unit, scope="Italia")
    if not result or result.get("scope") != "IT":
        return absent
    frame, acquired = result.get("frame"), _stamp(result.get("acquired"))
    if not isinstance(frame, pd.DataFrame) or column not in frame or "gas_day" not in frame:
        return absent
    if acquired is None or acquired > now:
        return absent
    dates = frame.gas_day.map(_day)
    targets = sorted({d for d in dates if d is not None and d<=day},reverse=True) if previous else (day,)
    for target in targets:
        matches = frame.loc[dates==target]
        candidates = {(_number(r.get(column)),str(r.get("status","non indicato"))) for _,r in matches.iterrows()}
        if len(candidates)>1 and not previous:
            return _missing(day, code, label, "Pubblicazioni giornaliere in conflitto", unit=unit, scope="Italia")
        if len(candidates)==1:
            value,status = next(iter(candidates))
            if value is not None and status!="N":
                break
    else:
        return absent
    acquired = _stamp(result.get("acquired_by_day",{}).get(target,acquired))
    if acquired is None or acquired>now:return absent
    if unit == "GWh/d" and target > closed_gas_day(now) and status != "E":
        return absent
    stale = bool(result.get("failed") or saved.get("error") or now-acquired > timedelta(hours=policy.inventory_ttl_hours))
    review_field="flow_review" if platform=="AGSI+" and column in ("withdrawal_gwh_d","injection_gwh_d") else "review"
    review=review_field in matches and bool(matches[review_field].fillna(True).any())
    # ALSI does not always publish status; absence must not imply confirmation.
    partial=review or status!="C" or target>closed_gas_day(now) or bool(result.get("no_observation"))
    warnings = tuple(t for t, active in (("Ultima copia valida · da aggiornare", stale),
        ("Giorno diverso dal bilancio selezionato", target != day),
        ("Aggiornamento non riuscito", bool(result.get("failed") or saved.get("error"))),
        ("Valore da verificare", review),("Stato di pubblicazione non confermato",status!="C"),
        ("Ultima richiesta senza osservazioni utilizzabili",bool(result.get("no_observation")))) if active)
    return Measure(value, unit, target, code, label, None, acquired,
        "estimated" if status == "E" else "historical" if target < closed_gas_day(now) else "observed",
        "stale" if stale else "partial" if partial else "fresh", Coverage(1, 1), "Italia · aggregato GIE", warnings)


def _demand(state, day, now, inspections, policy):
    from .live_sources import BUNDLES, validated_inspection
    bundle = state.get(BUNDLES, {}).get("daily")
    documentary=state.get("srg_documentary_daily")
    use_documentary=bool(documentary is not None and documentary.rows.period.eq(day.isoformat()).any())
    if use_documentary:bundle=documentary
    source_id, label = "ENTSOG:SRG:sectors", "ENTSOG · prelievi SRG"
    missing = lambda expected: _missing(day, source_id, label, "Prelievi settoriali SRG non disponibili",
                                        expected=expected,scope="SRG · tre aggregati")
    if (day > closed_gas_day(now) or bundle is None or bundle.origin.grain!="daily" or bundle.origin.url != ENTSOG or bundle.origin.archive
            or bundle.origin.kind not in (Kind.LIVE, Kind.HISTORICAL) or bundle.origin.retrieved_at > now):
        return tuple(missing(expected) for expected in (3,2,1)), None
    try:
        if use_documentary:
            from .quality import inspect
            checked=inspect(bundle,now)
        else:
            checked = validated_inspection(bundle, now, "daily", inspections=inspections)
    except (ValueError, TypeError, KeyError):
        return tuple(missing(expected) for expected in (3,2,1)), None
    frame, source = checked.usable, bundle.origin
    from .entsog_publication import srg_class,srg_chronology_verified
    flags=bundle.rows.loc[bundle.rows.period==day.isoformat(),"source_flag"]
    published=len(flags)==1 and srg_class(flags.iloc[0])=="confirmed"
    chronology=len(flags)==1 and srg_chronology_verified(flags.iloc[0])
    def measure(fields):
        if pd.Timestamp(day) not in frame.index or not set(fields) <= set(source.fields):
            return missing(len(fields))
        values = [_number(frame.loc[pd.Timestamp(day), f]) for f in fields]
        available=sum(v is not None for v in values)
        if not available:return missing(len(fields))
        from .temporal_provenance import srg_acquired
        retrieved=srg_acquired(flags.iloc[0] if len(flags)==1 else "",
                               state.get("srg_window_acquisitions",{}).get(day,source.retrieved_at),now)
        if retrieved is None or retrieved>now:return missing(len(fields))
        failed = state.get("operational_connections",{}).get("srg",{}).get("failed")
        stale=bool(failed or source.refresh_failed or now-retrieved > timedelta(hours=policy.network_ttl_hours))
        notes=("Perimetro SRG, non domanda nazionale certificata",)
        if not published:notes+=("Stato pubblicazione aggregati SRG non confermato",)
        if not chronology:
            from .measure_qualification import CONSTITUENT_CHRONOLOGY_WARNING
            notes+=(CONSTITUENT_CHRONOLOGY_WARNING,)
        if stale:notes+=("Ultima copia valida · da aggiornare",)
        if failed or source.refresh_failed:notes+=("Aggiornamento non riuscito",)
        # Keep the actual sector coverage even when the aggregate is withheld.
        # A sum of only the available sectors is not total SRG withdrawals.
        complete=available==len(fields)
        if not complete:notes+=("Copertura settoriale incompleta · totale non calcolato",)
        return Measure(sum(values) if complete else None, "GWh/d", day, source_id, label, source.published_at, retrieved,
            ("historical" if day < closed_gas_day(now) else "observed") if complete else "unavailable",
            "stale" if stale else "fresh" if complete and published and chronology else "partial",
            Coverage(available, len(fields)), "SRG · aggregati settoriali",
            notes, (bundle.fingerprint,))
    conventional = measure(("distribution_gwh", "industry_gwh"))
    power = measure(("power_gwh",))
    total = measure(("distribution_gwh", "industry_gwh", "power_gwh"))
    return (total, conventional, power), frame


def _forecast(state, day, now, policy):
    absent = _missing(day, "IGOR:forecast:SRG", "I.G.O.R. · previsione", "Nessuna previsione compatibile già calcolata")
    run = state.get("last_briefing") or state.get("last_run")
    if (not isinstance(run, Run) or run.source.archive or run.source.kind not in (Kind.LIVE, Kind.HISTORICAL)
            or run.source.url != ENTSOG or run.source.grain != "daily"
            or run.source.retrieved_at > now or run.started_at > now or run.finished_at and run.finished_at > now):
        return absent
    train_end = _day(run.source.latest_period)
    if train_end is None or train_end >= day:
        return absent
    result = run.results.get(Agent.FORECAST)
    if result is None:
        return absent
    points = result.values.get("forecast", {}).get("points", ())
    values = {_number(p.get("estimate")) for p in points if p.get("period") == day.isoformat()}
    if len(values) != 1 or None in values:
        return absent
    return Measure(next(iter(values)), "GWh/d", day, absent.source_id, absent.source,
        run.finished_at or run.started_at, run.source.retrieved_at, "estimated",
        "stale" if run.source.refresh_failed or now-run.source.retrieved_at > timedelta(hours=policy.network_ttl_hours) else "partial", Coverage(1, 1),
        "Prelievi SRG · stima I.G.O.R.", ("Stima da un bollettino già calcolato; perimetro SRG",), (run.id,))


def _event_records(network, state, interruptions, day, now, policy):
    from .data import ROME
    saved = state.get("italian_network_data_v1", {})
    from .event_recovery import scoped_attempt,failed_after
    journal=state.get("operational_acquisition",{})
    bindings = {b.point_direction:b for b in verified_bindings(network)}
    expected = set(bindings)
    attempts={point:attempt for point in sorted(expected) if (attempt:=scoped_attempt(journal,"interruptions:"+point,day,now))}
    copies = {}
    for item in (*interruptions,*saved.get("interruptions",{}).values()):
        at=_stamp(item.get("acquired"))
        point=item.get("point_direction")
        if point not in expected or not at or at>now or not item["first"]<=day<=item["last"]:
            continue
        prior=copies.get(point)
        if prior is None or at>prior["acquired"]:
            copies[point]={**item,"acquired":at}
        elif at==prior["acquired"]:
            # Equal acquisition timestamps cannot resolve contradictory copies.
            if item["records"]!=prior["records"] or prior.get("copy_conflict"):
                copies[point]={**prior,"records":(),"copy_conflict":True,"partial":True,"failed":bool(prior.get("failed") or item.get("failed"))}
            else:
                copies[point]={**prior,"partial":bool(prior.get("partial") or item.get("partial")),"failed":bool(prior.get("failed") or item.get("failed"))}
    from .event_recovery import point_diagnostics
    point_rows=point_diagnostics(network,journal,day,now,copies,ttl=timedelta(hours=policy.network_ttl_hours))
    complete={r["point_direction"] for r in point_rows if r["state"]=="complete"}
    stale={r["point_direction"] for r in point_rows if r["state"]=="stale"}
    missing_values=sum(r["unknown_quantities"] for r in point_rows)
    invalid_records=sum(r["invalid_records"] for r in point_rows)
    conflicts=sum("copy_conflict" in r["reasons"] for r in point_rows)
    start,stop=gas_day_bounds(day)
    iip_saved=state.get("gie_iip",{})
    iip_result=iip_saved.get("result")
    iip_state="unavailable"
    iip_records=None
    query_status="unavailable";query_received=None
    in_window=False
    today=now.astimezone(ROME).date()
    iip_attempt=scoped_attempt(journal,"iip",today,now)
    if iip_result:
        at=_stamp(iip_result.get("acquired"))
        a,z=_day(iip_result.get("request_from")),_day(iip_result.get("request_to"))
        # The active-message query uses civil dates; both ends of a gas day
        # must fall within the requested civil-date window.
        in_window=bool(a and z and a<=start.astimezone(ROME).date() and stop.astimezone(ROME).date()<=z)
        if not at or at>now:query_status="unavailable"
        elif iip_result.get("failed") or iip_saved.get("error") or now-at>timedelta(hours=policy.event_ttl_hours) or failed_after(journal,"iip",today,at,now):
            query_status="stale"
        elif not iip_result.get("pagination_verified") or iip_result.get("partial") is not False or iip_result.get("reported_total")!=len(iip_result["messages"]):
            query_status="partial"
        else:query_status="complete"
        if query_status=="complete" or query_status=="partial" and iip_result["messages"]:
            query_received=len(iip_result["messages"])
        iip_state="window_unverified" if not in_window and query_status in ("complete","partial") else query_status
        if iip_state=="complete" or iip_state=="partial" and iip_result["messages"]:
            iip_records=len(iip_result["messages"])
        unique={json.dumps(m,sort_keys=True,default=str):m for m in iip_result["messages"]}
        iip_result={**iip_result,"messages":list(unique.values())}
    iip,unresolved=iip_events(network,iip_result,day,day,now=now)
    historical=state.get("historical_iip_evidence")
    archived=()
    if historical and historical.get("historical_active_copy") and iip_state!="complete":
        archived,unknown=iip_events(network,historical,day,day,now=now)
        unresolved+=unknown
        # Current notices take precedence for the same source identity.
        # Older active-only editions cannot establish current active status.
        from .iip_view import project_messages
        current_ids={r["message_id"] for r in project_messages(iip_result["messages"])} if iip_result else set()
        archived=tuple(e for e in archived if e["source_id"] not in current_ids)
    from .italian_network_events import interruption_record_issue
    candidates=(r for point,item in copies.items() for r in item["records"]
                if not item.get("copy_conflict")
                and interruption_record_issue(r,bindings[point],item["acquired"],now) is None)
    events,withheld=verified_events(network,(*iip,*archived,*candidates),day,day,now)
    unresolved+=withheld+missing_values+invalid_records+conflicts
    # Positive notices are retained as documented evidence, not proof of
    # continuing live status. No national zero is inferred from this sample.
    events=tuple({**e,"monitoring_status":
        ("historical_copy" if e in archived else iip_state) if e["source"]=="GIE IIP" else
        "stale" if e["point_direction"] in stale else
        "complete" if e["point_direction"] in complete else "partial"} for e in events)
    if not copies and not archived and iip_state in ("unavailable","stale","window_unverified"):
        status="unavailable"
    elif complete==expected and expected and iip_state=="complete" and not unresolved:
        status="complete_mapped_scope"
    else:status="partial"
    monitoring={"status":status,"documented_count":len(events),
                "active_event_count":None,
                "entsog_queried":len(copies),"entsog_complete":len(complete),"entsog_expected":len(expected),
                "entsog_stale":len(stale),"entsog_attempted":len(attempts),"entsog_attempts":attempts,
                 "entsog_conflicting_copies":conflicts,"entsog_invalid_records":invalid_records,
                 "entsog_no_positive_records_returned":sum(r["response_evidence"]=="no_positive_records_returned" for r in point_rows),
                "entsog_target_day":day.isoformat(),
                "entsog_unattempted_in_journal":len(expected)-len(attempts),
                "entsog_points":point_rows,
                "iip_status":iip_state,"iip_received_records":iip_records,
                "iip_historical_documented":len(archived),
                "iip_historical_editions":len(historical.get("historical_editions") or [historical]) if historical and historical.get("historical_active_copy") else 0,
                "iip_window_covers_gas_day":in_window,
                "iip_historical_coverage_certified":False,
                "iip_required_from":start.astimezone(ROME).date().isoformat(),
                "iip_required_to":stop.astimezone(ROME).date().isoformat(),
                "iip_query_status":query_status,"iip_query_received_records":query_received,"iip_attempt":iip_attempt,
                "iip_request_from":iip_result.get("request_from") if iip_result else None,
                "iip_request_to":iip_result.get("request_to") if iip_result else None,
                "unresolved":unresolved,
                "limitation":"Eventi documentati nelle copie consultate; nessuna conclusione sul totale degli eventi attivi o sull’assenza di indisponibilità nazionali."}
    return events,Coverage(len(complete),len(expected)),unresolved,monitoring


def event_monitoring_label(status):
    data=status.event_monitoring
    if not data or data.get("status")=="unavailable":
        return "Monitoraggio eventi non disponibile"
    if data["status"]=="complete_mapped_scope":
        return "Copertura verificata nel perimetro mappato"
    return "Monitoraggio eventi parziale"

def _best_day(days, observations, demand_frame, state, now, closed, policy):
    """Latest day with at least 80% of the best observed same-day coverage."""
    if not days:
        return closed
    scores = dict.fromkeys(days,0)
    points = {(o.gas_day,o.point_direction) for o in observations if o.gas_day in scores
        and o.indicator=="Physical Flow" and o.value is not None
        and o.quality_status not in ("conflict","N/A","unaligned")}
    for day,_ in points:
        scores[day] += 1
    if demand_frame is not None:
        for stamp,row in demand_frame.iterrows():
            if stamp.date() in scores:
                scores[stamp.date()] += sum(pd.notna(row.get(field)) for field in ("distribution_gwh","industry_gwh","power_gwh"))
    for platform,column,unit in (("AGSI+","stock_twh","TWh"),("AGSI+","withdrawal_gwh_d","GWh/d"),("AGSI+","injection_gwh_d","GWh/d"),("ALSI","sendout_gwh_d","GWh/d")):
        for day in days:
            if _inventory(state,platform,column,day,now,policy,unit=unit).value is not None:
                scores[day] += 1
    best = max(scores.values())
    return max(day for day,score in scores.items() if 5*score>=4*best)


def build_status(network, snapshots, state, now, *, gas_day=None, interruptions=(), policy=None, health_store=None):
    """Normalize only evidence in memory; preserve missing values and timestamps."""
    if _stamp(now) is None:
        raise ValueError("Timestamp con fuso richiesto")
    policy = policy or StatusPolicy()
    closed = closed_gas_day(now)
    active = closed+timedelta(days=1)
    snapshots = tuple(sorted((s for s in snapshots if s.acquired <= now), key=lambda s: s.acquired))
    observations = validated_observations(network,merge_observations(snapshots),now,nonnegative=True)
    days = {o.gas_day for o in observations if o.indicator == "Physical Flow" and o.unit == "GWh/d" and o.gas_day is not None
            and o.gas_day <= closed and o.value is not None and o.quality_status not in ("conflict", "N/A", "unaligned")}
    inspections = {}
    (_, _, _), demand_frame = _demand(state, closed, now, inspections, policy)
    if demand_frame is not None:
        days.update(t.date() for t in demand_frame.index if t.date() <= closed and pd.notna(demand_frame.loc[t, "demand_gwh"]))
    for platform, column, unit in (("AGSI+", "stock_twh", "TWh"), ("AGSI+", "withdrawal_gwh_d", "GWh/d"), ("AGSI+", "injection_gwh_d", "GWh/d"), ("ALSI", "sendout_gwh_d", "GWh/d")):
        result = state.get(platform+"_IT", {}).get("result")
        if result and isinstance(result.get("frame"), pd.DataFrame) and "gas_day" in result["frame"]:
            candidates = sorted({d for d in result["frame"].gas_day.map(_day) if d is not None and d <= closed}, reverse=True)
            for candidate in candidates:
                if _inventory(state, platform, column, candidate, now, policy, unit=unit).value is not None:
                    days.add(candidate)
                    break
    latest_day = max(days, default=None)
    day = gas_day if gas_day is not None else _best_day(days,observations,demand_frame,state,now,closed,policy)
    if not isinstance(day, date) or isinstance(day, datetime) or day > active:
        raise ValueError("Giorno gas futuro o non valido")
    categories = {i.id:i.category for i in network.infrastructure}
    group = lambda category, direction: tuple(b for b in verified_bindings(network) if b.direction == direction
        and categories.get(b.infrastructure_id) == category
        and (category != "entry" or b.external_id.startswith("ITP-")))
    imports = _network_measure(group("entry", "entry"), observations, snapshots, day, now, policy,
        "ENTSOG:border-entry", "ENTSOG · frontiere", network=network)
    lng_gie = _inventory(state, "ALSI", "sendout_gwh_d", day, now, policy)
    lng_network = _network_measure(group("lng", "entry"), observations, snapshots, day, now, policy,
                                   "ENTSOG:LNG-entry", "ENTSOG · terminali GNL")
    lng = lng_gie if lng_gie.value is not None else lng_network
    exports = _network_measure(group("entry", "exit"), observations, snapshots, day, now, policy, "ENTSOG:border-exit", "ENTSOG · frontiere in uscita")
    storage = _inventory(state, "AGSI+", "stock_twh", day, now, policy, unit="TWh", previous=True)
    withdrawal = _inventory(state, "AGSI+", "withdrawal_gwh_d", day, now, policy)
    injection = _inventory(state, "AGSI+", "injection_gwh_d", day, now, policy)
    (demand, conventional, power), _ = _demand(state, day, now, inspections, policy)
    forecast = _forecast(state, day, now, policy)
    measures = {"imports": imports, "lng": lng, "withdrawal": withdrawal, "exports": exports,
        "conventional": conventional, "power": power, "injection": injection,
        "production": _missing(day, "MASE:daily", "MASE", "Serve un consuntivo energetico giornaliero Snam/Jarvis con perimetro dichiarato; MASE mensile non sostituisce il dato"),
        "linepack": _missing(day, "SNAM:physical-linepack", "Snam · misure fisiche", "Servono giacenze fisiche energetiche ai due estremi del giorno gas, stesso perimetro; linepack atteso e residuo contabile non sostituiscono le misure", unit="GWh")}
    failed_points = set(state.get("italian_network_data_v1", {}).get("failures", {}))
    for key, bindings in (("imports", group("entry", "entry")), ("lng", group("lng", "entry")), ("exports", group("entry", "exit"))):
        m = measures[key]
        if m.value is not None and m.source_id.startswith("ENTSOG:") and any(b.point_direction in failed_points for b in bindings):
            measures[key] = replace(m, freshness="stale", warnings=(*m.warnings, "Aggiornamento non riuscito · ultima copia valida"))
    imports, lng, exports = (measures[k] for k in ("imports", "lng", "exports"))
    # Keep both candidates even when the primary inventory measure is available.
    # A mapped entry/exit group is not an independently verified national total.
    def mapped_candidate(category,direction,source,label):
        bindings=group(category,direction)
        m=_network_measure(bindings,observations,snapshots,day,now,policy,source,label)
        if m.value is not None and any(b.point_direction in failed_points for b in bindings):
            m=replace(m,freshness="stale")
        return m
    if lng_network.value is not None and any(b.point_direction in failed_points for b in group("lng","entry")):
        lng_network=replace(lng_network,freshness="stale")
    from .cross_source import review as cross_source_review
    cross_source_reconciliation=cross_source_review(day,now,{
        "lng":(lng_gie,lng_network),
        "withdrawal":(withdrawal,mapped_candidate("storage","exit","ENTSOG:storage-exit","ENTSOG · stoccaggi uscita")),
        "injection":(injection,mapped_candidate("storage","entry","ENTSOG:storage-entry","ENTSOG · stoccaggi ingresso"))})
    components = tuple(BalanceComponent(key, label, side, measures[key]) for key, label, side in BALANCE)
    coverage = Coverage(sum(c.measure.value is not None for c in components), len(BALANCE))
    from .physical_balance import diagnostics
    balance_diagnostics=diagnostics(components,day,now=now)
    events, event_coverage, unresolved, monitoring = _event_records(network, state, interruptions, day, now, policy)
    findings, flags = [], []
    def finding(category, description, rule, source_id, *, value=None, threshold=None, unit="", observed=None,
                retrieved=None, infrastructure=None, direction=None, evidence=(), identity="", baseline=None, baseline_n=0, deviation_details=None):
        stable = sha256(f"{rule}|{source_id}|{day}|{infrastructure}|{direction}|{identity}".encode()).hexdigest()[:20]
        findings.append(Attention(stable, category, "info", description, rule, threshold, value, unit,
            source_id, observed, retrieved, infrastructure, direction, tuple(evidence), baseline, baseline_n, deviation_details or {}))
    if coverage.valid < coverage.expected:
        flags.append("balance:partial")
        finding("quality", f"{coverage.expected-coverage.valid} componenti del bilancio non disponibili", "missing_balance_components",
            "IGOR:coverage", value=Decimal(coverage.valid), threshold=Decimal(coverage.expected), unit="componenti")
    seen = set()
    for measure in (*measures.values(), storage, forecast):
        if measure.value is None:
            flags.append("missing:"+measure.source_id)
        elif measure.freshness == "stale" and measure.source_id not in seen:
            seen.add(measure.source_id)
            flags.append("stale:"+measure.source_id)
            age_hours=(now-measure.retrieved_at).total_seconds()/3600
            is_gie=measure.source_id.startswith("GIE:")
            ttl=policy.inventory_ttl_hours if is_gie else policy.network_ttl_hours
            failed_recent=is_gie and age_hours<=ttl
            finding("quality", measure.source+(" · aggiornamento fallito; copia ancora entro soglia" if failed_recent else " · copia non recente o aggiornamento fallito"),
                "refresh_failed_critical_source" if failed_recent else "stale_critical_source", measure.source_id,
                value=Decimal(str(age_hours)),
                threshold=None if failed_recent else Decimal(str(ttl)),
                unit="ore", observed=measure.observed_at, retrieved=measure.retrieved_at, evidence=measure.evidence_ids)
        if measure.value is not None and (measure.coverage.valid < measure.coverage.expected or measure.freshness=="partial"):
            flags.append("partial:"+measure.source_id)
    for binding in (*group("entry", "entry"), *group("lng", "entry")):
        point = point_metrics(observations, binding.point_direction, day, day)
        flow, ratio = point["values"].get("Physical Flow"), point["utilization_pct"]
        evidence = point["observations"]
        dates = evidence_status(evidence, day, now)
        meta = dict(observed=dates["published_oldest"], retrieved=dates["oldest"], infrastructure=binding.infrastructure_id,
                    direction=binding.direction, evidence=tuple(r.source_id for r in evidence))
        if ratio is not None and ratio > policy.capacity_pct:
            finding("capacity", binding.expected_label+" · utilizzo capacità oltre soglia", "capacity_utilization",
                "ENTSOG:"+binding.point_direction, value=ratio, threshold=Decimal(str(policy.capacity_pct)), unit="%", **meta)
        relevant = [s for s in snapshots if s.point_direction == binding.point_direction and s.first <= day <= s.last]
        if flow is None and relevant:
            finding("quality", binding.expected_label+" · flusso atteso non disponibile nella copia", "missing_expected_flow",
                "ENTSOG:"+binding.point_direction, retrieved=relevant[-1].acquired,
                infrastructure=binding.infrastructure_id, direction=binding.direction)
        baseline, baseline_evidence = [], []
        for n in range(1, policy.baseline_days+1):
            prior = applicable_observations(observations, binding.point_direction, day-timedelta(days=n), "Physical Flow")
            if prior:
                baseline.append(prior[0].value)
                baseline_evidence.extend(r.source_id for r in prior)
        latest=relevant[-1] if relevant else None
        current_flow=applicable_observations(observations,binding.point_direction,day,"Physical Flow")
        eligible=(day<=closed and binding.point_direction not in failed_points and latest is not None
                  and not latest.failed and not latest.partial and bool(current_flow)
                  and all(classify(r.indicator,r.publication_status)=="confirmed" for r in current_flow)
                  and (day<closed or all(now-r.retrieved_at<=timedelta(hours=policy.network_ttl_hours) for r in current_flow)))
        if flow is not None and eligible and len(baseline) >= policy.baseline_min_days and median(baseline) > 0:
            delta = 100*abs(flow-median(baseline))/median(baseline)
            if delta > policy.deviation_pct:
                meta["evidence"] = (*meta["evidence"], *baseline_evidence)
                from .anomaly_detection import assess
                details=assess(flow,baseline,relative_threshold=policy.deviation_pct) or {}
                direction_label="sopra" if flow>median(baseline) else "sotto"
                finding("deviation", binding.expected_label+f" · {direction_label} la mediana di {len(baseline)} giorni", "historical_median_deviation",
                    "ENTSOG:"+binding.point_direction, value=delta, threshold=Decimal(str(policy.deviation_pct)), unit="%",
                    baseline=median(baseline), baseline_n=len(baseline), deviation_details=details, **meta)
    for event in events:
        binding = next((b for b in network.bindings if b.point_direction == event.get("point_direction")), None)
        finding("event", event["source"]+" · evento associato a un’infrastruttura verificata", "verified_published_event",
            event["source"], value=event.get("value"), unit=event.get("unit") or "",
            observed=_stamp(event.get("observed_at")), retrieved=event["retrieved_at"], infrastructure=event["infrastructure_id"],
            direction=binding.direction if binding else None, evidence=(event["source_id"],), identity=event["source_id"])
    if monitoring["status"]=="unavailable":
        flags.append("events:unavailable")
    if monitoring["status"]!="complete_mapped_scope":
        flags.append("events:partial")
    if unresolved:
        flags.append("events:unresolved")
    iip_result = state.get("gie_iip", {}).get("result")
    if iip_result:
        acquired = _stamp(iip_result.get("acquired"))
        if acquired and acquired <= now and (iip_result.get("failed") or state.get("gie_iip", {}).get("error")
                or now-acquired > timedelta(hours=policy.event_ttl_hours)):
            flags.append("events:stale")
            finding("quality", "GIE IIP · copia degli avvisi non recente", "stale_critical_source", "GIE:IIP",
                value=Decimal(str((now-acquired).total_seconds()/3600)), threshold=Decimal(str(policy.event_ttl_hours)), unit="ore", retrieved=acquired)
    # Reuse the same bounded source window. No extra reads or network calls.
    from .early_warning import screen
    prev=day-timedelta(days=1)
    (prior_demand,prior_conventional,prior_power),_= _demand(state,prev,now,inspections,policy)
    def prior_network(category,direction,code,label,*,aggregate=False):
        bindings=group(category,direction)
        m=_network_measure(bindings,observations,snapshots,prev,now,policy,code,label,
                           network=network if aggregate else None)
        if m.value is not None and any(b.point_direction in failed_points for b in bindings):
            m=replace(m,freshness="stale")
        return m
    prior_lng=(_inventory(state,"ALSI","sendout_gwh_d",prev,now,policy)
               if lng.source_id=="GIE:ALSI:IT" else
               prior_network("lng","entry","ENTSOG:LNG-entry","ENTSOG · terminali GNL"))
    prior={"demand":prior_demand,"conventional":prior_conventional,"power":prior_power,
           "imports":prior_network("entry","entry","ENTSOG:border-entry","ENTSOG · frontiere",aggregate=True),
           "lng":prior_lng,"exports":prior_network("entry","exit","ENTSOG:border-exit","ENTSOG · frontiere in uscita")}
    withdrawal_history={d:_inventory(state,"AGSI+","withdrawal_gwh_d",d,now,policy)
                        for d in (day-timedelta(days=n) for n in range(1,8))}
    early_warning=screen(day,now,{**measures,"demand":demand},prior,withdrawal_history,
                         deviation_pct=policy.deviation_pct)
    from .programmed_actual import compare
    programmed_actual=compare(network,observations,snapshots,day,now,failures=failed_points,
                              ttl_hours=policy.network_ttl_hours,deviation_pct=policy.deviation_pct)
    from .revision_reconciliation import reconcile
    from .indicator_qualification import covering_copies
    history=tuple(s for s in state.get("entsog_revision_history",())
                  if s.first<=day<=s.last and s.acquired<=now
                  and (current:=covering_copies(snapshots,s.point_direction,day,now))
                  and s.acquired<current[0].acquired)
    revision_reconciliation=reconcile(network,(*snapshots,*history),day,now,failures=failed_points)
    revision_reconciliation["persistent_history"]=state.get("entsog_revision_history_diagnostics",
        {"status":"unavailable","copies":0,"points":0,"complete_history":False})
    from .storage_intelligence import analyze as storage_analyze
    storage_history={}
    for d in (day-timedelta(days=n) for n in range(8)):
        storage_history[d]={
            "stock":_inventory(state,"AGSI+","stock_twh",d,now,policy,unit="TWh"),
            "capacity":_inventory(state,"AGSI+","capacity_twh",d,now,policy,unit="TWh"),
            "fill":_inventory(state,"AGSI+","fill_pct",d,now,policy,unit="%"),
            "withdrawal":withdrawal if d==day else withdrawal_history[d],
            "injection":injection if d==day else _inventory(state,"AGSI+","injection_gwh_d",d,now,policy)}
    storage_intelligence=storage_analyze(day,now,storage_history)
    used = [m for m in (*measures.values(), storage, forecast) if m.value is not None]
    retrieved = [m.retrieved_at for m in used if m.retrieved_at]
    observed = [m.observed_at for m in used]
    start, stop = gas_day_bounds(day)
    from .operational_acquisition import acquisition_progress
    return OverviewStatus(day, "active" if day == active else "last_completed" if day == closed else "historical",
        active, closed, latest_day, min(observed) if observed and all(observed) else None, min(retrieved) if retrieved else None,
        tuple(sorted({m.source_id for m in used})), "unavailable" if not used else "stale" if any(m.freshness == "stale" for m in used) else
        "partial" if balance_diagnostics["qualified"] < coverage.expected else "observed", coverage, imports, storage, lng, demand, forecast,
        events, tuple(sorted(set(flags))), components, tuple(sorted(findings, key=lambda f: (f.category == "quality", f.id))),
        tuple(session_health(state,now,inspections=inspections,network=network,snapshots=snapshots,
                             interruptions=interruptions,store=health_store,gas_day=day,event_points=monitoring["entsog_points"])),
        event_coverage,int((stop-start).total_seconds()/3600),event_monitoring=monitoring,balance_diagnostics=balance_diagnostics,early_warning=early_warning,programmed_actual=programmed_actual,revision_reconciliation=revision_reconciliation,storage_intelligence=storage_intelligence,cross_source_reconciliation=cross_source_reconciliation,
        acquisition_progress=acquisition_progress(state.get("operational_acquisition",{}),now))
