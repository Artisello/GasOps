"""Session data quality, separate from the scheduled monitor and provider status."""
from datetime import date,datetime,timedelta
from math import isfinite
from decimal import Decimal as D
import pandas as pd
from .data import ROME
from .models import Kind
from .quality import inspect
from .bso_kpis import closed_gas_day
from .entsog import SOURCE as ENTSOG_SOURCE
from .freshness import temporal_evidence, LABELS as TEMPORAL_LABELS

# Diagnostic presentation windows, not supplier SLAs.
DAYS=14
TOL=D("0.000001")
STATE_LABELS={"Live":"Live · acquisizione recente","Cached":"Cached · copia recente",
    "Historical":"Historical · storico","Partial":"Partial · parziale","Stale":"Stale · da aggiornare",
    "Unavailable":"Non disponibile"}
STATE_LABELS.update(TEMPORAL_LABELS)


def finite(x):
    try:return x is not None and isfinite(float(x))
    except (ValueError,TypeError,OverflowError):return False


def stamp(x):
    if isinstance(x,str):x=datetime.fromisoformat(x)
    if not isinstance(x,datetime) or x.tzinfo is None:raise ValueError("Timestamp senza offset.")
    return x


def dates(end,n=DAYS):
    return [end-timedelta(days=i) for i in range(n-1,-1,-1)]


def months(end,n=6):
    out=[]
    d=end.replace(day=1)
    for _ in range(n):
        out.append(d)
        d=(d-timedelta(days=1)).replace(day=1)
    return out[::-1]


def row(label,scope,kind,values,expected,now,*,acquired=None,failed=False,review=False,
        age_limit=None,forecast=False,note="",attempt=None,period_limit=None,latest_override=None,counts=None,
        cache_ttl=timedelta(hours=12),cached=False):
    valid={d:v for d,v in values.items() if finite(v) and (period_limit is None or d<=period_limit)}
    latest=latest_override if latest_override is not None else max(valid,default=None)
    count=sum(d in valid for d in expected)
    expected_count=len(expected)
    if counts is not None:count,expected_count=counts
    age=(now.astimezone(ROME).date()-latest).days if latest else None
    at=stamp(acquired) if acquired is not None else None
    last_attempt=None
    if attempt:
        last_attempt=stamp(attempt["at"])
        if last_attempt>now:review=True
        if (at is None or last_attempt>=at) and attempt["status"]=="Da aggiornare":failed=True
        if (at is None or last_attempt>=at) and attempt["status"]=="Da verificare":review=True
    if at and at>now:
        status="Timestamp futuro"
        count=0
        latest=None
    elif failed:status="Aggiornamento fallito · ultimo dato" if latest else "Aggiornamento fallito"
    elif not latest or not count:status="Non disponibile nel periodo"
    elif age_limit is not None and (now-at>age_limit if forecast and at else age>age_limit.days if not forecast else True):
        status="Da aggiornare"
    elif count<expected_count or review:status="Da verificare"
    else:status="Copertura verificata"
    temporal=temporal_evidence(now=now,gas_day=latest,retrieved_at=at,current_day=period_limit,
        valid=count,expected=expected_count,failed=failed,partial=review or count<expected_count,cached=cached,
        ttl=cache_ttl)
    return {**temporal,"source":label,"scope":scope,"kind":kind,"status":status,"latest":latest.isoformat() if latest else None,
            "valid":count,"expected":expected_count,"acquired":at.isoformat() if at else None,
            "attempt":last_attempt.isoformat() if last_attempt else None,"note":note}


