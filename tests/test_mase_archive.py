from decimal import Decimal

import pytest

from gasops_app.mase_archive import REPORTS, observations, read_report, report_rows, as_bcm
from gasops_app.warehouse import Warehouse


def test_archive_coverage_and_units():
    rows = observations()
    national = {(r["period"], r["grain"]): r for r in rows if r["geography"] == "IT"}
    assert len(rows) == 126
    assert len([r for r in national.values() if r["grain"] == "year"]) == 22
    assert national[("2004","year")]["value"] == "12.92"
    assert national[("2025","year")]["value"] == "3233083852"
    assert national[("2026-02","month")]["value"] == "219274031"
    assert national[("2026-03","month")]["value"] == "237191211"
    assert ("2026-04","month") not in national
    assert as_bcm("3233083852", "Sm3") == Decimal("3.233083852")
    assert as_bcm("12.92", "bcm") == Decimal("12.92")


def test_reports_ingested_idempotently(tmp_path):
    w = Warehouse(tmp_path / "w.db")
    for source in REPORTS:
        raw = read_report(source)
        assert w.ingest(source, raw)["status"] == "validated"
        assert not w.ingest(source, raw)["new_snapshot"]
    assert sum(r["observations"] for r in w.manifest()) == len(observations())


def test_report_missing_or_wrong_unit():
    source = "mase_unmig_databook_2025"
    raw = read_report(source)
    with pytest.raises(ValueError):
        report_rows(source, raw.replace(b"12.92,bcm", b"12.92,Sm3"))
    with pytest.raises(ValueError):
        report_rows(source, b"\n".join(raw.splitlines()[:-1]))


def test_previous_edition_preserved_without_duplicate_active_months(tmp_path):
    old="mase_unmig_report_2026_feb"
    previous=report_rows(old,read_report(old))
    assert next(r[5] for r in previous if r[0]=="2026-02" and r[1]=="IT")=="218708141"
    active=observations()
    assert len({(r["period"],r["geography"],r["grain"]) for r in active})==len(active)
    w=Warehouse(tmp_path/"vintages.db")
    assert w.ingest(old,read_report(old))["status"]=="validated"
    assert w.ingest("mase_unmig_report_2026_mar",read_report("mase_unmig_report_2026_mar"))["status"]=="validated"
    assert sum(r["observations"] for r in w.manifest())==15
