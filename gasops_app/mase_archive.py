"""UNMIG production: attributed historical reports and validated native monthly CSV."""
import calendar
import csv
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from io import StringIO
from pathlib import Path
import re
from hashlib import sha256
from html import unescape

from .models import utc_now
from .public_data import retrieve, SourceUnavailable

ROOT = Path(__file__).resolve().parents[1]
MASE_SOURCE = "https://unmig.mase.gov.it/ricerca-e-coltivazione-di-idrocarburi/produzione-nazionale-di-idrocarburi/"
LICENSE_URL = "https://creativecommons.org/licenses/by/4.0/"
PUBLISHER = "MASE – UNMIG"
NATIONAL = ("IT", "IT:onshore", "IT:offshore")
REGIONS = ("Abruzzo", "Basilicata", "Calabria", "Emilia-Romagna", "Lombardia", "Marche",
           "Molise", "Puglia", "Sicilia", "Toscana")
ZONES = ("A", "B", "C", "D", "G")
INDEX_KEY = "mase-unmig-index-v1"
NATIVE_PREFIX = "mase-unmig-monthly-v1:"
NATIVE_TTL = timedelta(hours=24)
MONTHS = ("Gennaio", "Febbraio", "Marzo", "Aprile", "Maggio", "Giugno",
          "Luglio", "Agosto", "Settembre", "Ottobre", "Novembre", "Dicembre")
NATIVE_FIELDS = ["Minerale", "Anno", "Ub", "Titolo", "Operatore", "Regione", *MONTHS, "Totale"]


@dataclass(frozen=True)
class Report:
    filename: str
    url: str
    label: str
    first: str
    last: str
    unit: str


REPORTS = {
    "mase_unmig_databook_2025": Report("unmig-databook-2025.csv",
        "https://unmig.mase.gov.it/wp-content/uploads/2025/09/databook-2025.pdf",
        "Databook 2025 · attività 2024 · tabella storica", "2004", "2024", "bcm"),
    "mase_unmig_report_2025": Report("unmig-2025.csv",
        "https://unmig.mase.gov.it/wp-content/uploads/dati/produzione/produzione-2025.pdf",
        "Report 2025 · aggiornamento 27/04/2026", "2025", "2025-12", "Sm3"),
    "mase_unmig_report_2026_mar": Report("unmig-2026-mar.csv",
        "https://unmig.mase.gov.it/wp-content/uploads/dati/produzione/produzione-2026.pdf",
        "Report 2026 · versione 13/07/2026, dati al 31/03", "2026-01", "2026-03", "Sm3"),
}
# Retain the superseded edition for explicit historical ingestion, not the current series.
REPORT_VINTAGES = {**REPORTS,
    "mase_unmig_report_2026_feb": Report("unmig-2026-feb.csv",
        "https://unmig.mase.gov.it/wp-content/uploads/dati/produzione/produzione-2026.pdf",
        "Report 2026 · versione 22/05/2026, dati al 28/02", "2026-01", "2026-02", "Sm3"),
}


def read_report(source):
    return (ROOT / "data" / "mase" / REPORT_VINTAGES[source].filename).read_bytes()


def report_rows(source, raw):
    """Strict validation of our normalized transcription, not the upstream format."""
    report = REPORT_VINTAGES[source]
    reader = csv.DictReader(StringIO(raw.decode("utf-8-sig")), strict=True)
    if reader.fieldnames != ["period", "geography", "value", "unit"]:
        raise ValueError("Schema trascrizione UNMIG non riconosciuto")
    rows = {}
    for item in reader:
        if None in item or any(v is None for v in item.values()):
            raise ValueError("Riga UNMIG incompleta")
        period, geo, value, unit = (item[k] for k in reader.fieldnames)
        if not re.fullmatch(r"\d{4}(?:-\d{2})?", period):
            raise ValueError("Periodo UNMIG non valido")
        if len(period) == 7:
            date.fromisoformat(period + "-01")
        if not report.first <= period <= report.last or unit != report.unit:
            raise ValueError("Periodo o unità non coerenti con il report")
        grain = "year" if len(period) == 4 else "month"
        allowed = set(NATIONAL)
        if source == "mase_unmig_report_2025" and grain == "year":
            allowed |= {"region:" + r for r in REGIONS} | {"zone:" + z for z in ZONES}
        if geo not in allowed or (period, geo) in rows:
            raise ValueError("Area sconosciuta o duplicato UNMIG")
        try:
            amount = Decimal(value)
        except InvalidOperation as error:
            raise ValueError("Valore UNMIG non numerico") from error
        if not amount.is_finite() or amount < 0 or (unit == "Sm3" and amount != amount.to_integral_value()):
            raise ValueError("Valore UNMIG non valido")
        rows[(period, geo)] = amount
    if source == "mase_unmig_databook_2025":
        expected = {(str(y), g) for y in range(2004, 2025) for g in NATIONAL}
    elif source == "mase_unmig_report_2025":
        expected = {(f"2025-{m:02d}", g) for m in range(1, 13) for g in NATIONAL}
        expected |= {("2025", g) for g in (*NATIONAL, *("region:" + r for r in REGIONS), *("zone:" + z for z in ZONES))}
    elif source == "mase_unmig_report_2026_mar":
        expected = {(f"2026-{m:02d}", g) for m in (1, 2, 3) for g in NATIONAL}
    else:
        expected = {(f"2026-{m:02d}", g) for m in (1, 2) for g in NATIONAL}
    if set(rows) != expected:
        raise ValueError("Copertura della trascrizione incompleta o inattesa")
    # Public tables round historical figures and may contain small internal
    # inconsistencies. Preserve all reported values and expose discrepancies.
    result = [(period, geo, "production", report.unit, "year" if len(period) == 4 else "month",
               str(value), "transcribed_public_report") for (period, geo), value in sorted(rows.items())]
    return result


