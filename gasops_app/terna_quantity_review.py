"""Documentary comparison only. Never return usable operational generation."""
from datetime import datetime,timedelta,timezone,date
from decimal import Decimal,InvalidOperation
from hashlib import sha256
import csv
from io import StringIO
from .terna_power import SOURCES,expected_slot_counts,_start,latest_day,raw_generation_sum

FIELDS=("interval_start","metric","value","unit")
FACTORS=(Decimal("1"),Decimal("0.25"))
LIMIT=500000

def _amount(value):
    if isinstance(value,bool):raise ValueError("Quantità non valida.")
    try:n=Decimal(str(value))
    except (InvalidOperation,ValueError,TypeError):raise ValueError("Quantità non valida.") from None
    if not n.is_finite() or not 0<=n<=Decimal("10000000"):raise ValueError("Quantità non valida.")
    return n

def compare(item,raw,first,last,now):
    """Normalized CSV, not a native-provider parser or proof of provenance.

    Caller confirms identical source scope and interval-start semantics.
    All five categories, 2–14 closed gas days, complete 15-minute grids.
    No inference from load, no mutation or automatic promotion.
    """
    if (now.utcoffset() is None or not 1<=(last-first).days<14 or last>latest_day(now)
            or not isinstance(raw,bytes) or not 0<len(raw)<=LIMIT):
        raise ValueError("Servono 2–14 giorni gas disponibili e CSV entro 500 kB.")
    if not isinstance(item,dict) or not isinstance(item.get("rows"),list):
        raise ValueError("Acquisizione Terna assente.")
    if item.get("warning"):
        raise ValueError("Acquisizione Terna con segnalazioni: confronto sospeso.")
    acquired=datetime.fromisoformat(item["acquired"])
    if acquired.utcoffset() is None or acquired>now:
        raise ValueError("Acquisizione Terna non verificabile.")
    days=[first+timedelta(days=i) for i in range((last-first).days+1)]
    expected={(d,m) for d in days for m in SOURCES}
    sums={}
    for row in item["rows"]:
        metric=row.get("metric")
        if metric not in SOURCES:continue
        day=date.fromisoformat(row["gas_day"])
        if day not in days:continue
        key=(day,metric)
        slots=max(expected_slot_counts(day,metric))
        if (key in sums or row.get("expected_slots")!=slots
                or row.get("valid_slots")!=slots or row.get("gwh") is None):
            raise ValueError("Generazione Terna duplicata o griglia quartoraria incompleta.")
        sums[key]=_amount(raw_generation_sum(row))
    if set(sums)!=expected:raise ValueError("Mancano categorie Terna complete.")
    grid={}
    for day in days:
        start=_start(day)
        for i in range(max(expected_slot_counts(day,"Thermal"))):
            grid[start+timedelta(minutes=15*i)]=day
    reader=csv.DictReader(StringIO(raw.decode("utf-8-sig")),strict=True)
    if reader.fieldnames!=list(FIELDS):raise ValueError("Intestazione CSV non riconosciuta.")
    ref={}
    seen=set()
    units=set()
    for row in reader:
        if None in row or any(v is None for v in row.values()):raise ValueError("Riga CSV non valida.")
        try:stamp=datetime.fromisoformat(row["interval_start"])
        except ValueError:raise ValueError("Timestamp CSV non valido.") from None
        if stamp.utcoffset() is None:raise ValueError("Timestamp senza offset.")
        stamp=stamp.astimezone(timezone.utc)
        metric,unit=row["metric"],row["unit"]
        if stamp not in grid or metric not in SOURCES or unit not in ("MW","MWh","GWh"):
            raise ValueError("Intervallo, fonte o unità CSV incompatibile.")
        key=(stamp,metric)
        if key in seen:raise ValueError("Intervallo CSV duplicato.")
        seen.add(key);units.add(unit)
        amount=_amount(row["value"])
        # Explicit units only: MW = mean power over the interval;
        # MWh and GWh = interval energy (not hourly-equivalent).
        energy=amount*(Decimal("0.00025") if unit=="MW" else Decimal("0.001") if unit=="MWh" else Decimal(1))
        pair=(grid[stamp],metric)
        ref[pair]=ref.get(pair,Decimal(0))+energy
    if len(seen)!=len(grid)*len(SOURCES) or set(ref)!=expected:
        raise ValueError("Griglia CSV incompleta: nessuna imputazione.")
    rows=[]
    hits={str(f):True for f in FACTORS}
    distinguishable=0
    distinguishing_days=set()
    for key in sorted(expected):
        value,reference=sums[key],ref[key]
        tolerance=max(Decimal("0.1"),reference*Decimal("0.01"))
        matches={str(f):abs(value*f-reference)<=tolerance for f in FACTORS}
        if sum(matches.values())==1:
            distinguishable+=1
            distinguishing_days.add(key[0])
        for f,match in matches.items():hits[f]=hits[f] and match
        rows.append({"gas_day":str(key[0]),"metric":key[1],
                     "reference_gwh":str(reference),"api_sum_as_received":str(value),
                     "sum_times_025":str(value*FACTORS[1]),"tolerance_gwh":str(tolerance),
                     "matches":matches})
    winners=[f for f,match in hits.items() if match]
    conclusion="compatible_"+winners[0] if len(winners)==1 and distinguishing_days==set(days) else "inconclusive"
    return {"schema_version":1,"first":str(first),"last":str(last),
            "reference_sha256":sha256(raw).hexdigest(),"reference_units":sorted(units),
            "reference_provenance":"operator_supplied_normalized_csv_not_authenticated",
            "api_acquired":acquired.isoformat(),"reference_intervals":len(seen),
            "conclusion":conclusion,"distinguishable_pairs":distinguishable,
            "distinguishable_days":len(distinguishing_days),
            "all_pairs_match":hits,"rows":rows,"factor_applied":False,
            "operational_certification":False}
