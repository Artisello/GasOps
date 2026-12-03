"""Bounded, read-only projection of existing gas observations. No provider I/O.

No new observation model or cache: map Snapshot/Observation, the ENTSOG desk
and parsed GIE frames remain authoritative. The returned frame drives every view.
"""
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from itertools import zip_longest
import json

import pandas as pd

from .data import ROME
from .entsog_network import INDICATORS, NAMES, parse_network, combine_results, as_snapshot
from .gas_calendar import closed_gas_day, gas_day_bounds
from .italian_network import merge_observations, validated_observations, verified_bindings, applicable_observations
from .italian_network_sources import (Snapshot, parse_point_page, coalesce_records, point_partial_reasons, page_manifest,
                                     parse_agsi, parse_alsi)
from .italian_network_events import parse_interruptions
from .source_health import finite, stamp

MAX_DAYS=92
MAX_ROWS=10000
MAX_EXPORT_ROWS=5000
MAX_CACHE_BYTES=8_000_000
MAX_CACHE_ENTRIES=96
# A 14-day recovery may produce fourteen exact-day pages per point.
# The independent page cap bounds CPU/I/O. A shared network byte budget
# avoids the old 375 kB fixed slice starving points with larger responses.
MAX_NETWORK_PAGES_PER_POINT=24
MAX_NETWORK_CACHE_BYTES=16_000_000
MAX_NETWORK_POINT_BYTES=2_000_000
LABELS={**NAMES,"Storage inventory":"Giacenza stoccaggi","LNG send-out":"Send-out GNL",
        "Interruptions":"Capacità interrotta pubblicata"}
GIE_INDICATORS={
    "AGSI+":(("stock_twh","Storage inventory","TWh","Giacenza stoccaggi"),
        ("capacity_twh","Storage working capacity","TWh","Capacità di stoccaggio"),
        ("fill_pct","Storage filling","%","Riempimento pubblicato"),
        ("injection_gwh_d","Storage injection","GWh/d","Iniezioni stoccaggi"),
        ("withdrawal_gwh_d","Storage withdrawal","GWh/d","Erogazioni stoccaggi"),
        ("injection_capacity_gwh_d","Storage injection capacity","GWh/d","Capacità di iniezione"),
        ("withdrawal_capacity_gwh_d","Storage withdrawal capacity","GWh/d","Capacità di erogazione")),
    "ALSI":(("sendout_gwh_d","LNG send-out","GWh/d","Send-out GNL"),
        ("inventory_gwh","LNG energy inventory","GWh","Giacenza GNL · energia"),
        ("inventory_1000m3_lng","LNG liquid inventory","10³ m³ LNG","Giacenza GNL · volume liquido"),
        ("dtmi_1000m3_lng","LNG maximum inventory","10³ m³ LNG","Giacenza massima dichiarata GNL"),
        ("dtrs_gwh_d","LNG reference send-out","GWh/d","Send-out di riferimento dichiarato"))}
LABELS.update({indicator:label for specs in GIE_INDICATORS.values() for _,indicator,_,label in specs})
MAP_STATE="italian_network_data_v1"
DESK_STATE="entsog_network_result_v1"
FIELDS=("provider","infrastructure_id","point_direction","indicator","value","unit","gas_day",
    "period_from","period_to","observed_at","retrieved_at","source_id","source_url","quality_status",
    "publication_status","cached","failed","partial","source","source_unit","source_period_from",
    "source_period_to","revisions","revision_count","entity_key","entity_label","direction","scope",
    "time_basis","usable","query_first","query_last","note","value_d1","delta_d1",
    "d1_gas_day","d1_source_id","d1_observed_at","d1_retrieved_at")


def _stamp(value):
    try:return stamp(value) if value is not None and not pd.isna(value) else None
    except (TypeError,ValueError):return None


def _day(value):
    if isinstance(value,datetime):return value.date()
    if isinstance(value,date):return value
    try:return date.fromisoformat(str(value))
    except ValueError:return None


def _json(value):
    def encode(v):
        if isinstance(v,(date,datetime)):return v.isoformat()
        if isinstance(v,Decimal):return str(v)
        raise TypeError("Metadato non serializzabile")
    return json.dumps(value,ensure_ascii=False,default=encode,sort_keys=True)


def _window(first,last,now):
    last=last or now.astimezone(ROME).date()
    first=first or last-timedelta(days=MAX_DAYS-1)
    if not isinstance(first,date) or not isinstance(last,date) or not 0<=(last-first).days<MAX_DAYS:
        raise ValueError("Seleziona da 1 a 92 giorni")
    return first,last


