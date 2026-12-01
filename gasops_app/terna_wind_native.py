"""Native wind response observed 30 Nov 2026; documentary evidence only.

Civil preview only with empirical MW basis; no archive, model feature, or publication-time inference.
"""
from datetime import datetime,date,timedelta,time,timezone
from decimal import Decimal,InvalidOperation
import re,csv
from io import StringIO
from hashlib import sha256
from .data import ROME
from .terna_power import _timestamp,TernaTimestampError,TIMESTAMP_REASONS

FIELDS=frozenset(("publication_date","reference_date","date_tz","date_offset",
                  "zone","session_type","forecast"))
NATIONAL={"it","italia","italy","national","nazionale","total","totale"}


def matches(rows):
    return bool(rows and len(rows)<=24000 and all(
        isinstance(r,dict) and set(r)==FIELDS and
        all(isinstance(v,str) for v in r.values()) for r in rows))


def publication(value,acquired,target):
    # A date alone is not an issuance timestamp. Only classify the format
    # and calendar chronology; do not make a forecast eligible for backtests.
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}",value):
        d=date.fromisoformat(value)
        return "date_only",d<=acquired.astimezone(ROME).date() and d<=target.astimezone(ROME).date()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:Z|[+-]\d{2}:\d{2})?",value):
        return "unrecognized",False
    d=datetime.fromisoformat(value)
    if d.utcoffset() is None:
        return "local_datetime_without_offset",d.date()<=acquired.astimezone(ROME).date() and d.date()<=target.astimezone(ROME).date()
    return "offset_datetime",d<=acquired and d<=target



def publication_chronology(value,acquired,target):
    """Diagnostic chronology under an explicit Rome-local hypothesis.

    Never establishes that publication means issuance. Do not repair folds,
    invent time for date-only values, or export the raw timestamps.
    """
    try:
        form,ok=publication(value,acquired,target)
        if form=="date_only":return "date_only"
        if form not in ("offset_datetime","local_datetime_without_offset"):
            return "unrecognized"
        d=datetime.fromisoformat(value)
        if d.utcoffset() is None:
            a,b=d.replace(tzinfo=ROME,fold=0),d.replace(tzinfo=ROME,fold=1)
            if a.utcoffset()!=b.utcoffset() or a.astimezone(timezone.utc).astimezone(ROME).replace(tzinfo=None)!=d:
                return "rome_local_ambiguous_or_missing"
            d=a
        if d>acquired:return "after_acquisition"
        if d>target:return "after_interval_start"
        return "not_after_acquisition_or_interval"
    except (ValueError,TypeError,OverflowError):
        return "unrecognized"


def reference_format(value):
    # Fixed vocabulary, never raw provider strings.
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}",value):
        return "iso_T_seconds" if "T" in value else "iso_space_seconds"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}\.\d{1,6}",value):
        return "iso_fractional_seconds"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:?\d{2})",value):
        return "iso_embedded_offset"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}",value):
        return "iso_minutes"
    return "other"


def offset_format(value):
    if re.fullmatch(r"[+-]\d{2}:\d{2}",value):return "signed_HH_colon_MM"
    if re.fullmatch(r"[+-]\d{4}",value):return "signed_HHMM"
    if re.fullmatch(r"[+-]\d{2}",value):return "signed_HH"
    if value=="Z":return "utc_Z"
    return "other"