def observations(store=None):
    result = []
    for source, report in REPORTS.items():
        for period, geo, metric, unit, grain, value, flag in report_rows(source, read_report(source)):
            result.append(dict(period=period, geography=geo, metric=metric, unit=unit, grain=grain,
                               value=value, source_id=source, source_url=report.url, edition=report.label,
                               publisher=PUBLISHER, license_url=LICENSE_URL, source_flag=flag))
    if store is not None:
        # Native monthly observations supersede only older monthly editions.
        # Annual/regional transcriptions remain separately attributed.
        active = {(r["period"], r["geography"], r["grain"]): r for r in result}
        for snapshot in native_snapshots(store):
            for row in snapshot["rows"]:
                key = (row["period"], row["geography"], row["grain"])
                old = active.get(key)
                published = MONTHLY_PUBLICATION_DATES.get(old["source_id"], date.min) if old else date.min
                if old and "publication_date" in old:
                    published = date.fromisoformat(old["publication_date"])
                if date.fromisoformat(row["publication_date"]) >= published:
                    revisions = list(old.get("revisions", ())) if old else []
                    if old and old["value"] != row["value"]:
                        revisions.append({"old_value":old["value"], "new_value":row["value"],
                            "unit":row["unit"], "previous_source_id":old["source_id"],
                            "publication_date":row["publication_date"], "retrieved_at":row["retrieved_at"]})
                    active[key] = {**row, "revisions":revisions}
        result = list(active.values())
    return result


# Verified publication dates for archived monthly transcriptions. The mutable
# upstream URL is not proof that a later edition was available historically.
MONTHLY_PUBLICATION_DATES = {
    "mase_unmig_report_2025": date(2026, 4, 27),
    "mase_unmig_report_2026_feb": date(2026, 5, 22),
    "mase_unmig_report_2026_mar": date(2026, 7, 13),
}


def monthly_reference_rows(day, as_of):
    """Select the latest complete civil month and latest available vintage."""
    candidates = []
    for source, published in MONTHLY_PUBLICATION_DATES.items():
        if published > as_of:
            continue
        report = REPORT_VINTAGES[source]
        for period, geo, metric, unit, grain, value, flag in report_rows(source, read_report(source)):
            if grain == "month" and period < day.strftime("%Y-%m") and geo in NATIONAL:
                candidates.append(dict(period=period, geography=geo, unit=unit,
                    value=value, source_id=source, source_url=report.url,
                    edition=report.label, published_date=published.isoformat()))
    if not candidates:
        return []
    rank=max((r["period"],r["published_date"]) for r in candidates)
    return [r for r in candidates if (r["period"],r["published_date"])==rank]


def as_bcm(value, unit):
    amount = Decimal(value)
    if unit == "bcm":
        return amount
    if unit == "Sm3":
        return amount / Decimal(10**9)
    raise ValueError("Unità non supportata")


def national_gap(rows):
    """Total minus onshore/offshore; no automatic correction."""
    return rows["IT"] - rows["IT:onshore"] - rows["IT:offshore"]


