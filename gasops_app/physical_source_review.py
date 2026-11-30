"""Separate documentary evidence for structural physical-balance gaps.

Never returns a system-status Measure. User-imported files are not authenticated
provider observations; a network aggregate is not national production.
"""
from datetime import timedelta
from decimal import Decimal, InvalidOperation
import re
from .gas_calendar import closed_gas_day
from .freshness import timestamp
from .entsog_network import PRODUCTION_POINT, SOURCE as ENTSOG
from .jarvis_archive import SOURCE as PUBLIC_REPORTS

CANDIDATE="entsog_production_candidate_v1"
NATIVE="jarvis_native_v1"
LIMIT="Evidenze separate dal bilancio qualificato; nessun dato è usato per riconciliazione fisica, settlement o allarmi."


def production_review(item,day,now):
    result={"state":"missing","value_gwh_d":None,"gas_day":str(day),
            "point":PRODUCTION_POINT,"source_url":ENTSOG,"national_qualified":False}
    if day>closed_gas_day(now):return {**result,"state":"open_day"}
    if not isinstance(item,dict):return result
    try:
        if item.get("point")!=PRODUCTION_POINT or item.get("national_qualified") is not False:
            return {**result,"state":"identity_unverified"}
        at=timestamp(item.get("acquired"))
        if at is None or at>now:return {**result,"state":"chronology_unverified"}
        if not item["first"]<=str(day)<=item["last"]:return {**result,"state":"wrong_day"}
        rows=[r for r in item["rows"] if r["gas_day"]==str(day)]
        if len(rows)!=1:return {**result,"state":"ambiguous_or_missing"}
        r=rows[0]
        if r.get("value_gwh_d") is None:return result
        value=Decimal(r["value_gwh_d"])
        published=timestamp(r.get("published_at"))
        from .gas_calendar import gas_day_bounds
        if (not value.is_finite() or value<0 or published is None
            or not gas_day_bounds(day)[1]<=published<=at
            or r.get("publication_class") not in ("confirmed","provisional")
            or not r.get("source_id") or not re.fullmatch(r"[a-f0-9]{64}",item.get("payload_sha256") or "")
            or r.get("reason")!="candidate_only"):
            return {**result,"state":"evidence_unverified"}
        flags=[]
        if item.get("failed"):flags.append("refresh_failed")
        if item.get("pagination_verified") is not True:flags.append("pagination_unverified")
        if now-at>timedelta(hours=12):flags.append("stale")
        if r["publication_class"]=="provisional":flags.append("provisional")
        return {**result,"state":"documentary","value_gwh_d":str(value),"flags":flags,
                "publication_class":r["publication_class"],"published_at":published.isoformat(),
                "acquired_at":at.isoformat(),"source_id":str(r["source_id"]),
                "payload_sha256":item["payload_sha256"],"cached":bool(item.get("cached"))}
    except (ValueError,TypeError,KeyError,AttributeError,InvalidOperation):
        return {**result,"state":"evidence_unverified"}