def native_timestamp(row):
    """Normalize equivalent ISO spellings only, then use strict Rome checks.

    No inferred timezone, rounding, DST resolution, or offset repair.
    """
    stamp=row["reference_date"]
    offset=row["date_offset"]
    if re.fullmatch(r"[+]\d{4}",offset):offset=offset[:3]+":"+offset[3:]
    elif re.fullmatch(r"[+]\d{2}",offset):offset+=":00"
    form=reference_format(stamp)
    if form in ("iso_T_seconds","iso_space_seconds","iso_fractional_seconds","iso_minutes"):
        try:dt=datetime.fromisoformat(stamp)
        except ValueError:raise TernaTimestampError("invalid_datetime",15) from None
        if dt.second or dt.microsecond:raise TernaTimestampError("interval_alignment",15)
        stamp=dt.strftime("%Y-%m-%d %H:%M:%S")
    elif form=="iso_embedded_offset":
        try:dt=datetime.fromisoformat(stamp)
        except ValueError:raise TernaTimestampError("invalid_datetime",15) from None
        if dt.second or dt.microsecond:raise TernaTimestampError("interval_alignment",15)
        if dt.isoformat()[-6:]!=offset:raise TernaTimestampError("rome_offset_mismatch",15)
        stamp=dt.strftime("%Y-%m-%d %H:%M:%S")
    return _timestamp({"date":stamp,"date_tz":row["date_tz"],"date_offset":offset},15)


WIND_MW_BASIS_V1="terna_native_wind_mw_2026_11_v1"