def observation_health(frame,first,last,now):
    """Report one coherent latest observation and independent window coverage.

    Historical rows and D-1 comparison copies may be older than the current
    observation. Their acquisition age is diagnostic, not current-data TTL.
    """
    from .gas_data import LABELS, _stamp
    if frame.empty:return row("Dati gas","Selezione","Non disponibile",{},dates(last,(last-first).days+1),now)
    interval=frame.time_basis.iloc[0]=="source_interval"
    # Never attach a timestamp from a different row to the selected value.
    # A missing or inconsistent publication timestamp does not invent a date.
    valid=frame.loc[frame.usable.astype(bool)].copy()
    candidates=[]
    temporal_issues=0
    for _,r in valid.iterrows():
        at=_stamp(r.retrieved_at)
        published=_stamp(r.observed_at)
        if at is None or at>now:
            temporal_issues+=1
            continue
        if published is not None and published>at:
            temporal_issues+=1
            published=None
        period=_stamp(r.period_from)
        day=period.astimezone(ROME).date() if interval and period else r.gas_day
        if day is not None and not pd.isna(day):
            candidates.append((day,at,published,r))
    # Prefer the most recent usable period, not the most recently downloaded
    # historical row. For intervals, prefer the latest actual start on ties.
    anchor=max(candidates,key=lambda x:(x[0],_stamp(x[3].period_from) or x[1],x[1]),default=None)
    at=anchor[1] if anchor else None
    published=anchor[2] if anchor else None
    latest=anchor[0] if anchor else None
    values={r.gas_day:float(r.value) for _,_,_,r in candidates if r.gas_day is not None and not pd.isna(r.gas_day)}
    acquisitions=[t for v in frame.retrieved_at if (t:=_stamp(v)) is not None and t<=now]
    comparisons=[t for v in frame.d1_retrieved_at if (t:=_stamp(v)) is not None and t<=now]
    oldest=min((*acquisitions,*comparisons),default=None)
    newest=max(acquisitions,default=None)
    oldest_age=now-oldest if oldest is not None else None
    failed=bool(frame.failed.any())
    if frame.provider.iloc[0]=="ENTSOG":
        from .entsog_publication import classify,summary
        classes=[classify(indicator,status) for indicator,status in zip(frame.indicator,frame.publication_status)]
        publication,publication_counts=summary(classes)
        confirmed=pd.Series([v in ("confirmed","not_applicable") for v in classes],index=frame.index)
    else:
        confirmed=frame.publication_status.map(lambda s:str(s).casefold() in ("confirmed","final","definitive","c","pubblicato"))
        publication="Confirmed" if confirmed.all() else "Non confermato"
        publication_counts=None
    review=bool(temporal_issues or frame.partial.any() or (~confirmed).any() or (~frame.usable.astype(bool)).any()
        or frame.quality_status.isin(("review","conflict","invalid_unit","incompatible_interval")).any())
    expected=dates(last,(last-first).days+1)
    label=frame.provider.iloc[0]+" · "+frame.entity_label.iloc[0]+" · "+LABELS.get(frame.indicator.iloc[0],frame.indicator.iloc[0])
    ttl=timedelta(hours=12 if frame.provider.iloc[0]=="ENTSOG" else 24)
    item=row(label,str(frame.scope.iloc[0] or frame.point_direction.iloc[0] or "Singolo impianto"),
        "Intervalli fonte" if interval else "Osservato",values,expected,now,acquired=at,failed=failed,review=review,
        counts=(len(candidates),len(frame)) if interval else None,latest_override=latest if interval else None,
        cache_ttl=ttl,
        note="Copertura dei record, non dei giorni senza eventi" if interval else "Giorni gas distinti; nessuna interpolazione")
    current=closed_gas_day(now) if frame.provider.iloc[0]=="ENTSOG" else now.astimezone(ROME).date()-timedelta(days=1)
    partial=review or item["valid"]<item["expected"] or bool(frame.cached.isna().any())
    window_from=min((t for v in frame.period_from if (t:=_stamp(v)) is not None),default=None)
    window_to=max((t for v in frame.period_to if (t:=_stamp(v)) is not None),default=None)
    temporal=temporal_evidence(now=now,gas_day=latest,retrieved_at=at,current_day=current,
        observed_at=published,published_at=published,
        period_from=_stamp(anchor[3].period_from) if anchor else None,
        period_to=_stamp(anchor[3].period_to) if anchor else None,
        valid=item["valid"],expected=item["expected"],cached=bool(anchor and not pd.isna(anchor[3].cached) and anchor[3].cached),
        failed=failed,partial=partial,ttl=ttl,publication_status=publication,
        historical=last<current)
    status=("Aggiornamento fallito · ultimo dato" if failed and at else "Aggiornamento fallito" if failed else
            "Da aggiornare" if temporal["stale"] else item["status"])
    return {**item,**temporal,"status":status,"state":temporal["data_status"],
        "failed":failed,"cache_age_hours":round(oldest_age.total_seconds()/3600,2) if oldest_age is not None else None,
        "oldest_acquired":oldest.isoformat() if oldest else None,
        "newest_acquired":newest.isoformat() if newest else None,
        "coverage_period":{"from":window_from.isoformat() if window_from else None,
                           "to":window_to.isoformat() if window_to else None},
        "timestamp_basis":"Ultima osservazione utilizzabile; acquisizione e pubblicazione della stessa riga",
        "timestamp_issues":temporal_issues,
        "coverage_basis":"record" if interval else "giorni gas",
        "refresh_error":"Aggiornamento non riuscito; ultima copia valida" if failed else None,
        "publication_counts":publication_counts,
        "response_partial":bool(frame.partial.any()),
        "publication_unresolved_rows":int((~confirmed).sum()),
        "revision_rows":int((frame.revision_count>1).sum()),"source_url":frame.source_url.iloc[0]}


def acquisition_diagnostic(now,*candidates):
    """Project existing attempts without treating stored observations as API probes."""
    from .freshness import timestamp
    from .public_data import DIAGNOSTIC_CODES, safe_http_status
    known={"acquired","partial","failed","cached","no_observation","review","completed_unverified","deferred"}
    options=[]
    for basis,record in candidates:
        if not isinstance(record,dict):continue
        at=timestamp(record.get("at"))
        if at is None or at>now:continue
        outcome=record.get("outcome")
        if outcome not in known:
            outcome=("failed" if record.get("failed") or record.get("status")=="Da aggiornare" else
                     "partial" if record.get("partial") else
                     "review" if record.get("status")=="Da verificare" else
                     "completed_unverified")
        code=record.get("reason_code")
        code=code if isinstance(code,str) and code in DIAGNOSTIC_CODES else None
        duration=record.get("duration_seconds")
        duration=float(duration) if type(duration) in (float,int) and finite(duration) and duration>=0 else None
        options.append((at,{"attempt":at.isoformat(),"attempt_basis":basis,"attempt_outcome":outcome,
                            "attempt_reason_code":code,"attempt_http_status":safe_http_status(record.get("http_status")),"attempt_duration_seconds":duration}))
    return max(options,key=lambda pair:pair[0])[1] if options else {
        "attempt":None,"attempt_basis":None,"attempt_outcome":"not_recorded",
        "attempt_reason_code":None,"attempt_http_status":None,"attempt_duration_seconds":None}


def point_attempt(state,point,day,now):
    # Journal records exact-day physical-flow coverage, not per-indicator probes.
    raw=state.get("operational_acquisition",{}).get("attempts",{}).get(point,{}).get(day.isoformat())
    if not isinstance(raw,(list,tuple)) or len(raw)<2 or type(raw[1]) is not bool:return acquisition_diagnostic(now)
    outcome="failed" if not raw[1] else "completed_unverified" if len(raw)>2 and raw[2] is True else "review"
    return acquisition_diagnostic(now,("point_physical_flow",{"at":raw[0],"outcome":outcome}))


def gas_health(frame,first,last,now,*,state=None):
    if frame.empty:return []
    from .gas_data import select
    rows=[]
    for key,group in frame.groupby(["provider","entity_key","indicator","unit","time_basis"],sort=False):
        visible=select(group,key[0],(key[1],),key[2],key[3],key[4],first,last)
        if visible.empty:
            label=group.provider.iloc[0]+" · "+group.entity_label.iloc[0]+" · "+str(group.indicator.iloc[0])
            rows.append({**row(label,str(group.scope.iloc[0] or group.point_direction.iloc[0] or "Singolo impianto"),
                "Osservato",{},dates(last,(last-first).days+1),now),"state":"Historical"})
        else:rows.append(observation_health(visible,first,last,now))
        if key[0]=="ENTSOG" and key[2]=="Physical Flow" and state is not None:
            point=group.point_direction.iloc[0]
            rows[-1].update(point_attempt(state,point,last,now))
        else:rows[-1].update(acquisition_diagnostic(now))
    return rows


