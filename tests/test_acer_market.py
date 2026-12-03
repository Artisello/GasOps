from datetime import datetime,timezone
from decimal import Decimal
import pytest
from gasops_app.acer_market import parse_lng,with_spreads,bundled_lng,balancing_rows,lng_export

NOW=datetime(2026,11,18,12,tzinfo=timezone.utc)
HEAD="Date,North-West Europe price (EUR/MWh),South Europe price (EUR/MWh),EU price (EUR/MWh),LNG Benchmark (EUR/MWh)\n"


def test_public_archive_and_benchmark():
    result=bundled_lng()
    assert len(result.rows)==19
    assert result.rows[0]["date"]=="2026-09-01"
    assert result.rows[-1]["eu"]==Decimal("74.114")
    assert with_spreads(result.rows)[-1]["south_minus_nwe"]==Decimal("0.965")
    assert "ACER" in lng_export(result)
    rows=balancing_rows()
    assert len(rows)==47
    it={r["metric"]:r["value"] for r in rows if r["zone"]=="IT"}
    assert it=={"imbalance_share":Decimal("9.7"),"net_adjusted_neutrality":Decimal("0.03")}


def test_missing_signed_and_idempotent():
    line="2026.11.11,85.215,84.653,84.573,-2.079\n"
    result=parse_lng(HEAD+line+line+"2026.11.12,,NA,80.0,\n",NOW)
    assert len(result.rows)==2
    assert result.rows[0]["benchmark"]==Decimal("-2.079")
    assert with_spreads(result.rows)[0]["south_minus_nwe"]==Decimal("-0.562")
    assert with_spreads(result.rows)[1]["south_minus_nwe"] is None


@pytest.mark.parametrize("text",[HEAD+"2026-11-19,1,2,3,4\n",HEAD+"2026-11-10,1,2,3,4\n2026-11-10,1,2,3,5\n",
    HEAD.replace("EUR/MWh","USD/MMBtu")+"2026-11-10,1,2,3,4\n",
    HEAD+"2026-11-10,1,2,NaN,4\n","<html>bad</html>"])
def test_invalid_csv(text):
    with pytest.raises(ValueError):
        parse_lng(text,NOW)


def test_acer_rejects_mixed_date_separators_and_naive_acquisition():
    with pytest.raises(ValueError):parse_lng(HEAD+"2026.11-17,1,2,3,4\n",NOW)
    with pytest.raises(ValueError):parse_lng(HEAD+"2026-11-17,1,2,3,4\n",NOW.replace(tzinfo=None))


def test_acer_health_recovers_persistent_csv_but_not_future_or_corrupt_data(tmp_path,monkeypatch):
    from gasops_app.acer_market import CACHE_KEY
    from gasops_app.source_health import session_health
    from gasops_app.store import Store
    from gasops_app.public_data import requests
    from datetime import timedelta
    store=Store(tmp_path/"acer.sqlite3")
    monkeypatch.setattr(requests,"get",lambda *a,**k:pytest.fail("Unexpected network request"))
    def row():
        return next(r for r in session_health({},NOW,store=store) if r["source"]=="ACER · LNG")
    at=NOW-timedelta(hours=1)
    store.cache(CACHE_KEY,at.isoformat(),HEAD+"2026-11-17,1,2,3,4\n")
    result=row()
    assert result["valid"]==1 and result["cached"] and result["restored_from_cache"]
    assert result["acquired"]==at.isoformat() and result["attempt_outcome"]=="not_recorded"
    store.cache(CACHE_KEY,NOW.isoformat(),"<html>not csv</html>")
    assert row()["valid"]==0
    store.cache(CACHE_KEY,(NOW+timedelta(hours=1)).isoformat(),HEAD+"2026-11-17,1,2,3,4\n")
    assert row()["valid"]==0


def test_health_does_not_backdate_eu_when_benchmark_missing():
    from gasops_app.source_health import _acer
    at=datetime(2026,11,30,19,31,tzinfo=timezone.utc)
    result=parse_lng(HEAD+"2026-11-27,86.523,86.866,86.598,3.402\n2026-11-30,85.195,85.198,85.391,\n",at)
    health=_acer({"acer_lng_result_v1":result},at)
    assert health["valid"]==1 and health["expected"]==2
    assert health["latest"]=="2026-11-27"
    assert health["metric_coverage"]["eu"]["valid"]==2
    assert health["metric_coverage"]["eu"]["latest"]=="2026-11-30"
    assert health["metric_coverage"]["eu"]["status"]=="Copertura verificata"
    assert health["metric_coverage"]["benchmark"]["valid"]==1
    assert health["metric_coverage"]["benchmark"]["latest"]=="2026-11-27"
    assert health["metric_coverage"]["benchmark"]["status"]=="Da verificare"


def test_health_missing_series_never_becomes_zero_or_qualified():
    from gasops_app.source_health import _acer
    r=parse_lng(HEAD+"2026-11-17,1,2,3,\n",NOW)
    health=_acer({"acer_lng_result_v1":r},NOW)
    assert health["metric_coverage"]["benchmark"]["valid"]==0
    assert health["metric_coverage"]["benchmark"]["latest"] is None
    assert health["valid"]==0


def test_health_uses_24_hour_acer_cache_ttl_and_failed_refresh():
    from gasops_app.source_health import _acer
    from datetime import timedelta
    from dataclasses import replace
    r=parse_lng(HEAD+"2026-11-17,1,2,3,4\n",NOW)
    state={"acer_lng_result_v1":r}
    assert not _acer(state,NOW+timedelta(hours=23))["metric_coverage"]["eu"]["stale"]
    assert _acer(state,NOW+timedelta(hours=25))["metric_coverage"]["eu"]["stale"]
    assert _acer({"acer_lng_result_v1":replace(r,failed=True)},NOW)["metric_coverage"]["eu"]["refresh_failed"]