def inspect(rows,first,last,acquired,zones,*,reference=None,civil_preview=None):
    if not matches(rows):raise ValueError("Schema eolico nativo non riconosciuto.")
    required=set(zones.values())
    pub_formats={}
    chronology={}
    publication_labels={}
    rejected={}
    values={}
    conflicts=set()
    formats={"reference_date":{},"date_offset":{},"date_tz":{},"session_type":{}}
    def count(bucket,k):bucket[k]=bucket.get(k,0)+1
    def reject(k):count(rejected,k)
    for row in rows:
        count(formats["reference_date"],reference_format(row["reference_date"]))
        count(formats["date_offset"],offset_format(row["date_offset"]))
        count(formats["date_tz"],row["date_tz"] if row["date_tz"] in ("Europe/Rome","UTC","CET","CEST","GMT") else "other")
        count(formats["session_type"],row["session_type"] if row["session_type"] in ("MSD1","MSD2","MSD3","MSD4","MSD5","MSD6") else "other")
        if row["session_type"]!="MSD1":
            reject("session");continue
        label=re.sub(r"[^a-z]","",row["zone"].lower())
        zone=zones.get(label,"NATIONAL" if label in NATIONAL else None)
        if zone is None:
            reject("zone");continue
        try:t=native_timestamp(row)
        except TernaTimestampError as error:
            reject(error.timestamp_reason if error.timestamp_reason in TIMESTAMP_REASONS else "reference_timestamp");continue
        except (ValueError,TypeError,OverflowError):
            reject("reference_timestamp");continue
        try:
            form,ok=publication(row["publication_date"],acquired,t)
        except (ValueError,OverflowError):
            form,ok="invalid",False
        pub_formats[form]=pub_formats.get(form,0)+1
        count(chronology,publication_chronology(row["publication_date"],acquired,t))
        if not ok:
            reject("publication_chronology_or_format");continue
        try:
            v=Decimal(row["forecast"])
            if not v.is_finite() or v<0 or v>Decimal("1000000000"):raise ValueError()
        except (ValueError,InvalidOperation,OverflowError):
            reject("invalid_forecast_value");continue
        d=t.astimezone(ROME).date()
        if not first<=d<=last+timedelta(days=1):
            reject("outside_civil_window");continue
        key=(t,zone)
        # Multiple rows for a slot cannot be silently merged, even if equal.
        if key in values:conflicts.add(key)
        values[key]=v
        publication_labels[key]=row["publication_date"]
    for key in conflicts:
        values.pop(key,None)
        publication_labels.pop(key,None)
    days=[]
    for i in range((last-first).days+2):
        day=first+timedelta(days=i)
        a=datetime.combine(day,time.min,ROME).astimezone(timezone.utc)
        b=datetime.combine(day+timedelta(days=1),time.min,ROME).astimezone(timezone.utc)
        n=int((b-a).total_seconds()/900)
        slots=[a+timedelta(minutes=15*j) for j in range(n)]
        counts={z:sum((t,z) in values for t in slots) for z in sorted(required|{"NATIONAL"})}
        comparable=[t for t in slots if all((t,z) in values for z in required|{"NATIONAL"})]
        exact=sum(sum((values[t,z] for z in required),Decimal(0))==values[t,"NATIONAL"] for t in comparable)
        days.append({"civil_day":str(day),"expected_slots_per_zone":n,
            "valid_slots_by_zone":counts,"seven_zone_grid_complete":all(counts[z]==n for z in required),
            "national_grid_complete":counts["NATIONAL"]==n,"comparable_slots":len(comparable),
            "exact_national_sum_matches":exact,
            "distinct_publication_labels":len({publication_labels[t,z] for t in slots for z in required|{"NATIONAL"} if (t,z) in publication_labels})})
    # Inspect the operational gas-day grid separately from the civil
    # preview. All counts come from the same response, never from a splice.
    gas_days=[]
    for i in range((last-first).days+1):
        day=first+timedelta(days=i)
        a=datetime.combine(day,time(6),ROME).astimezone(timezone.utc)
        b=datetime.combine(day+timedelta(days=1),time(6),ROME).astimezone(timezone.utc)
        n=int((b-a).total_seconds()/900)
        slots=[a+timedelta(minutes=15*j) for j in range(n)]
        head=[t for t in slots if t.astimezone(ROME).date()==day]
        tail=[t for t in slots if t.astimezone(ROME).date()!=day]
        labels=sorted(required|{"NATIONAL"})
        counts={z:sum((t,z) in values for t in slots) for z in labels}
        head_counts={z:sum((t,z) in values for t in head) for z in labels}
        tail_counts={z:sum((t,z) in values for t in tail) for z in labels}
        comparable=[t for t in slots if all((t,z) in values for z in labels)]
        exact=sum(sum((values[t,z] for z in required),Decimal(0))==values[t,"NATIONAL"] for t in comparable)
        grid_complete=all(counts[z]==n for z in required)
        national_complete=counts["NATIONAL"]==n
        coverage=("not_returned" if not any(counts.values()) else
                  "complete" if grid_complete else
                  "missing_next_civil_tail" if all(head_counts[z]==len(head) for z in required)
                    and not any(tail_counts[z] for z in required) else "partial")
        gas_days.append({"day":str(day),"minutes":15,"expected_slots_per_zone":n,
            "valid_slots_by_zone":counts,"same_civil_day_slots_per_zone":len(head),
            "next_civil_day_slots_per_zone":len(tail),"same_civil_day_valid_by_zone":head_counts,
            "next_civil_day_valid_by_zone":tail_counts,"seven_zone_grid_complete":grid_complete,
            "national_grid_complete":national_complete,"comparable_slots":len(comparable),
            "exact_national_sum_matches":exact,"coverage_state":coverage,
            "operational_eligible":False})
    report={"schema":"native_forecast_2026_11","received":len(rows),"publication_formats":pub_formats,
            "rejected_by_reason":rejected,"reference_format_counts":formats,"duplicate_slots":len(conflicts),"civil_days":days,
            "publication_chronology":chronology,
            "publication_local_timezone_hypothesis":"Europe/Rome",
            "gas_days":gas_days,
            "quantity_unit":"unverified","issue_timestamp_verified":False,
            "operational_eligible":False,"national_label_summed_into_zones":False}


    if reference is not None:
        try:
            report["mw_reference_comparison"]=compare_reference(reference,values,first,last,zones)
            if report["mw_reference_comparison"]["outcome"]=="exact_match":
                report["empirical_unit_evidence"]={"unit":"MW","civil_day":report["mw_reference_comparison"]["civil_day"],
                    "basis":"exact_match_operator_reference","provider_certified":False}
        except (ValueError,TypeError,KeyError,ArithmeticError,csv.Error,UnicodeError):
            report["mw_reference_comparison"]={"outcome":"invalid_reference","operational_eligible":False}
    if civil_preview is not None and not rejected and not conflicts:
        comparison=report.get("mw_reference_comparison",{})
        for item in days:
            d=date.fromisoformat(item["civil_day"])
            if not first<=d<=last:continue
            if not (item["seven_zone_grid_complete"] and item["national_grid_complete"]
                    and item["exact_national_sum_matches"]==item["expected_slots_per_zone"]):continue
            # A supplied but mismatching reference must not be bypassed.
            if reference is not None and (comparison.get("outcome")!="exact_match"
                    or comparison.get("civil_day")!=str(d)):continue
            if d<date(2026,11,30):continue
            total=sum((v for (t,z),v in values.items()
                       if z=="NATIONAL" and t.astimezone(ROME).date()==d),Decimal(0))
            civil_preview.append({"civil_day":str(d),"wind_gwh":float(total/Decimal(4000)),
                "slots_per_zone":item["expected_slots_per_zone"],"zones":len(required),
                "quantity_basis":WIND_MW_BASIS_V1,
                "reference_exact_match":comparison.get("outcome")=="exact_match" and comparison.get("civil_day")==str(d),
                "issue_timestamp_verified":False})
    return report