def network_health(network,frame,snapshots,state,first,last,now,event_points=()):
    """Expected series come from verified bindings, even with an empty cache."""
    from collections import defaultdict
    from .entsog_network import INDICATORS
    from .entsog_publication import APPLICABLE,classify
    from .event_recovery import scoped_attempt
    from .gas_calendar import gas_day_bounds
    from .gas_data import LABELS,_stamp
    from .indicator_qualification import covering_copies,scope_blockers
    from .italian_network import verified_bindings

    groups=defaultdict(list)
    for obs in frame.itertuples(index=False):
        groups[obs.point_direction,obs.indicator].append(obs)
    copies=defaultdict(list)
    for copy in snapshots:
        if copy.acquired<=now and copy.page_manifest:copies[copy.point_direction].append(copy)
    event_by_point={r["point_direction"]:r for r in event_points}
    labels={item.id:item.name for item in network.infrastructure}
    journal=state.get("operational_acquisition",{})
    days=dates(last,(last-first).days+1)
    bounds={day:gas_day_bounds(day) for day in (*days,first-timedelta(days=1))}
    start,stop=bounds[last]
    rows=[]
    for binding in sorted(verified_bindings(network),key=lambda b:b.point_direction):
        point=binding.point_direction
        direction="Ingresso" if binding.direction=="entry" else "Uscita"
        history=journal.get("attempts",{}).get(point,{})
        latest_task=journal.get("request_attempts",{}).get(point,{})
        requested={day for day in days if
            (str(day) in history and (at:=_stamp(history[str(day)][0])) is not None and at<=now) or
            any(s.first<=day<=s.last for s in copies[point])}
        edition={day:covering_copies(copies[point],point,day,now) for day in days}
        for indicator in (*INDICATORS,"Interruptions"):
            capacity=indicator in INDICATORS[4:]
            events=indicator=="Interruptions"
            daily=not(capacity or events)
            slots=days if daily else [last]
            eligible={}
            capacity_values=set()
            received,published,qualified,comparable=set(),set(),set(),set()
            publication_confirmed,revision_complete=set(),set()
            reasons=set()
            for obs in groups[point,indicator]:
                if daily:
                    day=obs.gas_day
                    if day not in bounds or day<first:continue
                else:
                    day=last
                    a,z=_stamp(obs.period_from),_stamp(obs.period_to)
                    if a is None or z is None or a>=stop or z<=start:continue
                at=_stamp(obs.retrieved_at)
                if at is None or at>now:continue
                received.add(day)
                release=_stamp(obs.observed_at)
                confirmed=classify(indicator,obs.publication_status)
                dated=release is not None and release<=at
                begin,end=bounds[day]
                if dated and (indicator not in APPLICABLE or end<=release):published.add(day)
                if confirmed in ("provisional","missing","mixed","unknown"):reasons.add("publication_"+confirmed)
                if not obs.usable or obs.unit!="GWh/d":
                    reasons.add("value_or_interval_unverified")
                    continue
                if capacity and not (a<=start and z>=stop):
                    reasons.add("capacity_does_not_cover_full_gas_day")
                    continue
                if capacity:capacity_values.add(obs.value)
                if day not in eligible or at>eligible[day][0]:
                    eligible[day]=(at,release if dated else None,bool(obs.cached))
                scope_issues=scope_blockers(edition[day],day,(indicator,)) if daily else None
                fresh=now-at<=timedelta(hours=12)
                if obs.failed or obs.partial or not fresh:
                    reasons.add("copy_stale_or_partial")
                elif dated and confirmed in ("confirmed","not_applicable") and (
                        indicator not in APPLICABLE or day in published) and not events:
                    blockers=scope_issues if daily else scope_blockers(edition[day],day,(indicator,))
                    if blockers:reasons.update(blockers)
                    else:qualified.add(day)
                else:
                    reasons.add("publication_chronology_unverified")
                if daily and indicator in APPLICABLE and confirmed=="confirmed" and dated and day in published:
                    publication_confirmed.add(day)
                if daily and not scope_issues:
                    revision_complete.add(day)
                if daily and obs.delta_d1 is not None:
                    a,z=bounds[day-timedelta(days=1)]
                    if z-a==end-begin:comparable.add(day)

            if len(capacity_values)>1:
                eligible.clear()
                qualified.clear()
                reasons.add("ambiguous_capacity_intervals")
            if events:
                event=event_by_point.get(point,{})
                attempt=scoped_attempt(journal,"interruptions:"+point,last,now)
                copied=bool(event.get("acquired"))
                received={last} if copied else received
                at=_stamp(event.get("acquired"))
                eligible={last:(at,None,True)} if at and event.get("state")=="complete" else {}
                qualified=set(eligible)
                reasons.update(event.get("reasons",()))
                if attempt or copied:tried={last}
                else:tried=set()
                diagnostic=acquisition_diagnostic(now,("point_interruptions",attempt))
            else:
                tried=requested.intersection(slots)
                diagnostic=point_attempt(state,point,last,now)
                if latest_task.get("first","")<=str(last)<=latest_task.get("last",""):
                    diagnostic=acquisition_diagnostic(now,("point_multi_indicator",latest_task))
            count=len(eligible)
            if len(tried)<len(slots):reasons.add("request_not_recorded")
            if len(received)<len(slots):reasons.add("observation_not_returned")
            name=labels.get(binding.infrastructure_id,binding.expected_label)
            label=f"ENTSOG · {name} · {direction} · {LABELS.get(indicator,indicator)}"
            latest=max(eligible,default=None)
            acquired,released,cached=eligible.get(latest,(None,None,False))
            item=row(label,point,"Osservato" if daily else "Intervalli fonte",{},slots,now,
                     counts=(count,len(slots)),latest_override=latest,acquired=acquired,cached=cached,
                     failed=diagnostic["attempt_outcome"]=="failed",review=bool(reasons or len(qualified)<len(slots)),
                     note=("Giorni gas distinti" if daily else "Copertura del giorno gas nella finestra della fonte"))
            rows.append({**item,**diagnostic,"series_id":f"ENTSOG:{point}:{indicator}",
                         "point_direction":point,"indicator":indicator,"gas_day":str(last),
                         "state":item["data_status"],"published_at":released.isoformat() if released else None,
                         "coverage_basis":"giorni gas" if daily else "copertura giorno gas selezionato",
                         "requested":len(tried),"received":len(received),"validated":count,
                         "published":len(published) if not events else None,"qualified":len(qualified),
                         "comparable":len(comparable) if daily else None,
                         "confirmed_publication_days":len(publication_confirmed.intersection(eligible)) if daily and indicator in APPLICABLE else None,
                         "revision_scope_complete_days":len(revision_complete.intersection(eligible)) if daily else None,
                         "not_applicable":["flowStatus"] if indicator not in APPLICABLE else [],
                         "exclusion_reasons":sorted(reasons)})
    return rows