def _covering_entries(store,prefix,first,last,*,editions=2):
    """Allow a bounded older overlapping copy when the latest has holes."""
    grouped = {}
    for item in store.cached_entries(prefix,window=(first,last),limit=100):
        fields = item[0][len(prefix):].split(":")
        try:
            bounds = tuple(date.fromisoformat(d) for d in fields[:2])
        except ValueError:
            continue
        if len(bounds)==2:
            grouped.setdefault(bounds,[]).append(item)
    remaining = {first+timedelta(days=i):editions for i in range((last-first).days+1)}
    for (a,b),entries in grouped.items():
        covered = [d for d in remaining if a<=d<=b and remaining[d]>0]
        if covered:
            for day in covered:remaining[day]-=1
            yield from sorted(entries,key=lambda item:item[0].rsplit(":",1)[-1])


def _fair_entries(groups):
    for turn in zip_longest(*groups):
        yield from (part for part in turn if part is not None)


def _alsi_national_copies(store,now,first,last):
    """Independent bounded national read; a requested interval is not coverage.

    Include overlapping editions so a partial response cannot hide older
    observed days. Existing history merge selects per-day acquisitions.
    """
    prefix="alsi-public-range-v1:IT:"
    backup="alsi-public-range-backup-v1:IT:"
    entries=store.cached_entries(prefix,window=(first,last),limit=100)
    entries+=store.cached_entries(backup,window=(first,last),limit=100)
    entries+=[r for r in store.cached_entries("alsi-public-v2-IT",limit=1) if r[0]=="alsi-public-v2-IT"]
    entries=sorted(entries,key=lambda r:r[1],reverse=True)[:100]
    remaining=2_000_000
    items=[]
    for key,at,size in entries:
        acquired=_stamp(at)
        if acquired is None or acquired>now or size>remaining:continue
        raw=store.cached_bounded(key,max_bytes=remaining,fetched_at=at)
        if raw is None:continue
        remaining-=len(raw[1].encode("utf-8"))
        try:
            if key=="alsi-public-v2-IT":
                result=parse_alsi(raw[1],acquired,scope="IT",cached=True)
            else:
                a,z=map(date.fromisoformat,key.split(":")[2:4])
                result={**parse_alsi(raw[1],acquired,scope="IT",first=a,last=z,cached=True),"first":a,"last":z}
            if result["frame"].gas_day.between(first,last).any():
                items.append(("ALSI",None,"IT",result,False))
        except (ValueError,TypeError,KeyError,IndexError):
            continue
    return items