def compare_reference(raw,values,first,last,zones):
    """Exact numerical comparison with a normalized operator-supplied MW CSV.

    One civil day, MSD1, all eight labels, explicit ISO offsets.
    The upload is not authenticated and does not prove issue-time semantics.
    """
    if not isinstance(raw,bytes) or not 0<len(raw)<=250000:
        raise ValueError("Riferimento non valido.")
    reader=csv.DictReader(StringIO(raw.decode("utf-8-sig")),strict=True)
    if reader.fieldnames!=["reference_date","session","zone","forecast_MW"]:
        raise ValueError("Intestazione non valida.")
    ref={}
    day=None
    required=set(zones.values())|{"NATIONAL"}
    for row in reader:
        if None in row or any(v is None for v in row.values()) or row["session"]!="MSD1":
            raise ValueError("Record non valido.")
        t=datetime.fromisoformat(row["reference_date"])
        if t.utcoffset() is None:raise ValueError("Offset mancante.")
        local=t.astimezone(ROME)
        if t.utcoffset()!=local.utcoffset() or local.minute%15 or local.second or local.microsecond:
            raise ValueError("Intervallo non valido.")
        if day is None:day=local.date()
        if day!=local.date() or not first<=day<=last:
            raise ValueError("Giorno civile non allineato.")
        label=re.sub(r"[^a-z]","",row["zone"].lower())
        zone=zones.get(label,"NATIONAL" if label in NATIONAL else None)
        v=Decimal(row["forecast_MW"])
        key=(t.astimezone(timezone.utc),zone)
        if zone not in required or key in ref or not v.is_finite() or not 0<=v<=Decimal("1000000000"):
            raise ValueError("Valore, zona o duplicato non valido.")
        ref[key]=v
    if day is None:raise ValueError("Riferimento vuoto.")
    a=datetime.combine(day,time.min,ROME).astimezone(timezone.utc)
    b=datetime.combine(day+timedelta(days=1),time.min,ROME).astimezone(timezone.utc)
    grid={a+timedelta(minutes=15*i) for i in range(int((b-a).total_seconds()/900))}
    expected={(t,z) for t in grid for z in required}
    if set(ref)!=expected:raise ValueError("Griglia riferimento incompleta.")
    # Check the documented national reference without adding it to zones.
    if any(sum((ref[t,z] for z in required-{"NATIONAL"}),Decimal(0))!=ref[t,"NATIONAL"] for t in grid):
        raise ValueError("Riferimento nazionale non riconciliato esattamente.")
    matched_keys=expected.intersection(values)
    exact=sum(values[k]==ref[k] for k in matched_keys)
    # No tolerance or scaling inferred, no source values in export.
    return {"civil_day":str(day),"session":"MSD1","reference_unit":"MW",
            "reference_sha256":sha256(raw).hexdigest(),"expected":len(expected),
            "compared":len(matched_keys),"exact_matches":exact,
            "outcome":"exact_match" if exact==len(expected) else "no_comparable_slots" if not matched_keys else "incomplete_or_mismatch",
            "reference_provenance":"operator_supplied_normalized_csv_not_authenticated",
            "operational_eligible":False}