def _values(frame,field):
    # Reject ambiguous duplicates; dates normalized only from parsed data.
    grouped={}
    for idx,x in frame[field].items():
        d=pd.Timestamp(idx).date()
        if finite(x):grouped.setdefault(d,set()).add(float(x))
    return {d:next(iter(v)) for d,v in grouped.items() if len(v)==1}


def _bundle(state,key,now,field,label,scope,inspections=None):
    from .live_sources import BUNDLES,STATUS,validated_inspection
    bundle=state.get(BUNDLES,{}).get(key)
    daily=key=="daily"
    end=closed_gas_day(now) if daily else now.astimezone(ROME).date().replace(day=1)-timedelta(days=1)
    attempts=state.get(STATUS,{}).get("sources",{})
    attempt=attempts.get(key if daily else "arera" if field=="price_eur_mwh" else "eurostat")
    limit=end if daily else end.replace(day=1)
    default=dates(end) if daily else months(end)
    if bundle is None or bundle.origin.archive or bundle.origin.kind not in (Kind.LIVE,Kind.HISTORICAL) or bundle.origin.grain!=key:
        return row(label,scope,"Osservato",{},default,now,attempt=attempt,period_limit=limit)
    o=bundle.origin
    if field not in o.fields:
        return row(label,scope,"Osservato",{},default,now,attempt=attempt,period_limit=limit)
    provider=next((p for p in o.companions if field in p.fields),o)
    checked=validated_inspection(bundle,now,key,inspections=inspections)
    values={d:v for d,v in _values(checked.usable,field).items() if d<=limit}
    latest=max(values,default=None)
    # For monthly data, assess six periods ending at the latest received month,
    # and independently assess freshness against today's date.
    expected=default if daily or latest is None else months(latest)
    review=any(f.severity=="high" for f in checked.findings)
    flags=bundle.rows.get("source_flag")
    publication_fields={}
    if flags is not None and daily:
        recent=bundle.rows.loc[bundle.rows.period.isin([d.isoformat() for d in expected]),"source_flag"]
        review=review or recent.astype(str).str.contains("metadati_totale_discordante|metadati_mancanti|record_duplicati|versioni_in_conflitto").any()
        from .entsog_publication import srg_class,summary,srg_chronology_verified
        classes=[srg_class(r.source_flag) for r in bundle.rows.itertuples() if date.fromisoformat(r.period) in expected and date.fromisoformat(r.period) in values]
        if classes:
            publication,counts=summary(classes)
            review=review or any(c!="confirmed" for c in classes)
            verified=sum(srg_class(r.source_flag)=="confirmed" and srg_chronology_verified(r.source_flag)
                         for r in bundle.rows.itertuples() if date.fromisoformat(r.period) in expected and date.fromisoformat(r.period) in values)
            review=review or verified<len(classes)
            publication_fields={"publication_status":publication,"publication_counts":counts,
                                "qualified_publication_days":verified,"publication_chronology_expected":len(classes)}
    acquired=provider.retrieved_at
    if daily and latest is not None and flags is not None:
        from .temporal_provenance import srg_acquired
        selected=bundle.rows.loc[bundle.rows.period==latest.isoformat(),"source_flag"]
        if len(selected)==1:acquired=srg_acquired(selected.iloc[0],acquired,now)
    from .publication_refresh import monthly_cache_ttl
    ttl=timedelta(hours=12) if daily else monthly_cache_ttl(
        "arera" if field=="price_eur_mwh" else "eurostat",now,
        timedelta(hours=12 if field=="price_eur_mwh" else 8),latest.isoformat() if latest else None)
    return {**row(label,scope,"Osservato",values,expected,now,acquired=acquired,
               failed=provider.refresh_failed,review=review,cached=provider.cached,age_limit=timedelta(days=3 if daily else 93),
               attempt=attempt,period_limit=limit,cache_ttl=ttl,note="Finestra 14 giorni gas; metadati base verificati" if daily else "Ultimi 6 mesi disponibili; freschezza separata"),**publication_fields}