def parse_index(text, acquired, *, cached=False, failed=False):
    """The publication cutoff is essential: later CSV columns contain placeholders."""
    plain = unescape(re.sub(r"<[^>]*>", "", text)).replace("\xa0", " ")
    pattern = r"(\d{1,2})\s+(" + "|".join(m.lower() for m in MONTHS) + r")\s+(\d{4})"
    match = re.search(r"Dati al\s+" + pattern + r"\s*[–−-]\s*aggiornamento (?:del\s+)?" + pattern, plain, re.I)
    paths = re.findall(r'href=[\"\'](?:https://unmig\.mase\.gov\.it)?(/wp-content/uploads/dati/produzione/produzione-\d{4}\.csv)[\"\']', text)
    links = ["https://unmig.mase.gov.it" + path for path in paths]
    if (not match or len(set(links)) != 1 or "creativecommons.org/licenses/by/4.0" not in text
            or not re.search(r"gas naturale\s*\(Sm[3³]\)", plain, re.I)):
        raise ValueError("Metadati della pubblicazione UNMIG non verificabili")
    def day(parts):
        d, m, y = parts
        return date(int(y), MONTHS.index(m.capitalize()) + 1, int(d))
    cutoff, published = day(match.groups()[:3]), day(match.groups()[3:])
    if (not cutoff <= published <= acquired.date() or
            cutoff.day != calendar.monthrange(cutoff.year, cutoff.month)[1] or
            not links[0].endswith(f"produzione-{cutoff.year}.csv")):
        raise ValueError("Date della pubblicazione UNMIG non coerenti")
    return {"coverage_to":cutoff.isoformat(), "publication_date":published.isoformat(),
            "source_url":links[0], "acquired":acquired.isoformat(), "cached":cached, "failed":failed}


def parse_native(text, acquired, *, coverage_to, publication_date, cached=False, failed=False):
    """Aggregate only published Gas rows; preserve standard volume and civil months."""
    cutoff, published = date.fromisoformat(coverage_to), date.fromisoformat(publication_date)
    if (acquired.utcoffset() is None or acquired > utc_now() or not cutoff <= published <= acquired.date()
            or cutoff.day != calendar.monthrange(cutoff.year, cutoff.month)[1]):
        raise ValueError("Edizione UNMIG non valida")
    if len(text.encode("utf-8")) > 2_000_000:
        raise ValueError("CSV UNMIG troppo grande")
    reader = csv.DictReader(StringIO(text.lstrip("\ufeff")), delimiter=";", strict=True)
    if reader.fieldnames != NATIVE_FIELDS:
        raise ValueError("Schema nativo UNMIG non riconosciuto")
    try:
        native_rows = list(reader)
    except csv.Error as error:
        raise ValueError("CSV UNMIG malformato") from error
    sums, seen, areas = {}, set(), {}
    for row in native_rows:
        if None in row or any(v is None for v in row.values()):
            raise ValueError("Riga nativa UNMIG incompleta")
        if row["Minerale"] not in ("Gas", "Olio", "Gasolina", "GPL"):
            raise ValueError("Minerale UNMIG sconosciuto")
        if row["Minerale"] != "Gas":
            continue
        if not re.fullmatch(r"\d{4}", row["Anno"]):
            raise ValueError("Anno UNMIG non valido")
        year, area = int(row["Anno"]), row["Ub"]
        identity = (year, area, row["Titolo"])
        if not 2004 <= year <= cutoff.year or area not in ("Terra", "Mare") or not row["Titolo"] or identity in seen:
            raise ValueError("Duplicato o perimetro UNMIG non valido")
        seen.add(identity)
        areas.setdefault(year, set()).add(area)
        amounts = [row[m] for m in (*MONTHS, "Totale")]
        if not all(re.fullmatch(r"\d{1,15}", v) for v in amounts):
            raise ValueError("Valore UNMIG assente o non valido")
        values = list(map(int, amounts))
        if sum(values[:-1]) != values[-1]:
            raise ValueError("Totale annuo della concessione UNMIG non riconciliato")
        for month, value in enumerate(values[:-1], 1):
            if date(year, month, 1) > cutoff:
                if value:
                    raise ValueError("CSV e copertura dichiarata UNMIG discordanti")
                continue  # unpublished zero placeholders are not observations
            key = (f"{year}-{month:02d}", "IT:onshore" if area == "Terra" else "IT:offshore")
            sums[key] = sums.get(key, 0) + value
    if set(areas) != set(range(2004, cutoff.year + 1)) or any(a != {"Terra", "Mare"} for a in areas.values()):
        raise ValueError("Copertura nativa UNMIG incompleta")
    for period in sorted({p for p, _ in sums}):
        sums[(period, "IT")] = sums[(period, "IT:onshore")] + sums[(period, "IT:offshore")]
    digest = sha256(text.encode("utf-8")).hexdigest()
    rows = []
    for (period, geo), value in sorted(sums.items()):
        first = date.fromisoformat(period + "-01")
        end = date(first.year + (first.month == 12), first.month % 12 + 1, 1)
        rows.append(dict(period=period, geography=geo, metric="production", unit="Sm3", grain="month",
            value=str(value), period_from=first.isoformat(), period_to=end.isoformat(), gas_day=None,
            source_id="mase_unmig_native:" + digest, source_url=f"https://unmig.mase.gov.it/wp-content/uploads/dati/produzione/produzione-{cutoff.year}.csv",
            publisher=PUBLISHER, license_url=LICENSE_URL, source_flag="aggregated_native_csv",
            edition="CSV nativo · pubblicazione " + publication_date, publication_date=publication_date,
            retrieved_at=acquired.isoformat(), quality_status="validated", dataset_version=digest))
    return {"rows":rows, "latest":cutoff.strftime("%Y-%m"), "acquired":acquired.isoformat(),
            "publication_date":publication_date, "coverage_to":coverage_to,
            "digest":digest, "cached":cached, "failed":failed}