def cached_sources(store,network,now,first,last,*,inventory_platform=None,network_audit=None):
    """Bounded sequential reads: 16 MB network, 2 MB other when mapped,
    or 8 MB general without mapped points; national ALSI remains independent.
    Byte limits measure cumulative payload reads, not resident memory.
    """
    snapshots, inventories, interruptions, notices=[],[],[],[]
    if store is None:return snapshots,inventories,interruptions,notices
    bindings={} if inventory_platform else {b.point_direction:b for b in verified_bindings(network)}
    pages, desks={},{}
    platforms = ("agsi",) if inventory_platform=="AGSI+" else ("alsi",) if inventory_platform=="ALSI" else ("agsi","alsi")
    prefixes=tuple(f"{platform}-public-v2-" for platform in platforms)
    if not inventory_platform:
        prefixes+=("entsog-network-v1:","italian-map-interruptions-v1:","italian-map-gie-v1:")
    if "alsi" in platforms:
        inventories.extend(_alsi_national_copies(store,now,first,last))
    groups=[]
    for prefix in prefixes:
        groups.append([r for r in store.cached_entries(prefix,limit=MAX_CACHE_ENTRIES) if r[0]!="alsi-public-v2-IT"])
    if "agsi" in platforms:
        for series in ("agsi-public-range-v1","agsi-public-range-backup-v1"):
            groups.insert(0,list(_covering_entries(store,f"{series}:IT:",first,last)))
    points=[]
    audit=network_audit if network_audit is not None else {}
    for point in bindings:
        # Requested bounds are not evidence of observed days. Do not mark
        # days covered before parsing: newer partial windows can have holes.
        primary=store.cached_entries(f"italian-map-ops-v1:{point}:",window=(first,last),limit=100)
        review=store.cached_entries(f"italian-map-ops-review-v1:{point}:",window=(first,last),limit=100)
        # Stable tie order: page zero before later offsets of the same window.
        candidates=sorted(sorted((*primary,*review),key=lambda r:r[0]),key=lambda r:r[1],reverse=True)
        audit[point]={"candidate_pages":len(candidates),"metadata_limit_reached":len(primary)==100 or len(review)==100,
                      "selected_pages":min(len(candidates),MAX_NETWORK_PAGES_PER_POINT),
                      "candidate_bytes":sum(r[2] for r in candidates),
                      "selected_bytes":sum(r[2] for r in candidates[:MAX_NETWORK_PAGES_PER_POINT]),
                      "parsed_pages":0,"bytes_read":0,"byte_budget_skipped":0,
                      "byte_budget_skipped_bytes":0,"point_budget_skipped":0,"shared_budget_skipped":0,"page_size_skipped":0,
                      "invalid_pages":0,"unavailable_pages":0}
        points.append(candidates[:MAX_NETWORK_PAGES_PER_POINT])
    network_entries=MAX_NETWORK_PAGES_PER_POINT*len(points)
    batches=(("network",list(_fair_entries(points)),network_entries,MAX_NETWORK_CACHE_BYTES if points else 0),
             ("other",list(_fair_entries(groups)),MAX_CACHE_ENTRIES//4 if points else MAX_CACHE_ENTRIES,
              MAX_CACHE_BYTES//4 if points else MAX_CACHE_BYTES))
    remaining={family:budget for family,_,_,budget in batches}
    # Round-robin order gives every point an opportunity before subsequent
    # pages. Unused capacity remains shared instead of stranded in fixed slices.
    per_point=dict.fromkeys(bindings,MAX_NETWORK_POINT_BYTES)
    if any(len(entries)>limit for _,entries,limit,_ in batches) or any(r["candidate_pages"]>r["selected_pages"] or r["metadata_limit_reached"] for r in audit.values()):
        notices.append("Lettura cache limitata per fonte e punto. Lo storico resta disponibile nelle viste della fonte.")
    ranged_ops=("italian-map-ops-v1","italian-map-ops-review-v1")
    for family,(key,at,size) in ((family,item) for family,entries,limit,_ in batches for item in entries[:limit]):
        acquired=_stamp(at)
        parts=key.split(":")
        entry_audit=audit.get(parts[1]) if family=="network" else None
        if acquired is None or acquired>now:
            if entry_audit is not None:entry_audit["invalid_pages"]+=1
            continue
        available=min(2_000_000,remaining[family],per_point.get(parts[1],2_000_000) if family=="network" else 2_000_000)
        if size>available:
            if entry_audit is not None:
                entry_audit["byte_budget_skipped"]+=1
                entry_audit["byte_budget_skipped_bytes"]+=size
                if size>2_000_000:entry_audit["page_size_skipped"]+=1
                elif size>per_point[parts[1]]:entry_audit["point_budget_skipped"]+=1
                else:entry_audit["shared_budget_skipped"]+=1
            notices.append("Cache oltre il limite di lettura: sono disponibili altre estrazioni nelle viste della fonte.")
            continue
        try:
            if parts[0] in (*ranged_ops,"entsog-network-v1","italian-map-interruptions-v1"):
                a,z=date.fromisoformat(parts[2]),date.fromisoformat(parts[3])
                if z<first or a>last:continue
            elif parts[0]=="italian-map-gie-v1":
                a,z=date.fromisoformat(parts[4]),date.fromisoformat(parts[5])
                if z<first or a>last:continue
            cached=store.cached_bounded(key,max_bytes=available,fetched_at=at)
            if cached is None:
                if entry_audit is not None:entry_audit["unavailable_pages"]+=1
                continue
            text=cached[1]
            remaining[family]-=size
            if parts[0] in ranged_ops:
                per_point[parts[1]]-=size
                entry_audit["bytes_read"]+=size
                b=bindings.get(parts[1])
                if b is None:continue
                offset=int(parts[4])
                if offset not in (0,200,400):
                    entry_audit["invalid_pages"]+=1
                    continue
                page=parse_point_page(text,b,a,z,acquired,offset=offset,cached=True)
                pages.setdefault((parts[0],b.point_direction,a,z),{})[offset]=page
                entry_audit["parsed_pages"]+=1
            elif parts[0]=="entsog-network-v1":
                names=INDICATORS[:4] if parts[4:]==["flows"] else INDICATORS[4:] if parts[4:]==["capacity"] else INDICATORS
                result=parse_network(json.loads(text),parts[1],a,z,acquired,cached=True,requested=names)
                desks.setdefault((result.point,a,z),[]).append((names,result))
            elif parts[0]=="italian-map-interruptions-v1":
                if parts[1] in bindings:
                    interruptions.append(parse_interruptions(text,acquired,bindings[parts[1]],a,z,cached=True))
            elif parts[0]=="italian-map-gie-v1":
                matches=[b for b in network.bindings if b.mapping_confidence=="confirmed" and
                    (b.provider,b.operator_id,b.external_id)==tuple(parts[1:4])]
                if len(matches)!=1:continue
                b=matches[0]
                parser=parse_agsi if b.provider=="AGSI+" else parse_alsi
                result=parser(text,acquired,scope=b.external_id,first=a,last=z,cached=True)
                inventories.append((b.provider,b.infrastructure_id,b.external_id,{**result,"first":a,"last":z},False))
            elif parts[0] in ("agsi-public-range-v1","agsi-public-range-backup-v1","alsi-public-range-v1"):
                storage=parts[0].startswith("agsi")
                a,z=map(date.fromisoformat,parts[2:4])
                result=(parse_agsi if storage else parse_alsi)(text,acquired,scope=parts[1],first=a,last=z,cached=True)
                inventories.append(("AGSI+" if storage else "ALSI",None,parts[1],{**result,"first":a,"last":z},False))
            elif key.startswith(("agsi-public-v2-","alsi-public-v2-")):
                storage=key.startswith("agsi-")
                scope=key.rsplit("-",1)[1]
                if scope not in ("IT","EU","DE"):continue
                result=(parse_agsi if storage else parse_alsi)(text,acquired,scope=scope,cached=True)
                inventories.append(("AGSI+" if storage else "ALSI",None,scope,result,False))
        except (ValueError,TypeError,KeyError,IndexError):
            if entry_audit is not None:entry_audit["invalid_pages"]+=1
            notices.append("Un’estrazione in cache non ha superato la validazione ed è stata esclusa.")
    for (edition,point,a,z),group in pages.items():
        records=coalesce_records([r for p in group.values() for r in p["records"]])
        reasons=point_partial_reasons(group,records)
        if edition=="italian-map-ops-review-v1" and not reasons:reasons=("response_under_review",)
        snapshots.append(Snapshot(point,tuple(records),a,z,min(p["acquired"] for p in group.values()),
                                  True,False,bool(reasons),partial_reasons=reasons,
                                  page_manifest=page_manifest(group),acquisition_mode="cache_or_incomplete"))
    for group in desks.values():
        result=group[0][1] if len(group)==1 else combine_results(group)
        snapshots.append(as_snapshot(result,network))
    if bindings:
        from .entsog_bulk import cached_snapshots
        bulk=cached_snapshots(store,network,first,last,now)
        snapshots.extend(bulk)
        snapshots.extend(cached_snapshots(store,network,first,last,now,detailed=True))
        for key in bindings:
            audit[key]["bulk_flow_days"]=sorted({str(o.gas_day) for s in bulk if s.point_direction==key
                for o in s.records if o.gas_day is not None and first<=o.gas_day<=last})
    return snapshots,inventories,interruptions,list(dict.fromkeys(notices))


def _base(**values):
    return {**dict.fromkeys(FIELDS),"cached":None,"failed":False,"partial":False,
            "usable":False,"revision_count":0,"revisions":"[]",**values}


def _daily_interval(start,stop):
    if not start or not stop:return None
    day=start.astimezone(ROME).date()
    return day if gas_day_bounds(day)==(start,stop) else None


def _inventory_rows(items,network,now,first,last):
    output=[]
    lookup={i.id:i for i in network.infrastructure}
    for provider,identifier,scope,result,failed in sorted(items,key=lambda i:_stamp(i[3].get("acquired")) or datetime.min.replace(tzinfo=now.tzinfo)):
        acquired=_stamp(result.get("acquired"))
        frame=result.get("frame")
        if acquired is None or acquired>now or not isinstance(frame,pd.DataFrame) or result.get("scope")!=scope:continue
        specs=[spec for spec in GIE_INDICATORS.get(provider,()) if spec[0] in frame]
        if not specs or "gas_day" not in frame:continue
        entity=provider+":"+str(identifier or scope)
        label=lookup[identifier].name if identifier else {"IT":"Italia","EU":"Unione europea","DE":"Germania"}.get(scope,scope)+" · aggregato GIE"
        a=_day(result.get("first")) or min((_day(d) for d in frame.gas_day if _day(d)),default=first)
        z=_day(result.get("last")) or max((_day(d) for d in frame.gas_day if _day(d)),default=last)
        national_alsi=provider=="ALSI" and not identifier and scope=="IT"
        if not national_alsi:
            output=[r for r in output if not (r["entity_key"]==entity and r["retrieved_at"]<acquired and a<=r["gas_day"]<=z)]
        for _,r in frame.iterrows():
            day=_day(r.gas_day)
            if day is None or not first<=day<=last:continue
            row_at=_stamp(result.get("acquired_by_day",{}).get(day,acquired)) if national_alsi else acquired
            if row_at is None or row_at>now or row_at>acquired:continue
            if national_alsi:
                if any(v["entity_key"]==entity and v["gas_day"]==day and v["retrieved_at"]>row_at for v in output):continue
                output=[v for v in output if not (v["entity_key"]==entity and v["gas_day"]==day and v["retrieved_at"]<row_at)]
            for field,indicator,unit,_ in specs:
                value=Decimal(str(r[field])) if finite(r[field]) and r.get("status")!="N" else None
                review=bool(r.get("review",False))
                output.append(_base(provider=provider,infrastructure_id=identifier,entity_key=entity,entity_label=label,
                    scope=scope,indicator=indicator,value=value,unit=unit,gas_day=day,retrieved_at=row_at,
                    source_id=scope,source=result.get("source"),source_url=result.get("source_url"),
                    quality_status="review" if review else "valid" if value is not None else "N/A",
                    publication_status=r.get("status") or "Non indicato",cached=result.get("cached"),
                    failed=bool(failed or result.get("failed")),partial=bool(result.get("partial")),
                    time_basis="publisher_day",usable=value is not None,query_first=a,query_last=z,
                    note="Giorno pubblicato dalla fonte; orari e data di pubblicazione non forniti."))
    return output


def cached_national_inventory(store, platform, now):
    """Italy inventory shared by the operational, briefing and analytics views."""
    from .balancing_cockpit import inventory_state
    from .gas_calendar import closed_gas_day
    from .operational_acquisition import HISTORY_DAYS, journal
    day = closed_gas_day(now)
    _,rows,_,_ = cached_sources(store,None,now,day-timedelta(days=HISTORY_DAYS-1),day,
                                inventory_platform=platform)
    state = inventory_state({"inventory":rows},{},None,history=True)
    result = state.get(platform+"_IT",{}).get("result")
    if result and not result["frame"].empty:
        source = "agsi" if platform=="AGSI+" else "alsi"
        health = journal(store).get("connections",{}).get(source,{})
        return {**result,"failed":bool(result["failed"] or health.get("failed")),
                "refresh_diagnostic":health}
    return None


def source_context(network,bundled,state,now,*,store=None,first=None,last=None,interruptions=()):
    """Load existing evidence once for readers sharing the same bounded window."""
    first,last=_window(first,last,now)
    saved=state.get(MAP_STATE,{})
    network_audit={}
    cached,inventory,events,notices=cached_sources(store,network,now,first,last,network_audit=network_audit)
    snapshots=[*bundled,*cached,*saved.get("snapshots",{}).values()]
    desk=state.get(DESK_STATE)
    if desk is not None:
        try:snapshots.append(as_snapshot(desk,network))
        except (ValueError,TypeError,KeyError):notices.append("Estrazione ENTSOG della sessione non valida: esclusa.")
    snapshots=[s for s in snapshots if s.acquired<=now and s.first<=last and s.last>=first]
    for provider in ("AGSI+","ALSI"):
        for scope in ("IT","EU","DE"):
            source=state.get(provider+"_"+scope,{})
            if source.get("result"):inventory.append((provider,None,scope,source["result"],bool(source.get("error"))))
    for (provider,eic),result in saved.get("facilities",{}).items():
        bindings=[b for b in network.bindings if b.provider==provider and b.external_id==eic and b.mapping_confidence=="confirmed"]
        if len(bindings)==1:
            inventory.append((provider,bindings[0].infrastructure_id,eic,result,provider+":"+eic in saved.get("failures",())))
    from .entsog import cached_windows
    from .operational_sources import cached_iip
    context={"iip":cached_iip(store,now),"snapshots":snapshots,"inventory":inventory,
             "interruptions":[*interruptions,*events,*saved.get("interruptions",{}).values()],
             "srg":cached_windows(store,first,last,now) if store is not None else (),
             "notices":notices,"first":first,"last":last,"entsog_cache_audit":network_audit}
    context["revision_store"]=store
    context["revision_network"]=network
    return event_context_for_day(context,store,network,min(last,closed_gas_day(now)),now)


def entsog_cache_audit(context,network,journal,day,now,*,days=14):
    """Distinguish journal success from currently projected observations.

    The retained candidates are bounded, so an omitted day is not proof of
    absent provider data or of absent cache payloads.
    """
    if not 1<=days<=92:raise ValueError("Invalid audit window")
    first=max(context["first"],day-timedelta(days=days-1))
    last=min(day,context["last"])
    merged=merge_observations(context["snapshots"])
    rows=[]
    for b in sorted(verified_bindings(network),key=lambda b:b.point_direction):
        key=b.point_direction
        history=journal.get("attempts",{}).get(key,{})
        records=[o for o in merged if o.point_direction==key and o.indicator=="Physical Flow"
                 and o.quality_status=="valid" and o.value is not None and o.value>=0
                 and o.gas_day is not None and first<=o.gas_day<=last and o.retrieved_at<=now]
        numeric={str(o.gas_day) for o in records}
        expected={str(first+timedelta(days=i)) for i in range((last-first).days+1)}
        journal_observed={d for d in expected if len(history.get(d,()))>=3
                          and history[d][1] is True and history[d][2] is True}
        rows.append({"point_direction":key,"label":b.expected_label,
                     **context.get("entsog_cache_audit",{}).get(key,{}),
                     "expected_days":len(expected),"projected_days":sorted(numeric),
                     "journal_observed_days":sorted(journal_observed),
                     "journal_observed_not_projected":sorted(journal_observed-numeric),
                     "missing_projected_days":sorted(expected-numeric)})
    from .entsog_bulk import diagnostics as bulk_diagnostics
    return {"version":1,"checked_at":now.isoformat(),"first":str(first),"last":str(last),
            "scope":"Bounded cache projection, not provider or revision certification",
            "bulk_flow_attempts":bulk_diagnostics(network,journal,day,now),
            "recent_flow_attempts":bulk_diagnostics(network,journal,day,now,window_days=1),
            "bulk_indicator_attempts":bulk_diagnostics(network,journal,day,now,detailed=True),
            "limits":{"network_bytes":MAX_NETWORK_CACHE_BYTES,"point_bytes":MAX_NETWORK_POINT_BYTES,
                      "pages_per_point":MAX_NETWORK_PAGES_PER_POINT,"page_bytes":2_000_000},
            "points":rows,"expected":sum(r["expected_days"] for r in rows),
            "projected":sum(len(r["projected_days"]) for r in rows),
            "journal_observed_not_projected":sum(len(r["journal_observed_not_projected"]) for r in rows),
            "notices":context.get("notices",[])}


def event_context_for_day(context,store,network,day,now):
    """Retarget only the bounded event read to the actual selected gas day.

    Never re-date cache evidence. Keep existing range copies, including tied
    contradictory records for the status engine to withhold. Historical IIP
    editions are positive documentary evidence, not proof of absence.
    """
    from .operational_sources import cached_iip_for_day
    from .event_recovery import cached_interruptions
    if context.get("event_day")==day:return context
    if not context["first"]<=day<=context["last"] or day>closed_gas_day(now):
        return {**context,"event_day":day,"iip_historical":None}
    events=list(context["interruptions"])
    if store is not None:
        for item in cached_interruptions(store,network,day,now):
            if item not in events:events.append(item)
    return {**context,"event_day":day,"interruptions":events,
            "iip_historical":cached_iip_for_day(store,now,day)}


def collect(network,bundled,state,now,*,store=None,first=None,last=None,interruptions=(),context=None):
    """Return one validated frame, bounded to the requested 92-day window."""
    first,last=_window(first,last,now)
    saved=state.get(MAP_STATE,{})
    loaded=context if context is not None else source_context(network,bundled,state,now,store=store,
        first=first,last=last,interruptions=interruptions)
    if loaded["first"]>first or loaded["last"]<last:raise ValueError("Contesto fuori periodo")
    snapshots,inventory=loaded["snapshots"],loaded["inventory"]
    notices=list(loaded["notices"])
    desk=state.get(DESK_STATE)
    binding_by_point={b.point_direction:b for b in verified_bindings(network)}
    lookup={i.id:i for i in network.infrastructure}
    flags={}
    for s in snapshots:
        for o in s.records:
            flags[id(o)]=(s,s in bundled)
    merged=merge_observations(snapshots)
    # A tied response can produce withheld cells with the same source locator.
    for o in merged:
        if id(o) not in flags:
            s=next(s for s in reversed(snapshots) if s.point_direction==o.point_direction
                and o.period_from<gas_day_bounds(s.last)[1] and o.period_to>gas_day_bounds(s.first)[0])
            flags[id(o)]=(s,s in bundled)
    verified=set(id(o) for o in validated_observations(network,merged,now))
    rows=[]
    for o in merged:
        s,packaged=flags[id(o)]
        b=binding_by_point.get(o.point_direction)
        if b and id(o) not in verified or not b and o.infrastructure_id:continue
        if o.quality_status=="missing":continue
        if o.period_from>=gas_day_bounds(last)[1] or o.period_to<=gas_day_bounds(first)[0]:continue
        published=_stamp(o.observed_at)
        if o.retrieved_at>now or published and published>now:continue
        if o.indicator=="Physical Flow" and o.period_to>now:continue
        unit_ok=o.unit=="GWh/d"
        value=o.value if unit_ok and finite(o.value) else None
        usable=value is not None and o.quality_status not in ("conflict","N/A","unaligned")
        quality=o.quality_status if unit_ok else "invalid_unit"
        if usable and o.gas_day is not None and o.indicator in INDICATORS:
            comparable=applicable_observations(merged,o.point_direction,o.gas_day,o.indicator)
            if o not in comparable:
                usable=False
                quality="incompatible_interval"
        direction=b.direction if b else "exit" if o.point_direction.endswith("exit") else "entry"
        item=lookup.get(o.infrastructure_id)
        label=(item.name if item else (desk.labels[0][1] if desk and desk.point==o.point_direction and len(desk.labels)==1 else o.point_direction))
        rows.append(_base(provider="ENTSOG",infrastructure_id=o.infrastructure_id or None,point_direction=o.point_direction,
            entity_key=o.point_direction,entity_label=label+" · "+("Ingresso" if direction=="entry" else "Uscita"),
            direction=direction,indicator=o.indicator,value=value,unit=o.unit,gas_day=o.gas_day,
            period_from=o.period_from,period_to=o.period_to,observed_at=published,retrieved_at=o.retrieved_at,
            source_id=o.source_id,source=o.source,source_url=o.source_url,quality_status=quality,
            publication_status=o.publication_status,cached=bool(packaged or s.cached),
            failed=bool(s.failed or o.point_direction in saved.get("failures",())),partial=s.partial,
            source_unit=o.source_unit,source_period_from=o.source_period_from,source_period_to=o.source_period_to,
            revisions=_json(o.revisions),revision_count=len(o.revisions),
            time_basis="gas_day" if o.gas_day is not None and o.quality_status!="unaligned" else "source_interval",
            usable=usable,query_first=s.first,query_last=s.last,
            note="ID fonte: chiave punto; l’estrazione legacy non conserva gli ID originali." if o.source_id==o.point_direction else ""))
    # Parsed GIE frames: aggregate scopes remain distinct from single facilities.
    rows.extend(_inventory_rows(inventory,network,now,first,last))
    for result in loaded["interruptions"]:
        b=binding_by_point.get(result.get("point_direction"))
        if b is None or not _stamp(result.get("acquired")) or result["acquired"]>now:continue
        for r in result["records"]:
            published=_stamp(r.get("observed_at"))
            if (r.get("mapping_confidence")!="confirmed" or r["infrastructure_id"]!=b.infrastructure_id
                    or r["period_from"]>=gas_day_bounds(last)[1] or r["period_to"]<=gas_day_bounds(first)[0]
                    or r["retrieved_at"]>now or published and published>now):continue
            value=r["value"] if r.get("unit")=="GWh/d" and finite(r["value"]) else None
            day=_daily_interval(r["period_from"],r["period_to"])
            rows.append(_base(provider="ENTSOG",infrastructure_id=b.infrastructure_id,point_direction=b.point_direction,
                entity_key=b.point_direction,entity_label=lookup[b.infrastructure_id].name+" · "+("Ingresso" if b.direction=="entry" else "Uscita"),
                direction=b.direction,indicator="Interruptions",value=value,unit=r["unit"],gas_day=day,
                period_from=r["period_from"],period_to=r["period_to"],observed_at=published,retrieved_at=r["retrieved_at"],
                source_id=r["source_id"],source=r["source"],source_url=r["source_url"],source_unit=r.get("source_unit"),
                source_period_from=r.get("source_period_from"),source_period_to=r.get("source_period_to"),
                quality_status=r["quality_status"],publication_status=r["status"],cached=result.get("cached"),
                failed=bool(result.get("failed") or "interruptions:"+b.point_direction in saved.get("failures",())),
                partial=result.get("partial",False),time_basis="gas_day" if day else "source_interval",usable=value is not None,
                query_first=result["first"],query_last=result["last"],note="Zero pubblicato ≠ evento attivo; nessuna somma degli eventi."))
    frame=validated_frame(rows)
    if len(frame)>MAX_ROWS:raise ValueError("Troppi dati per la vista: riduci la finestra")
    frame.attrs["notices"]=list(dict.fromkeys(notices))
    return frame


def validated_frame(rows):
    """One row per series/period; identical copies collapse, tied conflicts do not."""
    groups={}
    keys=("provider","entity_key","indicator","unit","gas_day","period_from","period_to")
    for r in rows:
        groups.setdefault(tuple(r.get(k) for k in keys),[]).append(r)
    output=[]
    for copies in groups.values():
        at=max(r["retrieved_at"] for r in copies)
        newest=[r for r in copies if r["retrieved_at"]==at]
        chosen=dict(newest[-1])
        values={r["value"] for r in newest}
        if len(values)>1:
            chosen.update(value=None,usable=False,quality_status="conflict")
        versions=[]
        for r in copies:
            for version in json.loads(r.get("revisions") or "[]"):
                if version not in versions:versions.append(version)
        if len(values)>1:
            versions.extend({k:r.get(k) for k in ("value","observed_at","retrieved_at","source_id")} for r in newest)
        chosen.update(revisions=_json(versions),revision_count=max(len(versions),max(r.get("revision_count",0) for r in copies)))
        output.append(chosen)
    daily={}
    for r in output:
        if r["gas_day"] is not None and r["usable"]:
            daily.setdefault((r["provider"],r["entity_key"],r["indicator"],r["unit"],r["time_basis"],r["gas_day"]),[]).append(r)
    for r in output:
        if r["gas_day"] is None or not r["usable"]:continue
        candidates=daily.get((r["provider"],r["entity_key"],r["indicator"],r["unit"],r["time_basis"],r["gas_day"]-timedelta(days=1)),[])
        if len(candidates)==1:
            old=candidates[0]
            r.update(value_d1=old["value"],delta_d1=r["value"]-old["value"],d1_gas_day=old["gas_day"],
                d1_source_id=old["source_id"],d1_observed_at=old["observed_at"],d1_retrieved_at=old["retrieved_at"])
    frame=pd.DataFrame(output,columns=FIELDS).astype(object)
    return frame.where(pd.notna(frame),None)


def select(frame,provider,entities,indicator,unit,time_basis,first,last):
    _window(first,last,None)
    selected=frame.loc[(frame.provider==provider)&frame.entity_key.isin(entities)&(frame.indicator==indicator)
        &(frame.unit==unit)&(frame.time_basis==time_basis)].copy()
    if selected.empty:return selected.reset_index(drop=True)
    start,stop=gas_day_bounds(first)[0],gas_day_bounds(last)[1]
    return selected.loc[selected.apply(lambda r:first<=r.gas_day<=last if r.gas_day is not None
        else r.period_from is not None and r.period_from<stop and r.period_to>start,axis=1)].reset_index(drop=True)


def series_frame(frame,first,last):
    """A chart projection of exactly these rows, with explicit null calendar slots."""
    if frame.empty:return pd.DataFrame()
    if frame.unit.nunique()!=1 or frame.time_basis.nunique()!=1 or frame.time_basis.iloc[0]=="source_interval":
        raise ValueError("Unità o intervalli non confrontabili in una serie giornaliera")
    index=pd.date_range(first,last,freq="D")
    result=pd.DataFrame(index=index)
    for entity,rows in frame.groupby("entity_key",sort=False):
        values={}
        for day,group in rows.groupby("gas_day"):
            valid=group.loc[group.usable]
            values[pd.Timestamp(day)]=float(valid.iloc[0].value) if len(valid)==1 else None
        label=rows.entity_label.iloc[0]
        result[label]=pd.Series(values,dtype=float).reindex(index)
    return result