def _arera_health(state,now,inspections):
    from .source_hydration import PRICE_STATE,PRICE_BUNDLE
    from .live_sources import BUNDLES,STATUS
    prior=state.get(PRICE_BUNDLE)
    if prior is not None:
        previous={**state,BUNDLES:{**state.get(BUNDLES,{}),"monthly":prior}}
    else:previous=state
    original=_bundle(previous,"monthly",now,"price_eur_mwh","ARERA · CMEM,m","Italia",inspections)
    from .mensile import MONTHLY_PRICES
    end=(now.astimezone(ROME).date().replace(day=1)-timedelta(days=1)).replace(day=1)
    candidates=[]
    for price in (state.get(MONTHLY_PRICES),state.get(PRICE_STATE)):
        if price is None or price.source.retrieved_at>now:continue
        values={date.fromisoformat(k):v for k,v in price.rows.items() if date.fromisoformat(k)<=end}
        if values:candidates.append((max(values),price.source.retrieved_at,price,values))
    if not candidates:return original
    latest,at,prices,vals=max(candidates,key=lambda x:x[:2])
    if latest is None:return original
    # Compare actual eligible period and acquisition, not Eurostat's timestamp.
    at=prices.source.retrieved_at
    if original["latest"] and original["acquired"] and (latest.isoformat(),at)<(original["latest"],stamp(original["acquired"])):
        return original
    from .publication_refresh import monthly_cache_ttl
    return {**row("ARERA · CMEM,m","Italia","Osservato",vals,months(latest),now,
               acquired=at,cached=prices.source.cached,failed=prices.source.refresh_failed,
               cache_ttl=monthly_cache_ttl("arera",now,timedelta(hours=12),latest.isoformat()),
               attempt=state.get(STATUS,{}).get("sources",{}).get("arera"),
               age_limit=timedelta(days=93),period_limit=end,
               note="Serie ARERA indipendente dal bilancio Eurostat; ultimi 6 mesi disponibili"),
            "restored_from_cache":prices is state.get(PRICE_STATE)}


def _weather(state,now,kind):
    from .weather_source import STATE,enabled
    from .live_sources import STATUS
    forecast=kind=="forecast"
    today=now.astimezone(ROME).date()
    expected=dates(today+timedelta(days=7),7) if forecast else dates(today-timedelta(days=7))
    label="Open-Meteo · outlook" if forecast else "Open-Meteo · ERA5"
    item=state.get(STATE,{}).get(kind)
    if not enabled(state):
        return {**row(label,"Milano/Roma/Napoli","Previsione" if forecast else "Storico",{},expected,now),"status":"Disattivato"}
    if item is None:
        return row(label,"Milano/Roma/Napoli","Previsione" if forecast else "Storico",{},expected,now,
                   attempt=state.get(STATUS,{}).get("sources",{}).get("weather"))
    f=item["frame"]
    clean=f.loc[f["temperature_c"].map(finite)&f["hdd"].map(finite)]
    vals=_values(clean,"hdd")
    return row(label,"Milano/Roma/Napoli","Previsione" if forecast else "Storico",vals,expected,now,
               acquired=item["acquired"],failed=item["failed"],forecast=forecast,cached=bool(item.get("cached")),
               cache_ttl=timedelta(hours=6 if forecast else 24),
               age_limit=timedelta(hours=12) if forecast else timedelta(days=10),note="Temperatura e HDD entrambi presenti",
               period_limit=expected[-1])


def _inventory(state,now,platform,field,name):
    from .live_sources import STATUS
    attempt=state.get(STATUS,{}).get("sources",{}).get("agsi" if platform=="AGSI+" else "alsi")
    saved=state.get(platform+"_IT",{})
    r=saved.get("result")
    end=now.astimezone(ROME).date()-timedelta(days=1)
    expected=dates(end)
    vals={}
    review=False
    if r:
        f=r["frame"]
        if r["scope"]!="IT":raise ValueError("Perimetro inatteso.")
        vals=_values(f.set_index("gas_day"),field) if field in f else {}
        if "review" in f:review=bool(f.loc[f.gas_day.isin(expected),"review"].any())
    diagnostic=r.get("refresh_diagnostic",{}) if r else {}
    if platform=="ALSI" and not diagnostic:
        diagnostic=state.get("operational_acquisition",{}).get("connections",{}).get("alsi",{})
    if diagnostic.get("at") and (not attempt or diagnostic["at"]>=attempt["at"]):
        attempt={"at":diagnostic["at"],"status":"Da aggiornare" if diagnostic.get("failed") else
                 "Da verificare" if diagnostic.get("partial") else "Acquisito"}
    latest=max(vals,default=None)
    acquired=r.get("acquired_by_day",{}).get(latest,r["acquired"]) if r else None
    result=row(name,"Italia","Osservato",vals,expected,now,acquired=acquired,
               cache_ttl=timedelta(hours=24),
               failed=bool(saved.get("error") or (r and r["failed"])),review=review,cached=bool(r and r.get("cached")),
               age_limit=timedelta(days=3),attempt=attempt,period_limit=end,note="14 date pubblicabili; perimetro IT")
    missing=latest is None or latest<end
    if diagnostic.get("outcome") in ("no_observation","partial") and missing and not result["refresh_failed"]:
        result["publication_status"]="Ultimo giorno non restituito"
    source_key="agsi" if platform=="AGSI+" else "alsi"
    acquisition=state.get("operational_acquisition",{})
    history=acquisition.get("attempts",{}).get(source_key,{})
    result["coverage_gaps"]=[]
    for d in expected:
        if d in vals:continue
        attempt_day=history.get(str(d))
        at=stamp(attempt_day[0]) if attempt_day else None
        outcome=("not_attempted" if not attempt_day else "refresh_failed" if not attempt_day[1] else
                 "not_observed" if len(attempt_day)>=3 and not attempt_day[2] else "metric_missing")
        result["coverage_gaps"].append({"gas_day":str(d),"outcome":outcome,
                                        "last_attempt":at.isoformat() if at is not None and at<=now else None})
    recovery=acquisition.get(source_key+"_recovery",{})
    if recovery.get("active") is True:
        window=[history.get(str(d)) for d in expected]
        result["recovery"]={"active":True,"window_days":1 if recovery.get("window_days")==1 else 7,
                            "max_requests_per_cycle":2,
                            "unresolved_failed_days":sum(bool(v and not v[1]) for v in window),
                            "unobserved_attempted_days":sum(bool(v and v[1] and len(v)>=3 and not v[2]) for v in window),
                            "unattempted_days":sum(v is None for v in window)}
        result["note"]+=" · Recupero "+platform+" a finestre ridotte"
    if platform=="AGSI+":
        metrics={}
        for name,column in (("stock","stock_twh"),("withdrawal","withdrawal_gwh_d"),("injection","injection_gwh_d")):
            values={}
            confirmed={}
            if r and column in f and "gas_day" in f:
                usable=f.loc[f.status!="N"] if "status" in f else f
                usable=usable.loc[usable.gas_day.map(lambda d: (at:=stamp(r.get("acquired_by_day",{}).get(d,r["acquired"]))) is not None and at<=now)]
                values=_values(usable.set_index("gas_day"),column)
                flag="review" if name=="stock" else "flow_review"
                for d,group in usable.groupby("gas_day"):
                    if "status" in group and group.status.eq("C").all() and (flag not in group or not group[flag].fillna(True).any()) and group[column].map(finite).all() and d in values:
                        confirmed[d]=values[d]
            # Counts describe publications, not freshness or API reachability.
            metrics[name]={"available":sum(d in values for d in expected),
                           "confirmed":sum(d in confirmed and values.get(d)==confirmed[d] for d in expected),
                           "expected":len(expected)}
        result["metric_coverage"]=metrics
        from .agsi_flow_audit import audit_window
        result["flow_consistency_audit"]=audit_window(r,expected,now)
        result["note"]+=" · Erogazione "+str(metrics["withdrawal"]["available"])+"/"+str(len(expected))+" · iniezione "+str(metrics["injection"]["available"])+"/"+str(len(expected))
    result["refresh_outcome"]=diagnostic.get("outcome")
    from .public_data import DIAGNOSTIC_CODES, safe_http_status
    code=diagnostic.get("reason_code") or (r or {}).get("refresh_reason_code")
    result["refresh_reason_code"]=code if isinstance(code,str) and code in DIAGNOSTIC_CODES else None
    result["refresh_http_status"]=safe_http_status(diagnostic.get("http_status") if diagnostic.get("at") else (r or {}).get("refresh_http_status"))
    return result