def native_snapshots(store):
    """Bounded, offline read of retained editions; never touches another provider."""
    snapshots = {}
    for key, at, size in store.cached_entries(NATIVE_PREFIX, limit=8):
        match = re.fullmatch(re.escape(NATIVE_PREFIX) + r"(\d{4}-\d{2}-\d{2}):(\d{4}-\d{2}-\d{2})(?::[a-f0-9]{64})?", key)
        if not match or size > 2_000_000:
            continue
        try:
            raw = store.cached_bounded(key, max_bytes=2_000_000, fetched_at=at)
            if raw is None:
                continue
            result = parse_native(raw[1], datetime.fromisoformat(at), publication_date=match[1], coverage_to=match[2], cached=True)
            snapshots[(result["publication_date"], result["acquired"], result["digest"])] = result
        except (ValueError, TypeError, csv.Error):
            continue
    return [snapshots[k] for k in sorted(snapshots)]


def load_native(store, *, refresh=False):
    """Two small official files through existing cache/transport; scheduler only."""
    def retain(key, at, text):
        entries = [(key, at, text)]
        prior = store.cached_bounded(key, max_bytes=2_000_000)
        if prior and prior[1] != text:
            entries.append((key + ":" + sha256(prior[1].encode("utf-8")).hexdigest(), *prior))
        older = store.cached_entries(NATIVE_PREFIX, limit=100)
        superseded = [name for name, _, _ in older[5:] if name != key]
        store.cache_batch(entries, superseded=superseded, acquired=at)
    try:
        index = retrieve(store, key=INDEX_KEY, name=PUBLISHER, url=MASE_SOURCE,
            parse=parse_index, ttl=NATIVE_TTL, refresh=refresh, attempts=1, diagnostics=True,
            max_bytes=250_000, timeout=(3, 10))
        if index["failed"]:
            raise SourceUnavailable("Indice UNMIG non aggiornato", code=index.get("refresh_reason_code"),
                http_status=index.get("refresh_http_status"), retry_after_seconds=index.get("refresh_retry_after_seconds"))
        previous = native_snapshots(store)
        if previous and (previous[-1]["publication_date"] > index["publication_date"] or
                         previous[-1]["coverage_to"] > index["coverage_to"]):
            raise SourceUnavailable("Edizione UNMIG arretrata", code="period_mismatch")
        key = NATIVE_PREFIX + index["publication_date"] + ":" + index["coverage_to"]
        def parse(text, acquired, **flags):
            return parse_native(text, acquired, coverage_to=index["coverage_to"],
                                publication_date=index["publication_date"], **flags)
        return retrieve(store, key=key, name=PUBLISHER, url=index["source_url"], parse=parse,
            ttl=NATIVE_TTL, refresh=refresh, attempts=1, diagnostics=True, max_bytes=2_000_000,
            timeout=(3, 15), cache_result=retain)
    except SourceUnavailable as error:
        saved = native_snapshots(store)
        if saved:
            from .public_data import acquisition_diagnostic_fields
            detail = acquisition_diagnostic_fields(error)
            return {**saved[-1], "failed":True, "refresh_reason_code":detail["reason_code"],
                    "refresh_http_status":detail["http_status"],
                    "refresh_retry_after_seconds":detail.get("retry_after_seconds")}
        raise