def native_review(frame,day):
    """Expose original rows only: no summation, latest-edition inference or physical delta."""
    result={"state":"missing","gas_day":str(day),"source_url":PUBLIC_REPORTS,
            "rows":[],"matches":0,"physical_delta_gwh":None,"national_qualified":False,
            "provenance":"user_imported_document_not_independently_authenticated"}
    if frame is None:return result
    required={"family","gas_day","edition","metric","unit","value","sheet","row","slot","sha256","file"}
    if not required<=set(frame.columns) or len(frame)>500000:
        return {**result,"state":"schema_unverified"}
    subset=frame.loc[(frame.family=="operativi_giornalieri")&(frame.gas_day==str(day))&
                     (frame.unit=="MWh")&frame.edition.isin(("G-1 · consuntivo","G · stima"))]
    rows={}
    for r in subset.itertuples(index=False):
        if not isinstance(r.metric,str):continue
        if r.metric.startswith("Line Pack di rete effettivo/dichiarato"):
            kind="linepack_reported"
        elif r.metric.startswith("SBILANCIAMENTO ATTESO DEL SISTEMA"):
            kind="expected_imbalance"
        elif r.metric.startswith("BILANCIAMENTO RESIDUALE"):
            kind="residual_balancing"
        else:continue
        try:
            value=Decimal(str(r.value))
            if not value.is_finite() or abs(value)>Decimal("1e18"):continue
            if kind=="linepack_reported" and value<0:continue
            if not re.fullmatch(r"[a-f0-9]{64}",str(r.sha256)):continue
            key=(str(r.sha256),str(r.sheet),str(r.row),str(r.edition),r.metric)
            row={"kind":kind,"metric":r.metric,"edition":r.edition,"value_mwh":str(value),
                 "value_gwh":str(value/Decimal(1000)),"sheet":str(r.sheet),"row":str(r.row),
                 "slot_as_printed":str(r.slot),"sha256":str(r.sha256),"file":str(r.file)}
            if key in rows and rows[key]!=row:
                return {**result,"state":"conflicting_rows"}
            rows[key]=row
        except (ValueError,TypeError,InvalidOperation):continue
    return {**result,"state":"documentary" if rows else "missing","matches":len(rows),
            "rows":[rows[k] for k in sorted(rows)[:24]],"truncated":len(rows)>24}


def national_reference(day,now):
    """Latest archived complete civil month before the selected gas day.

    This is documentary context, never a daily estimate or conversion.
    Keep the reporting edition and all three published national totals.
    """
    from .mase_archive import observations,MASE_SOURCE,NATIONAL
    result={"state":"missing","source_url":MASE_SOURCE,"period":None,
            "unit":"Sm3","values":{},"national_daily_qualified":False}
    if day>closed_gas_day(now):return {**result,"state":"open_day"}
    try:
        # The report covering March was published on 13 July 2026. A
        # historical as-of check must not use a later edition.
        from datetime import date
        if now.date()<date(2026,7,13):
            return {**result,"state":"edition_not_verified_as_of"}
        rows=[r for r in observations() if r["grain"]=="month" and
              r["period"]<day.strftime("%Y-%m") and r["geography"] in NATIONAL]
        if not rows:return result
        period=max(r["period"] for r in rows)
        selected=[r for r in rows if r["period"]==period]
        if (len(selected)!=3 or {r["geography"] for r in selected}!=set(NATIONAL)
                or len({r["source_id"] for r in selected})!=1
                or any(r["unit"]!="Sm3" for r in selected)):
            return {**result,"state":"edition_unverified"}
        values={r["geography"]:r["value"] for r in selected}
        gap=Decimal(values["IT"])-Decimal(values["IT:onshore"])-Decimal(values["IT:offshore"])
        return {**result,"state":"documentary","period":period,"values":values,
                "source_url":selected[0]["source_url"],"source_id":selected[0]["source_id"],
                "edition":selected[0]["edition"],"reported_total_gap_sm3":str(gap),
                "limitation":"Mese civile; produzione nazionale alla concessione, non immissioni SRG. Nessuna conversione energetica o ripartizione giornaliera."}
    except (ValueError,OSError,KeyError,TypeError,InvalidOperation):
        return {**result,"state":"edition_unverified"}


def review(state,day,now):
    production=production_review(state.get(CANDIDATE),day,now)
    native=native_review((state.get(NATIVE) or {}).get("frame"),day)
    return {"version":1,"gas_day":str(day),"reviewed_at":now.isoformat(),
            "production":production,"national_reference":national_reference(day,now),
            "srg_perimeter_check_ready":production["state"]=="documentary" and not production.get("flags"),
            "native":native,
            "linepack_boundary_evidence":{"state":"unverified","opening_gwh":None,"closing_gwh":None,
                "delta_gwh":None,"reported_stock_rows":sum(r["kind"]=="linepack_reported" for r in native["rows"]),
                "reason":"physical_boundary_stocks_missing",
                "requirements":["Giacenza fisica di apertura alle 06:00 Europe/Rome",
                                "Giacenza fisica di chiusura alle 06:00 del giorno successivo",
                                "Stesso perimetro di rete, unità energetica e provenienza verificata"],
                "source_url":PUBLIC_REPORTS},
            "limitation":LIMIT}