def _terna_attempt(state,metric):
    from .terna_power import POWER_DIAGNOSTICS
    records=state.get(POWER_DIAGNOSTICS,{})
    return records.get("Actual Generation" if metric=="Thermal" else "Total Load") or records.get("OAuth")


def _terna(state,now,metric):
    from .live_sources import STATUS
    from .terna_power import latest_day,PREVIOUS_POWER,quantity_usable,expected_slot_counts
    scoped=_terna_attempt(state,metric)
    attempt=scoped or state.get(STATUS,{}).get("sources",{}).get("terna")
    end=latest_day(now); expected=dates(end)
    from .briefing_market_sources import CACHE
    from .terna_acceptance import SNAPSHOT
    candidates=(state.get("terna_power_v1",{}).get("power"),state.get(CACHE,{}).get("power"),state.get(SNAPSHOT),
                state.get(PREVIOUS_POWER,{}).get(metric))
    item=None; vals={}; rank=None
    # Compare independently validated session snapshots. Never combine vintages
    # or use an explicit historical lookup to re-date the current coverage.
    for candidate in candidates:
        if not candidate:continue
        try:
            acquired=stamp(candidate["acquired"])
            if acquired>now:continue
            groups={}
            for r in candidate["rows"]:
                if r.get("metric")!=metric:continue
                d=date.fromisoformat(r["gas_day"])
                if d in expected:groups.setdefault(d,[]).append(r)
            values={}
            for d,rows in groups.items():
                if len(rows)!=1:continue
                r=rows[0];slots=r["expected_slots"]
                if (quantity_usable(r) and type(slots) is int and type(r["valid_slots"]) is int
                        and slots in expected_slot_counts(d,metric) and r["valid_slots"]==slots
                        and finite(r["gwh"]) and r["gwh"]>=0):
                    values[d]=r["gwh"]
            score=(len(values),max(values,default=date.min),acquired)
            if rank is None or score>rank:
                item,vals,rank=candidate,values,score
        except (ValueError,TypeError,KeyError,AttributeError,OverflowError):
            continue
    restored=bool(item and state.get("terna_restored_observed_v1",{}).get("acquired")==item["acquired"])
    result=row("Terna · "+("generazione termica" if metric=="Thermal" else "fabbisogno"),"Italia · elettricità","Osservato",
               vals,expected,now,acquired=item["acquired"] if item else None,
               review=bool(not scoped and item and item.get("warning") and metric=="load"),age_limit=timedelta(days=3),
               attempt=attempt,period_limit=end,note="Giorni completi; D−2; aggregazione sul giorno gas sperimentale. "+("Generazione quartoraria × 0,25 (metodo empirico v1); esclusi aggregati senza metodologia verificabile." if metric=="Thermal" else "Fabbisogno: potenza integrata sugli intervalli."))
    if restored and vals:
        result["restored_from_cache"]=True
        result["retention_scope"]="private_ram_current_window"
    return result


def _acer(state,now):
    from .live_sources import STATUS
    from .acer_market import FIELDS
    r=state.get("acer_lng_result_v1")
    today=now.astimezone(ROME).date()
    # Report the full-row window and each individual series independently.
    # An absent benchmark must not backdate the EU assessment.
    by_day={}
    if r:
        for v in r.rows:
            d=date.fromisoformat(v["date"])
            if d>today:continue
            if d in by_day:raise ValueError("Date ACER duplicate.")
            by_day[d]=v
    expected=sorted(by_day)[-14:]
    kwargs=dict(acquired=r.acquired if r else None,failed=r.failed if r else False,
                cached=bool(r and r.cached),cache_ttl=timedelta(hours=24),
                age_limit=timedelta(days=4),attempt=state.get(STATUS,{}).get("sources",{}).get("acer"),
                period_limit=today)
    result=row("ACER · LNG","Europa","Osservato",
               {d:by_day[d]["eu"] for d in expected if all(finite(by_day[d].get(k)) for k in FIELDS)},
               expected,now,**kwargs,note="Copertura congiunta delle quattro serie; ultime 14 righe ricevute, non calendario atteso della fonte")
    series={}
    for field in FIELDS:
        item=row("ACER · "+field,"Europa","Osservato",
                 {d:by_day[d].get(field) for d in expected},expected,now,**kwargs)
        series[field]={k:item[k] for k in ("valid","expected","latest","status","data_status","partial","stale","refresh_failed")}
    result["metric_coverage"]=series
    result["coverage_basis"]="righe ricevute, quattro serie congiunte"
    return result


