"""Native wind response observed 30 Nov 2026; documentary evidence only.

No conversion, archive, model feature, or publication-time inference.
"""
from datetime import datetime,date,timedelta,time,timezone
from decimal import Decimal,InvalidOperation
import re,csv
from io import StringIO
from hashlib import sha256
from .data import ROME
from .terna_power import _timestamp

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


def inspect(rows,first,last,acquired,zones,*,reference=None):
    if not matches(rows):raise ValueError("Schema eolico nativo non riconosciuto.")
    required=set(zones.values())
    counts={}
    pub_formats={}
    rejected={}
    values={}
    conflicts=set()
    def reject(k):rejected[k]=rejected.get(k,0)+1
    for row in rows:
        try:
            if row["session_type"]!="MSD1":raise ValueError("session")
            label=re.sub(r"[^a-z]","",row["zone"].lower())
            zone=zones.get(label,"NATIONAL" if label in NATIONAL else None)
            if zone is None:raise ValueError("zone")
            t=_timestamp({"date":row["reference_date"],"date_tz":row["date_tz"],
                          "date_offset":row["date_offset"]},15)
        except (ValueError,TypeError,OverflowError):
            reject("timestamp_session_or_zone");continue
        try:
            form,ok=publication(row["publication_date"],acquired,t)
        except (ValueError,OverflowError):
            form,ok="invalid",False
        pub_formats[form]=pub_formats.get(form,0)+1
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
    for key in conflicts:values.pop(key,None)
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
            "exact_national_sum_matches":exact})
    report={"schema":"native_forecast_2026_11","received":len(rows),"publication_formats":pub_formats,
            "rejected_by_reason":rejected,"duplicate_slots":len(conflicts),"civil_days":days,
            "quantity_unit":"unverified","issue_timestamp_verified":False,
            "operational_eligible":False,"national_label_summed_into_zones":False}


    if reference is not None:
        try:
            report["mw_reference_comparison"]=compare_reference(reference,values,first,last,zones)
        except (ValueError,TypeError,KeyError,ArithmeticError,csv.Error,UnicodeError):
            report["mw_reference_comparison"]={"outcome":"invalid_reference","operational_eligible":False}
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
            "outcome":"exact_match" if exact==len(expected) else "incomplete_or_mismatch",
            "reference_provenance":"operator_supplied_normalized_csv_not_authenticated",
            "operational_eligible":False}