def session_health(state,now,*,inspections=None,network=None,snapshots=(),gas_rows=None,interruptions=(),store=None,
                   gas_day=None,event_points=()):
    if inspections is None:inspections={}
    if store is not None:
        from .source_hydration import hydrate
        state=hydrate(state,store,now,inspections=inspections)
    # The availability of a source is not its configured/connected status.
    adapters=[
        ("Eurostat · consumo","Italia",lambda:_bundle(state,"monthly",now,"demand_gwh","Eurostat · consumo","Italia",inspections)),
        ("ARERA · CMEM,m","Italia",lambda:_arera_health(state,now,inspections)),
        ("ENTSOG · prelievi","SRG",lambda:_bundle(state,"daily",now,"demand_gwh","ENTSOG · prelievi","SRG · tre aggregati",inspections)),
        ("GIE · AGSI+","Italia",lambda:_inventory(state,now,"AGSI+","stock_twh","GIE · AGSI+")),
        ("GIE · ALSI","Italia",lambda:_inventory(state,now,"ALSI","sendout_gwh_d","GIE · ALSI")),
        ("Terna · generazione termica","Italia",lambda:_terna(state,now,"Thermal")),
        ("Terna · fabbisogno","Italia",lambda:_terna(state,now,"load")),
        ("ACER · LNG","Europa",lambda:_acer(state,now)),
        ("Open-Meteo · ERA5","Proxy Italia",lambda:_weather(state,now,"era5")),
        ("Open-Meteo · outlook","Proxy Italia",lambda:_weather(state,now,"forecast"))]
    rows=[]
    from .live_sources import STATUS
    attempts=state.get(STATUS,{}).get("sources",{})
    journal=state.get("operational_acquisition",{}).get("connections",{})
    keys=("monthly","monthly","daily","agsi","alsi","terna","terna","acer","weather","weather")
    for (name,scope,fn),key in zip(adapters,keys,strict=True):
        try:rows.append(fn())
        except (ValueError,KeyError,AttributeError,TypeError,OverflowError,ArithmeticError,IndexError):
            rows.append({**row(name,scope,"Non verificato",{},[],now),"status":"Schema da verificare",
                         "note":"Formato sessione non riconosciuto; nessun valore presunto"})
        operational_key="srg" if key=="daily" else key
        records=[("manual_source_batch",attempts.get(key)),
                 ("operational_source_window",journal.get(operational_key))]
        if key=="monthly":
            provider="arera" if name.startswith("ARERA") else "eurostat"
            records=[("monthly_provider",attempts.get(provider)),
                     ("monthly_background",state.get("monthly_recovery",{}).get(provider))]
        if key in ("agsi","alsi"):
            platform="AGSI+" if key=="agsi" else "ALSI"
            saved=state.get(platform+"_IT",{})
            r=saved.get("result") or {}
            if saved.get("attempt_diagnostic"):
                # The manual batch may include other countries; a scoped attempt
                # must not inherit another country’s error.
                records=[entry for entry in records if entry[0]!="manual_source_batch"]
            records.append(("national_inventory_window",r.get("refresh_diagnostic")))
            if saved.get("attempted"):
                records.append(("national_inventory_request",{"at":saved.get("attempt_diagnostic",{}).get("at",saved["attempted"]),
                    "reason_code":saved.get("attempt_diagnostic",{}).get("reason_code",r.get("refresh_reason_code")),
                    "http_status":saved.get("attempt_diagnostic",{}).get("http_status",r.get("refresh_http_status")),
                    "outcome":"failed" if saved.get("outcome")=="failed" else
                              "no_observation" if saved.get("outcome")=="no_observation" or r.get("no_observation") else
                              "failed" if saved.get("error") or r.get("failed") else
                              "cached" if r.get("cached") else "completed_unverified"}))
        if key=="terna" and (scoped:=_terna_attempt(state,"Thermal" if name.endswith("termica") else "load")):
            records=[("terna_service",scoped)]
            rows[-1]["terna_service_diagnostic"]=scoped
        elif key in ("terna","acer"):
            at=state.get("terna_power_attempt_v1" if key=="terna" else "acer_lng_attempt_v1")
            if at:records.append(("dedicated_view_request",{"at":at,"outcome":"completed_unverified"}))
        if key=="terna":
            from .terna_recovery import ATTEMPTS,GATE,GATE_STATES
            if not _terna_attempt(state,"Thermal" if name.endswith("termica") else "load"):
                records.append(("terna_background",state.get(ATTEMPTS,{}).get("power")))
            gate=state.get(GATE,{})
            from .freshness import timestamp
            gate_at=timestamp(gate.get("at"))
            if gate.get("state") in GATE_STATES and gate_at is not None and gate_at<=now:
                rows[-1]["recovery_gate"]={"state":gate["state"],"at":gate_at.isoformat()}
        if key=="weather":
            from .weather_source import STATE
            weather=state.get(STATE,{})
            kind="era5" if name=="Open-Meteo · ERA5" else "forecast"
            at=weather.get("attempts",{}).get(kind) if "attempts" in weather else weather.get("attempted")
            if at:records.append(("weather_"+kind,{"at":at,"outcome":"completed_unverified"}))
        if key in ("acer","weather"):
            secondary_key="acer" if key=="acer" else "era5" if name.endswith("ERA5") else "forecast"
            records.append(("secondary_background",state.get("secondary_recovery",{}).get(secondary_key)))
        rows[-1].update(acquisition_diagnostic(now,*records))
        rows[-1]["series_id"]="core:"+name
        if name=="GIE · AGSI+":
            from .agsi_revisions import review as agsi_revision_review
            rows[-1]["flow_revision_review"]=agsi_revision_review(state.get("operational_acquisition",{}))
        from .source_hydration import HYDRATED
        restored_key={"Eurostat · consumo":"monthly","ENTSOG · prelievi":"daily","GIE · AGSI+":"AGSI+",
                      "GIE · ALSI":"ALSI","ACER · LNG":"acer","Open-Meteo · ERA5":"era5","Open-Meteo · outlook":"forecast"}.get(name)
        if restored_key and restored_key in state.get(HYDRATED,set()) and rows[-1]["valid"]:
            rows[-1]["restored_from_cache"]=True
        if rows[-1].get("restored_from_cache"):
            rows[-1]["note"]+=" · Recupero locale, non nuova acquisizione."
        if key=="terna" and not rows[-1]["valid"]:
            rows[-1]["note"]+=" · Nessun giorno valido nella finestra attesa; nessuna copia autorizzata disponibile in sessione o RAM."
    if network is not None or gas_rows is not None:
        from .gas_data import collect
        last=gas_day or closed_gas_day(now)
        first=dates(last)[0]
        try:
            frame=gas_rows if gas_rows is not None else collect(network,snapshots,state,now,first=first,last=last,interruptions=interruptions)
            entsog=frame.loc[frame.provider=="ENTSOG"]
            if network is not None:
                rows.extend(network_health(network,entsog,snapshots,state,first,last,now,event_points))
            else:
                rows.extend(gas_health(entsog,first,last,now,state=state))
            gie=frame.loc[(frame.provider!="ENTSOG")&~((frame.scope=="IT")&frame.infrastructure_id.isna())]
            end=now.astimezone(ROME).date()-timedelta(days=1)
            rows.extend(gas_health(gie,dates(end)[0],end,now,state=state))
        except (ValueError,KeyError,AttributeError,TypeError,ArithmeticError):
            rows.append({**row("Dati gas · mappa e Explorer","Punti verificati","Non verificato",{},[],now),
                         "status":"Schema da verificare","note":"Nessuna misura presunta",**acquisition_diagnostic(now)})
    return rows


def compare_srg(state,now):
    """Same publisher, same mapping, not independent source corroboration."""
    from .live_sources import BUNDLES
    b=state.get(BUNDLES,{}).get("daily")
    gas=state.get("terna_power_v1",{}).get("gas")
    if (b is None or not gas or b.origin.url!=ENTSOG_SOURCE or b.origin.archive
            or b.origin.kind not in (Kind.LIVE,Kind.HISTORICAL)
            or b.origin.grain!="daily" or "power_gwh" not in b.origin.fields):return []
    if b.origin.retrieved_at>now or stamp(gas["acquired"])>now:return []
    f=inspect(b,now).usable
    left=_values(f,"power_gwh")
    right=gas["gas"]
    end=closed_gas_day(now)
    out=[]
    for d,x in sorted(left.items()):
        if d>end or d.isoformat() not in right or not finite(right[d.isoformat()]):continue
        a,c=D(str(x)),D(str(right[d.isoformat()]))
        delta=c-a
        out.append({"day":d.isoformat(),"market_gwh":a,"power_context_gwh":c,"delta_gwh":delta,
                    "status":"Discordante" if abs(delta)>TOL else "Coincide",
                    "market_acquired":b.origin.retrieved_at.isoformat(),"context_acquired":gas["acquired"],
                    "market_sha":b.fingerprint,"review":bool(b.origin.refresh_failed or gas.get("failed") or gas.get("metadata_warning"))})
    return out[-90:]


CORE_SOURCES=("Eurostat · consumo","ARERA · CMEM,m","ENTSOG · prelievi","GIE · AGSI+","GIE · ALSI",
              "Terna · generazione termica","Terna · fabbisogno","ACER · LNG","Open-Meteo · ERA5","Open-Meteo · outlook")


def core_source_review(rows,now):
    """Conservative review of reported source windows, not API or operational acceptance.

    Each adapter defines its own calendar and grain. No pooled observation count,
    provider certification, or inference that a complete window is current.
    """
    from .freshness import timestamp
    result=[]
    for name in CORE_SOURCES:
        candidates=[r for r in rows if r.get("source")==name]
        if len(candidates)!=1:
            result.append({"source":name,"state":"not_evidenced","valid":None,"expected":None,
                           "latest":None,"acquired":None,"reasons":["duplicate_summary" if candidates else "missing_summary"]})
            continue
        r=candidates[0]
        v,e=r.get("valid"),r.get("expected")
        counts_ok=type(v) is int and type(e) is int and 0<=v<=e
        at=timestamp(r.get("acquired"))
        latest=r.get("latest")
        try:period_ok=isinstance(latest,str) and date.fromisoformat(latest).isoformat()==latest
        except ValueError:period_ok=False
        reasons=[]
        if not counts_ok:reasons.append("invalid_counts")
        elif not e:reasons.append("no_expected_window")
        elif v<e:reasons.append("incomplete_window")
        if at is None or at>now:reasons.append("acquisition_unverified")
        if not period_ok:reasons.append("period_unverified")
        if r.get("status")!="Copertura verificata":reasons.append("adapter_review")
        for field in ("partial","stale","refresh_failed"):
            if r.get(field) is not False:reasons.append(field+"_or_unverified")
        if r.get("data_status") not in ("Current","Cached","Historical"):reasons.append("temporal_state_unverified")
        attempt=timestamp(r.get("attempt"))
        if r.get("attempt_outcome") in ("failed","partial","review","no_observation") and (
                attempt is None or at is None or attempt>=at):
            reasons.append("latest_attempt_unresolved")
        if not counts_ok:state="not_evidenced"
        elif not v:state="unavailable"
        elif reasons:state="review"
        else:state="window_passed"
        result.append({"source":name,"state":state,"valid":v if counts_ok else None,
                       "expected":e if counts_ok else None,"latest":latest if period_ok else None,
                       "acquired":at.isoformat() if at is not None and at<=now else None,"reasons":reasons})
    counts={k:sum(r["state"]==k for r in result) for k in ("window_passed","review","unavailable","not_evidenced")}
    return {"schema_version":1,"rows":result,"counts":counts,"expected":len(CORE_SOURCES),
            "not_in_scope":["GME · mercato (verifica dedicata locale)","MASE · produzione (verifica dedicata)",
                            "Terna · MSD1 (verifica dedicata)"],
            "operational_certification":False,
            "limitation":"Finestre degli adattatori, non SLA né certificazione delle pubblicazioni. Copertura ACER sulle righe ricevute; finestre mensili e giornaliere non sommabili."}
