from datetime import date, datetime, timedelta, timezone
import json
from threading import Event

import pytest
import requests

from gasops_app import operational_acquisition as ops, public_data
from gasops_app.balancing_cockpit import inventory_state
from gasops_app.entsog import QUERY_POINTS, combine, load, parse_month
from gasops_app.gas_calendar import closed_gas_day, gas_day_bounds
from gasops_app.gas_data import source_context
from gasops_app.italian_network import load_network_assets, verified_bindings
from gasops_app.italian_network_page import _status_state
from gasops_app.operational_sources import load_agsi
from gasops_app.store import Store
from gasops_app.system_status import build_status

NOW = datetime(2026,11,26,10,tzinfo=timezone.utc)
DAY = closed_gas_day(NOW)


class Response:
    status_code=200
    def __init__(self, data):
        self.data = data
    def __enter__(self):
        return self
    def __exit__(self, *args):
        pass
    def raise_for_status(self):
        pass
    def iter_content(self, **_):
        yield json.dumps(self.data).encode()


def flow(point, day, value, at):
    first,last=gas_day_bounds(day)
    direction="entry" if point.endswith("entry") else "exit"
    return {"operatorKey":point[:11],"pointKey":point[11:-len(direction)],"directionKey":direction,
            "indicator":"Physical Flow","periodType":"day","unit":"kWh/d","periodFrom":first.isoformat(),
            "periodTo":last.isoformat(),"value":value,"lastUpdateDateTime":at.isoformat(),"flowStatus":"Confirmed"}


@pytest.fixture
def provider(monkeypatch,tmp_path):
    network=load_network_assets()
    store=Store(tmp_path/"state.sqlite3")
    run={"now":NOW,"requests":[],"value":1_000_000,"error":False,"fail_day":None}
    monkeypatch.setattr(public_data,"utc_now",lambda:run["now"])

    def get(url,params,**kw):
        run["requests"].append((url,params))
        if run["error"]:
            raise requests.Timeout()
        if "operatorpointdirections" in url:
            rows=network.sources["opd"]["rows"]
            return Response({"operatorPointDirections":rows,"meta":{"count":len(rows),"total":len(rows)}})
        first,last=map(date.fromisoformat,(params["from"],params["to"]))
        days=[first+timedelta(days=i) for i in range((last-first).days+1)]
        if "operationaldatas" in url:
            points=params["pointDirection"].split(",")
            rows=[flow(p,d,run["value"],run["now"]-timedelta(minutes=1)) for p in points for d in days
                  if run["fail_day"]!=d or p in QUERY_POINTS]
            return Response({"operationalData":rows,"meta":{"count":len(rows),"total":len(rows),"offset":0}})
        assert kw["headers"]["x-key"]=="fixture"
        rows=[{"code":"IT","gasDayStart":d.isoformat(),"status":"C","gasInStorage":30,"withdrawal":10,
               "injection":8,"workingGasVolume":60,"full":50,"inventory":{"gwh":15,"lng":5},
               "sendOut":7,"dtmi":20,"dtrs":10} for d in days if d!=run.get("inventory_gap")]
        return Response({"last_page":1,"data":rows})

    monkeypatch.setattr(public_data.requests,"get",get)
    return network,store,run


def acquire(network,store,run,**kwargs):
    now=run["now"]
    work=ops.plan(network,ops.journal(store),now,api_key="fixture",**kwargs)
    ops.synchronize(store,network,work,now,api_key="fixture",clock=lambda:now,pause=0)
    return work


def observed(network,store,now,day):
    flags=ops.journal(store)
    state={"operational_acquisition":flags}
    context=source_context(network,(),state,now,store=store,first=day,last=day)
    return build_status(network,context["snapshots"],_status_state(context,state,now,day),now,gas_day=day)


def test_cold_backfills_90_days_and_reopens_persistent_sources(provider):
    network,store,run=provider
    batch=acquire(network,store,run)
    counts=ops.journal(store)["attempts"]
    assert set(counts)=={"srg","agsi","alsi",*(p.point_direction for p in verified_bindings(network))}
    assert all(len(attempts)==90 for attempts in counts.values())
    assert all((last-first).days<28 for p,_,_,first,last,_ in batch if p in ("srg","network"))
    persistent=Store(store.path)
    for day in (DAY,DAY-timedelta(days=89)):
        status=observed(network,persistent,NOW,day)
        assert status.entry_flow_observed.coverage.valid==6 and status.entry_flow_observed.value==6
        assert status.storage_level.value==30 and status.lng_sendout.value==7
        assert status.demand_actual.value==3
        assert all(c.measure.gas_day==day for c in status.components)
    assert not acquire(network,persistent,run)


def test_published_stock_keeps_its_own_day_and_srg_cache_feeds_daily_models(provider):
    network,store,run=provider
    run["inventory_gap"]=DAY
    acquire(network,store,run)
    state = {"operational_acquisition":ops.journal(store)}
    context = source_context(network,(),state,NOW,store=store,first=DAY-timedelta(days=1),last=DAY)
    status = build_status(network,context["snapshots"],_status_state(context,state,NOW,DAY),NOW,gas_day=DAY)
    assert status.storage_level.gas_day==DAY-timedelta(days=1)
    assert status.storage_level.value==30
    assert status.demand_actual.value==3
    assert next(c.measure for c in status.components if c.id=="withdrawal").value is None
    # Forecasting and report sources can open the same cache with networking off.
    requests_before = len(run["requests"])
    with public_data.cached_only():
        bundle,_ = load(store,now=NOW)
        inventory = load_agsi(store,"fixture","IT",now=NOW)
    assert len(inventory["frame"])==89 and not inventory["failed"]
    assert bundle.origin.latest_period==DAY.isoformat() and len(bundle.rows)>=90
    assert len(run["requests"])==requests_before


def test_incremental_tail_keeps_history_and_reconciles_revisions(provider):
    network,store,run=provider
    acquire(network,store,run)
    run.update(now=NOW+timedelta(days=1),value=2_000_000,requests=[])
    batch=acquire(network,store,run)
    closed=closed_gas_day(run["now"])
    assert batch and all(closed-timedelta(days=6)<=a<=b<=closed for _,_,_,a,b,_ in batch)
    assert observed(network,store,run["now"],closed).entry_flow_observed.value==12
    assert observed(network,store,run["now"],DAY).entry_flow_observed.value==12
    assert observed(network,store,run["now"],DAY-timedelta(days=20)).entry_flow_observed.value==6


def test_missing_selected_day_and_dst_use_exact_gas_period(provider):
    network,store,run=provider
    day=date(2025,10,25)
    work=acquire(network,store,run,first=day,last=day)
    assert len(work)==19 and all(first==last==day for _,_,_,first,last,_ in work)
    report=observed(network,store,NOW,day)
    assert report.hours==25 and report.entry_flow_observed.value==6 and report.lng_sendout.value==7
    assert observed(network,store,NOW,day+timedelta(days=1)).entry_flow_observed.value is None


def test_failed_refresh_preserves_last_valid_acquisition_and_rate_limits_retry(provider):
    network,store,run=provider
    acquire(network,store,run,first=DAY,last=DAY)
    run.update(now=NOW+timedelta(minutes=2),error=True)
    acquire(network,store,run,first=DAY,last=DAY,force=True)
    report=observed(network,Store(store.path),run["now"],DAY)
    assert report.entry_flow_observed.value==6 and report.entry_flow_observed.freshness=="stale"
    assert report.entry_flow_observed.retrieved_at==NOW
    assert report.demand_actual.value==3 and report.demand_actual.freshness=="stale"
    assert report.storage_level.value==30 and report.storage_level.freshness=="stale"
    assert not acquire(network,store,run,first=DAY,last=DAY,force=True)


def test_latest_day_prefers_broad_actual_coverage(provider):
    network,store,run=provider
    prior=DAY-timedelta(days=1)
    run["fail_day"]=DAY
    acquire(network,store,run,first=prior,last=DAY)
    context=source_context(network,(),{},NOW,store=store,first=prior,last=DAY)
    result=build_status(network,context["snapshots"],inventory_state(context,{},None),NOW)
    assert result.latest_observed_gas_day==DAY and result.gas_day==prior
    # A specific day with no physical publications is still eligible for retry.
    batch=ops.plan(network,ops.journal(store),NOW+timedelta(minutes=16),first=DAY,last=DAY)
    assert len(batch)==16 and all(task[0]=="network" for task in batch)


def test_only_newest_dated_sector_edition_counts():
    earlier=NOW-timedelta(hours=2)
    later=NOW-timedelta(hours=1)
    rows=[flow(point,DAY,1_000_000,earlier) for point in QUERY_POINTS]
    rows.append(flow(QUERY_POINTS[0],DAY,2_000_000,later))
    payload={"operationalData":rows}
    parsed=parse_month(payload,DAY,DAY,NOW)
    assert parsed.values[DAY,"distribution_gwh"]==2
    late_fetch = parse_month({"operationalData":rows[:-1]},DAY,DAY,NOW+timedelta(hours=1))
    bundle = combine([parsed,late_fetch],DAY,DAY)
    assert bundle.rows.iloc[0]["distribution_gwh"]==2


def test_entsog_quota_rejection_defers_other_requests_in_the_batch(provider,monkeypatch):
    network,store,run=provider
    errors = []
    def capped(*args,**kwargs):
        errors.append(True)
        raise ops.SourceUnavailable("ENTSOG: HTTP 429.")
    monkeypatch.setattr(ops,"load_range",capped)
    monkeypatch.setattr(ops,"load_catalog",lambda *a,**kw:pytest.fail("Quota already reached"))
    acquire(network,store,run,first=DAY,last=DAY)
    assert len(errors)==1 and len(run["requests"])==2  # GIE is a separate provider.
    saved=ops.journal(store)
    assert "network" not in saved["connections"]
    assert set(saved["attempts"])=={"srg","agsi","alsi"}
    assert ops.failures(saved,DAY)=={"srg"}
    assert not acquire(network,store,run,first=DAY,last=DAY)
    assert len(ops.plan(network,saved,NOW+timedelta(minutes=30),first=DAY,last=DAY))==17


def test_concurrent_sessions_share_one_work_item(monkeypatch,tmp_path):
    store=Store(tmp_path/"shared.sqlite3")
    network=load_network_assets()
    start,finish=Event(),Event()
    calls=[]
    def worker(*_,**__):
        calls.append(1)
        start.set()
        finish.wait(3)
    monkeypatch.setattr(ops,"network_allowed",lambda:True)
    monkeypatch.setattr(ops,"synchronize",worker)
    job=ops.schedule(store,network,NOW,sources=("srg",))
    try:
        assert start.wait(2)
        second=ops.schedule(Store(store.path),network,NOW,sources=("srg",))
        assert second is job and calls==[1]
    finally:
        finish.set()
        job.result(timeout=4)


def test_background_cache_continues_without_a_session_and_is_shared(monkeypatch,tmp_path):
    store=Store(tmp_path/"shared.sqlite3")
    started,release,repeated=Event(),Event(),Event()
    calls=[]
    def schedule(db,network,now,**options):
        calls.append(options)
        if len(calls)==1:
            started.set()
            release.wait(3)
        db.cache("public-fixture",now.isoformat(),str(len(calls)))
        if len(calls)>1:repeated.set()
    monkeypatch.setattr(ops,"network_allowed",lambda:True)
    monkeypatch.setattr(ops,"schedule",schedule)
    monkeypatch.setattr(ops,"BACKGROUND_INTERVAL",.01)
    worker=ops.start_background(store,api_key="fixture")
    try:
        assert started.wait(2)
        reopened=Store(store.path)
        assert ops.start_background(reopened,api_key="fixture",weather=True) is worker
        assert ops.background_active(reopened)
        assert reopened.cached("public-fixture") is None
        release.set()
        assert repeated.wait(2)
        assert int(reopened.cached("public-fixture")[1])>=2
        assert calls[-1]["weather"] and calls[-1]["maintain_current"]
        assert calls[-1]["forecast_history"] and calls[-1]["include_current_iip"]
    finally:
        release.set()
        worker.stop.set()
        worker.thread.join(3)
    assert not ops.background_active(store)


def test_background_keeps_running_after_worker_failure(monkeypatch,tmp_path):
    from concurrent.futures import Future
    store=Store(tmp_path/"shared.sqlite3")
    resumed=Event()
    calls=[]
    failed=Future()
    failed.set_exception(RuntimeError("fixture"))
    def schedule(*a,**kw):
        calls.append(True)
        if len(calls)==1:return failed
        resumed.set()
    monkeypatch.setattr(ops,"network_allowed",lambda:True)
    monkeypatch.setattr(ops,"schedule",schedule)
    monkeypatch.setattr(ops,"BACKGROUND_INTERVAL",.01)
    worker=ops.start_background(store)
    try:
        assert resumed.wait(2)
    finally:
        worker.stop.set()
        worker.thread.join(3)


def test_background_stays_off_in_cache_only_context(tmp_path,monkeypatch):
    store=Store(tmp_path/"offline.sqlite3")
    monkeypatch.setattr(ops,"network_allowed",public_data.network_allowed)
    with public_data.cached_only():
        assert ops.start_background(store) is None
    assert not ops.background_active(store)


def test_slow_monthly_provider_does_not_delay_current_checkpoint(monkeypatch,tmp_path):
    from gasops_app import monthly_recovery
    store=Store(tmp_path/"shared.sqlite3")
    network=load_network_assets()
    release,attempted=Event(),Event()
    monkeypatch.setattr(ops,"network_allowed",lambda:True)
    monkeypatch.setattr(monthly_recovery,"plan",lambda *a,**kw:("eurostat",))
    monkeypatch.setattr(monthly_recovery,"recover",lambda *a,**kw:release.wait(3))
    def read(*args,**kwargs):
        attempted.set()
        return parse_month({"operationalData":[]},DAY,DAY,NOW)
    monkeypatch.setattr(ops,"load_range",read)
    job=ops.schedule(store,network,NOW,first=DAY,last=DAY,monthly=True,sources=("srg",))
    try:
        assert attempted.wait(2) and not job.done()
    finally:
        release.set()
        job.result(timeout=4)
    lanes=ops.journal(store)["cycle"]
    assert lanes["entsog"]["attempted"]==1 and lanes["monthly"]["state"]=="completed"


def test_agsi_arithmetic_review_still_records_received_measure(provider,monkeypatch):
    network,store,run=provider
    body={"last_page":1,"data":[{"code":"IT","gasDayStart":str(DAY),"status":"C",
        "gasInStorage":"30","withdrawal":"688","injection":"103.76","netWithdrawal":"584.3"}]}
    monkeypatch.setattr(public_data.requests,"get",lambda *a,**kw:Response(body))
    acquire(network,store,run,first=DAY,last=DAY,sources=("agsi",))
    saved=ops.journal(store)
    assert saved["attempts"]["agsi"][str(DAY)][1:]==[True,True]
    assert saved["agsi_flow_revisions"][str(DAY)][-1]["consistency"]=="discrepancy"


def test_partial_point_refresh_preserves_original_cells_after_reopen(provider,monkeypatch):
    from gasops_app.italian_network_sources import load_point
    from gasops_app.italian_network import merge_observations
    network,store,run=provider
    binding=verified_bindings(network)[0]
    first=DAY-timedelta(days=1)
    old=load_point(store,binding,first,DAY,now=NOW)
    later=NOW+timedelta(minutes=2)
    run["now"]=later
    updated=flow(binding.point_direction,DAY,2_000_000,later-timedelta(minutes=1))
    monkeypatch.setattr(public_data.requests,"get",lambda *a,**kw:Response(
        {"operationalData":[updated],"meta":{"count":1,"offset":0,"total":2}}))
    review=load_point(store,binding,first,DAY,now=later,refresh=True)
    assert review.partial and review.partial_reasons==("pagination_unverified",)
    context=source_context(network,(),{},later,store=Store(store.path),first=first,last=DAY)
    restored={o.gas_day:o for o in merge_observations(context["snapshots"])}
    assert restored[first].retrieved_at==old.acquired and restored[first].value==1
    assert restored[DAY].retrieved_at==later and restored[DAY].value==2


def test_expected_entsog_series_remain_visible_when_empty(provider):
    network,store,run=provider
    cold=observed(network,store,NOW,DAY)
    acquire(network,store,run,first=DAY,last=DAY,sources=("network",))
    warm=observed(network,store,NOW,DAY)
    before={r["series_id"]:r for r in cold.source_health if r["series_id"].startswith("ENTSOG:")}
    after={r["series_id"]:r for r in warm.source_health if r["series_id"].startswith("ENTSOG:")}
    assert before.keys()==after.keys() and len(before)==8*len(verified_bindings(network))
    assert all(r["received"]==0 and r["validated"]==0 for r in before.values())
    assert all(r["gas_day"]==str(DAY) and r["expected"]==before[k]["expected"] for k,r in after.items())
    flows=[r for r in after.values() if r["indicator"]=="Physical Flow"]
    assert all(r["requested"]==r["received"]==r["validated"]==1 for r in flows)


def test_empty_point_response_keeps_the_original_edition(provider,monkeypatch):
    from gasops_app.italian_network_sources import load_point
    network,store,run=provider
    binding=verified_bindings(network)[0]
    old=load_point(store,binding,DAY,DAY,now=NOW)
    later=NOW+timedelta(minutes=2)
    run["now"]=later
    monkeypatch.setattr(public_data.requests,"get",lambda *a,**kw:Response(
        {"operationalData":[],"meta":{"count":0,"total":0,"offset":0}}))
    result=load_point(store,binding,DAY,DAY,now=later,refresh=True)
    assert result.no_observation and result.cached and result.partial and not result.failed
    assert result.acquired==old.acquired and result.records==old.records


def test_retry_after_persists_across_reopen(provider,monkeypatch):
    network,store,run=provider
    class Limited(Response):
        status_code=429
        headers={"Retry-After":"7200"}
        def raise_for_status(self):
            raise requests.HTTPError(response=self)
    monkeypatch.setattr(public_data.requests,"get",lambda *a,**kw:Limited({}))
    acquire(network,store,run,first=DAY,last=DAY,sources=("srg",))
    saved=ops.journal(Store(store.path))
    assert saved["provider_retry_at"]["entsog"]==(NOW+timedelta(hours=2)).isoformat()
    assert not ops.plan(network,saved,NOW+timedelta(hours=1),first=DAY,last=DAY,force=True,sources=("srg",))
    assert ops.plan(network,saved,NOW+timedelta(hours=2),first=DAY,last=DAY,sources=("srg",))


def test_gie_empty_publication_is_not_failed_refresh(provider):
    network,store,run=provider
    run["inventory_gap"]=DAY
    acquire(network,store,run,first=DAY,last=DAY,sources=("agsi","alsi"))
    j=ops.journal(store)
    for source in ("agsi","alsi"):
        h=j["connections"][source]
        assert h["outcome"]=="no_observation" and h["partial"] and not h["failed"]
        assert j["attempts"][source][DAY.isoformat()][1:]==[True,False]
    assert not ops.failures(j,DAY)
    run.update(now=NOW+timedelta(minutes=16),inventory_gap=None)
    acquire(network,store,run,first=DAY,last=DAY,sources=("agsi","alsi"))
    assert all(ops.journal(store)["connections"][s]["outcome"]=="acquired" for s in ("agsi","alsi"))


def test_empty_gie_refresh_preserves_exact_cache_timestamp(provider):
    network,store,run=provider
    acquire(network,store,run,first=DAY,last=DAY,sources=("agsi",))
    run.update(now=NOW+timedelta(minutes=2),inventory_gap=DAY)
    acquire(network,store,run,first=DAY,last=DAY,sources=("agsi",),force=True)
    j=ops.journal(store)
    assert j["connections"]["agsi"]["outcome"]=="no_observation"
    assert j["attempts"]["agsi"][DAY.isoformat()][1:]==[True,False]
    raw=store.cached(f"agsi-public-range-v1:IT:{DAY}:{DAY}")
    assert raw[0]==NOW.isoformat()
    result=load_agsi(store,"fixture","IT",first=DAY,last=DAY,now=run["now"],refresh=True)
    assert result["no_observation"] and not result["failed"] and result["cached"]
    assert result["acquired"]==NOW and result["frame"].iloc[0]["stock_twh"]==30


def test_gie_transport_failure_is_distinct_from_empty_publication(provider):
    network,store,run=provider
    run["error"]=True
    acquire(network,store,run,first=DAY,last=DAY,sources=("agsi","alsi"))
    j=ops.journal(store)
    for source in ("agsi","alsi"):
        h=j["connections"][source]
        assert h["outcome"]=="failed" and h["failed"] and not h["no_observation"]
        assert h["reason_code"]=="timeout"
    assert ops.failures(j,DAY)=={"agsi","alsi"}


def test_gie_parser_failure_reaches_operational_journal_and_health(provider,monkeypatch):
    from gasops_app.source_health import session_health
    network,store,run=provider
    acquire(network,store,run,first=DAY,last=DAY,sources=("agsi",))
    run["now"]=NOW+timedelta(minutes=2)
    monkeypatch.setattr(public_data.requests,"get",lambda *a,**k:Response({
        "data":[{"code":"IT","gasDayStart":DAY.isoformat(),"status":"C","gasInStorage":30}],
        "last_page":2}))
    acquire(network,store,run,first=DAY,last=DAY,sources=("agsi",),force=True)
    saved=ops.journal(store)
    diagnostic=saved["connections"]["agsi"]
    assert diagnostic["outcome"]=="failed"
    assert diagnostic["reason_code"]=="pagination_incomplete"
    raw=store.cached(f"agsi-public-range-v1:IT:{DAY}:{DAY}")
    assert raw[0]==NOW.isoformat()
    rows=session_health({"operational_acquisition":saved},run["now"])
    row=next(r for r in rows if r["source"]=="GIE · AGSI+")
    assert row["attempt_reason_code"]=="pagination_incomplete"
    assert row["attempt_http_status"] is None


def test_health_hydration_recovers_full_srg_window_without_changing_day_balance(provider):
    from gasops_app.source_health import session_health
    from gasops_app.live_sources import BUNDLES
    network,store,run=provider
    acquire(network,store,run,first=DAY-timedelta(days=13),last=DAY,sources=("srg","agsi","alsi"))
    state={"operational_acquisition":ops.journal(store)}
    context=source_context(network,(),state,NOW,store=store,first=DAY,last=DAY)
    state=_status_state(context,state,NOW,DAY)
    before=build_status(network,context["snapshots"],state,NOW,gas_day=DAY)
    prior=state[BUNDLES]["daily"]
    calls=len(run["requests"])
    after=build_status(network,context["snapshots"],state,NOW,gas_day=DAY,health_store=Store(store.path))
    assert after.demand_actual==before.demand_actual
    assert after.components==before.components
    assert after.event_monitoring==before.event_monitoring
    assert state[BUNDLES]["daily"] is prior
    assert len(run["requests"])==calls
    row=next(r for r in after.source_health if r["source"]=="ENTSOG · prelievi")
    assert row["valid"]==14 and row["expected"]==14 and row["cached"]
    rows=session_health({},NOW,store=Store(store.path))
    assert all(next(r for r in rows if r["source"]==source)["valid"]==14
               for source in ("GIE · AGSI+","GIE · ALSI"))
    assert len(run["requests"])==calls


def test_stock_only_response_does_not_finish_storage_flow_acquisition(provider,monkeypatch):
    network,store,run=provider
    monkeypatch.setattr(public_data.requests,"get",lambda *a,**k:Response({
        "last_page":1,"data":[{"code":"IT","gasDayStart":DAY.isoformat(),"status":"C","gasInStorage":30}]}))
    acquire(network,store,run,first=DAY,last=DAY,sources=("agsi",))
    saved=ops.journal(store)
    assert saved["attempts"]["agsi"][str(DAY)][1:]==[True,False]
    assert saved["connections"]["agsi"]["outcome"]=="partial"
    assert not ops.plan(network,saved,NOW+timedelta(minutes=14),api_key="fixture",first=DAY,last=DAY,sources=("agsi",))
    assert ops.plan(network,saved,NOW+timedelta(minutes=16),api_key="fixture",first=DAY,last=DAY,sources=("agsi",))


def test_srg_cached_fallback_preserves_rate_limit_and_defers_network(provider,monkeypatch):
    network,store,run=provider
    acquire(network,store,run,first=DAY,last=DAY,sources=("srg",))
    run["now"]=NOW+timedelta(minutes=2)
    calls=[]
    class Limited(Response):
        status_code=429
        def raise_for_status(self):
            raise requests.HTTPError(response=self)
    def get(url,params,**kwargs):
        calls.append(url)
        return Limited({})
    monkeypatch.setattr(public_data.requests,"get",get)
    acquire(network,store,run,first=DAY,last=DAY,force=True,sources=("srg","network"))
    saved=ops.journal(store)
    assert len(calls)==1
    assert saved["connections"]["srg"]["reason_code"]=="rate_limit"
    assert saved["connections"]["srg"]["http_status"]==429
    assert "network" not in saved["connections"]
    assert store.cached(f"entsog-srg-window-v1:{DAY}:{DAY}")[0]==NOW.isoformat()


def test_late_network_page_429_defers_remaining_points(provider,monkeypatch):
    from gasops_app.italian_network_sources import Snapshot
    network,store,run=provider
    calls=[]
    def limited(store,binding,first,last,**kw):
        calls.append(binding.point_direction)
        return Snapshot(binding.point_direction,(),first,last,NOW,
                        failed=True,partial=True,warnings=("Pagina successiva non disponibile",),
                        refresh_reason_code="rate_limit",refresh_http_status=429)
    monkeypatch.setattr(ops,"load_point",limited)
    acquire(network,store,run,first=DAY,last=DAY,sources=("network",))
    saved=ops.journal(store)
    assert len(calls)==1 and set(saved["attempts"])=={calls[0]}
    assert saved["connections"]["network"]["http_status"]==429
    assert saved["connections"]["network"]["reason_code"]=="rate_limit"
    assert saved["connections"]["network"]["partial"]
    assert not ops.plan(network,saved,NOW+timedelta(minutes=1),sources=("network","srg"))


def test_automatic_gie_missing_day_waits_for_publication_but_manual_does_not(provider):
    network,store,run=provider
    run["inventory_gap"]=DAY
    acquire(network,store,run,sources=("agsi","alsi"))
    saved=ops.journal(store)
    before=NOW+timedelta(minutes=16)
    opts={"api_key":"fixture","sources":("agsi","alsi")}
    assert not ops.plan(network,saved,before,**opts)
    assert ops.plan(network,saved,before,first=DAY,last=DAY,**opts)
    assert ops.plan(network,saved,before,force=True,**opts)
    after=NOW.replace(hour=19)
    work=ops.plan(network,saved,after,**opts)
    assert len(work)==2 and all(a==b==DAY for _,_,_,a,b,_ in work)


def test_network_batch_retains_404_after_successful_point(provider,monkeypatch):
    network,store,run=provider
    bindings=list(verified_bindings(network))[:2]
    failing,successful=bindings
    original=ops.load_point
    def mixed(store,binding,*args,**kwargs):
        if binding.point_direction==failing.point_direction:
            raise ops.SourceUnavailable("ENTSOG: HTTP 404.",code="http_error",http_status=404)
        return original(store,binding,*args,**kwargs)
    monkeypatch.setattr(ops,"load_point",mixed)
    work=tuple(("network",b.point_direction,b,DAY,DAY,False) for b in bindings)
    ops.synchronize(store,network,work,NOW,clock=lambda:NOW,pause=0)
    saved=ops.journal(store)
    summary=saved["connections"]["network"]
    assert summary["outcome"]=="failed"
    assert summary["valid"]==1 and summary["attempted"]==2
    assert summary["http_status"]==404 and summary["reason_code"]=="http_error"
    assert not summary["no_observation"]
    assert saved["request_attempts"][failing.point_direction]["http_status"]==404
    assert saved["request_attempts"][successful.point_direction]["http_status"] is None


def test_older_srg_404_keeps_exact_day_cooldown(provider,monkeypatch):
    network,store,run=provider
    older=DAY-timedelta(days=10)
    acquire(network,store,run,first=DAY,last=DAY,sources=("srg",))
    def missing(*args,**kwargs):
        raise ops.SourceUnavailable("ENTSOG: HTTP 404.",code="http_error",http_status=404)
    monkeypatch.setattr(ops,"load_range",missing)
    run["now"]=NOW+timedelta(minutes=2)
    acquire(network,store,run,first=older,last=older,sources=("srg",))
    saved=ops.journal(Store(store.path))
    assert saved["request_attempts"]["srg"]["last"]==str(DAY)
    assert saved["daily_request_failures"]["srg"][str(older)]["http_status"]==404
    assert not ops.plan(network,saved,run["now"]+timedelta(minutes=16),first=older,last=older,sources=("srg",))
    assert not ops.plan(network,saved,run["now"]+timedelta(hours=5),first=older,last=older,sources=("srg",),force=True)
    assert ops.plan(network,saved,run["now"]+timedelta(hours=6),first=older,last=older,sources=("srg",))


def test_successful_srg_recovery_clears_only_its_daily_failure(provider,monkeypatch):
    network,store,run=provider
    older=DAY-timedelta(days=2)
    original=ops.load_range
    def missing(*args,**kwargs):
        raise ops.SourceUnavailable("ENTSOG: HTTP 404.",code="http_error",http_status=404)
    monkeypatch.setattr(ops,"load_range",missing)
    acquire(network,store,run,first=older,last=DAY,sources=("srg",))
    monkeypatch.setattr(ops,"load_range",original)
    run["now"]=NOW+timedelta(hours=6)
    acquire(network,store,run,first=older,last=older,sources=("srg",))
    failures=ops.journal(store)["daily_request_failures"]["srg"]
    assert str(older) not in failures and str(DAY) in failures


@pytest.mark.parametrize("source",["srg","network"])
@pytest.mark.parametrize("reason,http_status",[("timeout",None),("http_error",502),("http_error",504)])
@pytest.mark.parametrize("previous_size,expected_size",[(28,7),(7,1),(1,1)])
def test_entsog_transport_recovery_narrows_only_failed_windows(source,previous_size,expected_size,reason,http_status):
    network=load_network_assets()
    key="srg" if source=="srg" else verified_bindings(network)[0].point_direction
    at=(NOW-timedelta(hours=3)).isoformat()
    first=DAY-timedelta(days=27)
    targets=["srg"] if source=="srg" else [b.point_direction for b in verified_bindings(network)]
    saved={"attempts":{k:{str(d):[at,True,True] for d in ops._days(first,DAY)} for k in targets}}
    failed=list(ops._days(DAY-timedelta(days=previous_size-1),DAY))
    saved["daily_request_failures"]={key:{str(d):{"at":at,"outcome":"failed","reason_code":reason,"http_status":http_status,
                     "window_days":previous_size,"failure_streak":1} for d in failed}}
    for d in failed:saved["attempts"][key][str(d)]=[at,False,False]
    work=ops.plan(network,saved,NOW,first=first,last=DAY,sources=(source,))
    assert len(work)==min(2,(previous_size+expected_size-1)//expected_size)
    assert all(k==key and (b-a).days+1<=expected_size and a in failed and b in failed
               for _,k,_,a,b,_ in work)
    assert work[0][4]==DAY
    assert not ops.plan(network,saved,NOW-timedelta(hours=3)+timedelta(minutes=14),
                        first=first,last=DAY,sources=(source,))


def test_entsog_timeout_window_size_persists_after_reopen(provider):
    network,store,run=provider
    run["error"]=True
    first=DAY-timedelta(days=27)
    acquire(network,store,run,first=first,last=DAY,sources=("srg",))
    saved=ops.journal(Store(store.path))
    assert saved["daily_request_failures"]["srg"][str(DAY)]["window_days"]==28
    work=ops.plan(network,saved,NOW+timedelta(minutes=16),first=first,last=DAY,sources=("srg",))
    assert len(work)==2 and all((b-a).days==6 for _,_,_,a,b,_ in work)


@pytest.mark.parametrize("publication,total,expected_confirmed,expected_scope",[
    ("Provisional",2,0,0),("Confirmed",2,1,0),("Provisional",1,0,1),("Confirmed",1,1,1)
])
def test_entsog_diagnostic_dimensions_are_independent(provider,monkeypatch,publication,total,expected_confirmed,expected_scope):
    from gasops_app.italian_network_sources import load_point
    network,store,run=provider
    binding=verified_bindings(network)[0]
    record=flow(binding.point_direction,DAY,0,NOW-timedelta(minutes=1))
    record["flowStatus"]=publication
    monkeypatch.setattr(public_data.requests,"get",lambda *a,**kw:Response(
        {"operationalData":[record],"meta":{"count":1,"offset":0,"total":total}}))
    load_point(store,binding,DAY,DAY,now=NOW)
    status=observed(network,store,NOW,DAY)
    row=next(r for r in status.source_health if r["series_id"]==f"ENTSOG:{binding.point_direction}:Physical Flow")
    assert row["validated"]==1
    assert row["confirmed_publication_days"]==expected_confirmed
    assert row["revision_scope_complete_days"]==expected_scope
    assert row["qualified"]==int(expected_confirmed and expected_scope)


def test_cold_network_acquisition_prioritizes_all_fifteen_visible_days():
    network=load_network_assets()
    tasks=ops.plan(network,{},NOW,sources=("network",))
    n=len(verified_bindings(network))
    visible=tasks[:n]
    assert len(visible)==n and len({t[1] for t in visible})==n
    assert all(t[3:5]==(DAY-timedelta(days=14),DAY) for t in visible)
    assert all(t[4]<DAY-timedelta(days=14) for t in tasks[n:])
    assert sum((b-a).days+1 for _,_,_,a,b,_ in tasks)==90*n


def test_partial_network_cache_recovers_dashboard_gaps_before_deep_history():
    network=load_network_assets()
    keys=[b.point_direction for b in verified_bindings(network)]
    saved={"attempts":{k:{str(DAY-timedelta(days=i)):[NOW.isoformat(),True,True]
                         for i in range(7)} for k in keys}}
    tasks=ops.plan(network,saved,NOW,sources=("network",))
    assert all(t[3:5]==(DAY-timedelta(days=14),DAY-timedelta(days=7)) for t in tasks[:len(keys)])
    assert all(t[4]<DAY-timedelta(days=14) for t in tasks[len(keys):])
    assert not any(t[4]>=DAY-timedelta(days=6) for t in tasks)


def test_event_recovery_does_not_interrupt_visible_flow_backfill(provider,monkeypatch):
    from gasops_app import event_recovery
    network,store,run=provider
    b=verified_bindings(network)[0]
    calls=[]
    original=ops.load_point
    def load(store,binding,first,last,**kw):
        calls.append(("flow",first,last))
        return original(store,binding,first,last,**kw)
    monkeypatch.setattr(ops,"load_point",load)
    monkeypatch.setattr(event_recovery,"execute",lambda *a,**kw:calls.append(("events",)) or set())
    work=tuple(("network",b.point_direction,b,a,z,False) for a,z in (
        (DAY-timedelta(days=6),DAY),(DAY-timedelta(days=14),DAY-timedelta(days=7)),
        (DAY-timedelta(days=28),DAY-timedelta(days=15))))
    ops.synchronize(store,network,work,NOW,clock=lambda:NOW,pause=0,
                    event_tasks=(("interruptions:"+b.point_direction,b,DAY),))
    assert [c[0] for c in calls]==["flow","flow","events","flow"]


def test_bulk_documentary_bootstrap_projects_224_cells_in_two_calls(provider):
    from gasops_app import entsog_bulk
    from gasops_app.italian_network_sources import load_catalog
    from gasops_app.gas_data import cached_sources,entsog_cache_audit
    network,store,run=provider
    catalog=load_catalog(store)
    assert not entsog_bulk.recover(store,network,catalog,DAY,NOW,clock=lambda:NOW,pause=lambda _:None)
    requests=[params for url,params in run["requests"] if "operationaldatas" in url]
    assert len(requests)==2 and all(len(p["pointDirection"].split(","))==8 for p in requests)
    assert all(p["indicator"]=="Physical Flow" and p["from"]==str(DAY-timedelta(days=13)) for p in requests)
    audit={}
    snapshots,_,_,_=cached_sources(Store(store.path),network,NOW,DAY-timedelta(days=13),DAY,network_audit=audit)
    assert len(snapshots)==16 and sum(len(s.records) for s in snapshots)==224
    assert all(s.partial and s.cached and s.acquisition_mode=="bulk_flow_documentary" for s in snapshots)
    assert all(len(audit[b.point_direction]["bulk_flow_days"])==14 for b in verified_bindings(network))
    report=entsog_cache_audit({"first":DAY-timedelta(days=13),"last":DAY,"snapshots":snapshots,
        "entsog_cache_audit":audit},network,ops.journal(store),DAY,NOW)
    assert report["projected"]==224 and not ops.journal(store).get("attempts")
    status=observed(network,store,NOW,DAY)
    assert status.entry_flow_observed.value==6 and status.entry_flow_observed.coverage.valid==6
    from gasops_app.measure_qualification import classify
    assert not classify(status.entry_flow_observed,DAY,NOW,"GWh/d")["qualified"]
    before=len(run["requests"])
    entsog_bulk.recover(store,network,catalog,DAY,NOW,clock=lambda:NOW,pause=lambda _:None)
    assert len(run["requests"])==before


def test_bulk_incomplete_response_recovers_positive_evidence_without_inventing_observations(provider):
    from gasops_app import entsog_bulk
    from gasops_app.italian_network_sources import load_catalog
    network,store,run=provider
    catalog=load_catalog(store)
    run["fail_day"]=DAY
    assert not entsog_bulk.recover(store,network,catalog,DAY,NOW,clock=lambda:NOW,pause=lambda _:None)
    snapshots=entsog_bulk.cached_snapshots(store,network,DAY-timedelta(days=13),DAY,NOW)
    assert len(snapshots)==16 and sum(len(s.records) for s in snapshots)==208
    assert all(s.partial and "bulk_scope_incomplete" in s.partial_reasons for s in snapshots)
    assert all(o.gas_day!=DAY for s in snapshots for o in s.records)
    saved=ops.journal(store)
    assert len(saved["bulk_flow_attempts"])==2 and all(r["outcome"]=="partial" for r in saved["bulk_flow_attempts"].values())
    assert not saved.get("attempts")
    # Traditional requests still recover the individually available days.
    run["fail_day"]=None
    acquire(network,store,run,first=DAY,last=DAY,sources=("network",))
    assert observed(network,store,NOW,DAY).entry_flow_observed.coverage.valid==6


def test_bulk_provider_quota_pauses_sequential_fallback(provider,monkeypatch):
    from gasops_app import entsog_bulk
    from gasops_app.italian_network_sources import load_catalog
    from gasops_app.public_data import SourceUnavailable
    network,store,run=provider
    catalog=load_catalog(store)
    def limited(*args,**kwargs):
        raise SourceUnavailable("quota",code="rate_limit",http_status=429,retry_after_seconds=7200)
    monkeypatch.setattr(entsog_bulk,"load_group",limited)
    assert entsog_bulk.recover(store,network,catalog,DAY,NOW,clock=lambda:NOW,pause=lambda _:None)
    saved=ops.journal(store)
    assert len(saved["bulk_flow_attempts"])==1
    assert saved["provider_retry_at"]["entsog"]==(NOW+timedelta(hours=2)).isoformat()


def test_bulk_runs_before_detailed_loader_in_entsog_lane(provider):
    network,store,run=provider
    b=verified_bindings(network)[0]
    work=(("network",b.point_direction,b,DAY,DAY,False),)
    ops.synchronize(store,network,work,NOW,clock=lambda:NOW,pause=0,bulk_day=DAY)
    requests=[params for url,params in run["requests"] if "operationaldatas" in url]
    assert len(requests)==3
    assert [len(p["pointDirection"].split(",")) for p in requests]==[8,8,1]
    assert ops.journal(store)["attempts"][b.point_direction][str(DAY)][1:]==[True,True]


@pytest.mark.parametrize("source",["agsi","alsi"])
def test_older_inventory_gap_is_recovered_after_successful_partial_response(provider,source):
    from gasops_app.gas_data import cached_national_inventory
    network,store,run=provider
    gap=DAY-timedelta(days=10)
    run["inventory_gap"]=gap
    acquire(network,store,run,sources=(source,))
    saved=ops.journal(store)
    assert saved["attempts"][source][str(gap)][1:]==[True,False]
    at=NOW+timedelta(hours=6)
    run.update(now=at,inventory_gap=None)
    work=ops.plan(network,saved,at,api_key="fixture",sources=(source,))
    assert [(a,b) for _,_,_,a,b,_ in work if a<=gap<=b]==[(gap,gap)]
    ops.synchronize(store,network,work,at,api_key="fixture",clock=lambda:at,pause=0)
    assert ops.journal(store)["attempts"][source][str(gap)][1:]==[True,True]
    result=cached_national_inventory(store,"AGSI+" if source=="agsi" else "ALSI",at)
    assert gap in set(result["frame"].gas_day)
    assert result["acquired_by_day"][gap]==at


def test_cold_bulk_benchmark_uses_production_bootstrap_and_reopened_cache(provider):
    from scripts.entsog_bulk_benchmark import benchmark
    network,store,run=provider
    report=benchmark(store,network,DAY,sha="fixture",clock=lambda:NOW)
    assert report["full_numeric_grid"] and report["projected_cells"]==224
    assert report["bulk_projected_cells"]==224
    assert report["group_fresh_successes"]==report["group_attempts_recorded"]==2
    assert len(run["requests"])==3  # catalogue plus two bulk groups
    assert report["total_seconds"]>=report["bootstrap_seconds"]
    assert all(r["numeric_cells"]==112 and r["duration_seconds"]>=0 for r in report["groups"])
    assert report["cache_audit"]["bulk_flow_attempts"]["groups"]==report["groups"]
    assert not report["operational_certification"]
    with pytest.raises(ValueError,match="cold cache"):
        benchmark(store,network,DAY,sha="fixture",clock=lambda:NOW)


def test_cold_bulk_benchmark_reports_partial_failure_without_sequential_requests(provider):
    from scripts.entsog_bulk_benchmark import benchmark
    network,store,run=provider
    run["fail_day"]=DAY
    report=benchmark(store,network,DAY,sha="fixture",clock=lambda:NOW)
    assert not report["full_numeric_grid"] and report["projected_cells"]==208
    assert report["group_fresh_successes"]==0 and report["group_attempts_recorded"]==2
    assert len(run["requests"])==3
    assert all(r["outcome"]=="partial" and r["numeric_cells"]==104 for r in report["groups"])


def test_bulk_diagnostics_exclude_other_windows_and_future_attempts(provider):
    from gasops_app.entsog_bulk import diagnostics,groups,prefix
    network,_,_=provider
    key=prefix(groups(network)[0])+str(DAY)
    item={"at":(NOW+timedelta(seconds=1)).isoformat(),"first":str(DAY-timedelta(days=13)),
          "last":str(DAY),"outcome":"complete","numeric_cells":112}
    saved={"bulk_flow_attempts":{key:item}}
    assert all(r["outcome"]=="not_recorded" for r in diagnostics(network,saved,DAY,NOW)["groups"])
    item["at"]=NOW.isoformat()
    assert diagnostics(network,saved,DAY,NOW)["groups"][0]["numeric_cells"]==112
    assert all(r["outcome"]=="not_recorded" for r in diagnostics(network,saved,DAY-timedelta(days=1),NOW)["groups"])


@pytest.mark.parametrize("paused",[False,True])
def test_deferred_lane_explains_unaccounted_work_and_provider_pause(tmp_path,monkeypatch,paused):
    from gasops_app import event_recovery
    store=Store(tmp_path/"state.sqlite3")
    monkeypatch.setattr(ops,"utc_now",lambda:NOW)
    entry={"state":"queued","planned":106,"queued_at":NOW.isoformat()}
    ops.checkpoint(store,NOW.isoformat(),replace={"cycle_owner":ops._OWNER,
                                                  "cycle":{"entsog":entry}})
    def run():
        for i in range(4):
            ops.checkpoint(store,NOW.isoformat(),tally=("entsog",i==3))
        if paused:
            event_recovery.throttle(store,ops.journal(store),"entsog",NOW,
                {"reason_code":"rate_limit","http_status":429,"retry_after_seconds":3600,
                 "private":"not exported"})
    ops._run_lane(store,"entsog",entry,run)
    lane=ops.acquisition_progress(ops.journal(store),NOW)["lanes"]["entsog"]
    assert lane["state"]=="deferred" and lane["attempted"]==4 and lane["failed"]==1
    assert lane["unattempted"]==102
    if paused:
        assert lane["stop_reason"]=="provider_pause"
        assert lane["provider_retry_at"]==(NOW+timedelta(hours=1)).isoformat()
        assert lane["provider_throttle_evidence"]=={"at":NOW.isoformat(),
            "reason_code":"rate_limit","http_status":429,"retry_after_seconds":3600}
    else:
        assert lane["stop_reason"]=="planned_work_not_accounted"
        assert "provider_retry_at" not in lane


def test_worker_exception_keeps_completed_tallies(tmp_path,monkeypatch):
    store=Store(tmp_path/"state.sqlite3")
    monkeypatch.setattr(ops,"utc_now",lambda:NOW)
    entry={"state":"queued","planned":6,"queued_at":NOW.isoformat()}
    ops.checkpoint(store,NOW.isoformat(),replace={"cycle_owner":ops._OWNER,
                                                  "cycle":{"entsog":entry}})
    def run():
        ops.checkpoint(store,NOW.isoformat(),tally=("entsog",False))
        raise RuntimeError("fixture")
    with pytest.raises(RuntimeError):
        ops._run_lane(store,"entsog",entry,run)
    lane=ops.acquisition_progress(ops.journal(store),NOW)["lanes"]["entsog"]
    assert lane["state"]=="failed" and lane["attempted"]==1
    assert lane["stop_reason"]=="worker_exception"


def test_bulk_partial_retry_completes_and_later_omission_cannot_erase_valid_cells(provider):
    from gasops_app import entsog_bulk
    from gasops_app.italian_network_sources import load_catalog
    network,store,run=provider
    catalog=load_catalog(store)
    first=DAY-timedelta(days=13)
    run["fail_day"]=DAY
    assert not entsog_bulk.recover(store,network,catalog,DAY,NOW,clock=lambda:NOW,pause=lambda _:None)
    before=len(run["requests"])
    soon=NOW+timedelta(minutes=30)
    assert not entsog_bulk.recover(store,network,catalog,DAY,soon,clock=lambda:soon,pause=lambda _:None)
    assert len(run["requests"])==before
    later=NOW+timedelta(hours=1)
    run.update(now=later,fail_day=None)
    assert not entsog_bulk.recover(store,network,catalog,DAY,later,clock=lambda:later,pause=lambda _:None)
    assert len(run["requests"])==before+2
    assert sum(len(s.records) for s in entsog_bulk.cached_snapshots(store,network,first,DAY,later))==224
    newest=later+timedelta(hours=13)
    run.update(now=newest,fail_day=DAY)
    group=entsog_bulk.groups(network)[0]
    result=entsog_bulk.load_group(store,group,first,DAY,newest,refresh=True)
    assert result["failed"] and result["cached"] and not result["partial"]
    assert sum(len(s.records) for s in result["snapshots"])==112
    assert result["acquired"]==later


def test_bulk_editions_survive_reopen_for_documentary_revision_comparison(provider):
    from gasops_app import entsog_bulk
    from gasops_app.revision_history import previous
    from gasops_app.revision_reconciliation import reconcile

    network,store,run=provider
    group=entsog_bulk.groups(network)[0]
    first=DAY-timedelta(days=13)
    before=entsog_bulk.load_group(store,group,first,DAY,NOW)
    later=NOW+timedelta(hours=1)
    run.update(now=later,value=2_000_000)
    after=entsog_bulk.load_group(store,group,first,DAY,later,refresh=True)
    reopened=Store(store.path)
    copies,diagnostic=previous(reopened,network,after["snapshots"],DAY,later)
    assert len(copies)==len(group) and diagnostic["copies"]==len(group)
    assert {s.acquired for s in copies}=={before["acquired"]}
    report=reconcile(network,(*after["snapshots"],*copies),DAY,later)
    rows=[r for r in report["rows"] if r["indicator"]=="Physical Flow" and r["point_direction"] in
          {b.point_direction for b in group}]
    assert len(rows)==len(group) and all(float(r["documentary"]["delta_gwh_d"])==1 for r in rows)
    assert report["compared"]==0 and not report["complete_revision_history"]


def test_bulk_indicators_share_normalized_point_data_and_original_capacity_period(provider,monkeypatch):
    from gasops_app import entsog_bulk
    from gasops_app.entsog_network import INDICATORS
    from gasops_app.italian_network import PointIntelligenceIndex,merge_observations
    network,store,run=provider
    group=entsog_bulk.groups(network)[0]
    calls=[]
    def get(url,params,**kw):
        calls.append(params)
        assert params["from"]==params["to"]==str(DAY)
        rows=[dict(flow(p,DAY,run["value"],run["now"]-timedelta(minutes=1)),indicator=name)
              for p in params["pointDirection"].split(",") for name in INDICATORS]
        for row in rows:
            if row["indicator"]=="Firm Technical":
                row["periodFrom"]=(NOW-timedelta(days=60)).isoformat()
                row["periodTo"]=(gas_day_bounds(DAY)[0]+timedelta(hours=8)).isoformat()
        return Response({"operationalData":rows,"meta":{"count":len(rows),"total":len(rows)+8,"offset":0}})
    monkeypatch.setattr(public_data.requests,"get",get)
    result=entsog_bulk.load_group(store,group,DAY,DAY,NOW,detailed=True)
    assert len(calls)==1 and len(result["snapshots"])==8
    assert all(len(s.records)==7 and s.partial for s in result["snapshots"])
    context=source_context(network,(),{},NOW,store=Store(store.path),first=DAY,last=DAY)
    intelligence=PointIntelligenceIndex(network,merge_observations(context["snapshots"]),context["snapshots"],NOW)
    info=intelligence.point(group[0].infrastructure_id,DAY,direction=group[0].direction)
    assert set(info["values"])==set(INDICATORS)-{"Firm Technical"}
    assert info["utilization_pct"] is None
    assert info["publications"]["Firm Technical"][0].period_from==NOW-timedelta(days=60)
    assert entsog_bulk.load_group(store,group,DAY,DAY,NOW,detailed=True)["cached"]
    assert len(calls)==1


def test_bulk_indicators_preserve_explicit_na_and_reject_wrong_unit(provider,monkeypatch):
    from gasops_app import entsog_bulk
    network,store,run=provider
    group=entsog_bulk.groups(network)[0]
    units=["kWh/d"]
    value=[1_000_000]
    def get(url,params,**kw):
        rows=[dict(flow(p,DAY,value[0],run["now"]-timedelta(minutes=1)),unit=units[0])
              for p in params["pointDirection"].split(",")]
        return Response({"operationalData":rows,"meta":{"count":len(rows),"total":len(rows),"offset":0}})
    monkeypatch.setattr(public_data.requests,"get",get)
    entsog_bulk.load_group(store,group,DAY,DAY,NOW,detailed=True)
    value[0]=None
    run["now"]=NOW+timedelta(minutes=1)
    result=entsog_bulk.load_group(store,group,DAY,DAY,run["now"],detailed=True,refresh=True)
    assert not result["failed"] and all(r.value is None and r.quality_status=="N/A" for s in result["snapshots"] for r in s.records)
    units[0]="m3/d"
    result=entsog_bulk.load_group(store,group,DAY,DAY,run["now"],detailed=True,refresh=True)
    assert result["failed"] and result["cached"]
    assert all(r.value is None for s in result["snapshots"] for r in s.records)


def test_cold_network_bootstrap_precedes_srg_history_when_both_due(provider,monkeypatch):
    from gasops_app import entsog_bulk,srg_history
    network,store,run=provider
    calls=[]
    def bulk(*args,**kwargs):
        calls.append("bulk")
        return False
    def history(*args,**kwargs):
        calls.append("history")
    monkeypatch.setattr(entsog_bulk,"recover",bulk)
    monkeypatch.setattr(srg_history,"recover",history)
    ops.synchronize(store,network,(),NOW,clock=lambda:NOW,bulk_day=DAY,
                    history_work=((date(2026,1,1),date(2026,1,31)),))
    assert calls==["bulk","history"]


def test_srg_range_refresh_keeps_valid_cache_on_omission(provider,monkeypatch):
    from gasops_app.entsog import load_range

    _,store,run=provider
    before=load_range(store,DAY,DAY,now=NOW)
    later=NOW+timedelta(minutes=1)
    run["now"]=later
    rows=[flow(p,DAY,2_000_000,NOW) for p in QUERY_POINTS[:2]]
    monkeypatch.setattr(public_data.requests,"get",lambda *a,**kw:Response(
        {"operationalData":rows,"meta":{"count":2,"total":2,"offset":0}}))
    after=load_range(store,DAY,DAY,now=later,refresh=True)
    assert after.failed and after.cached and after.refresh_reason_code=="pagination_incomplete"
    assert after.values==before.values and after.retrieved_at==NOW


def test_progress_renders_bulk_flow_and_wakes_after_pause(monkeypatch,tmp_path):
    from concurrent.futures import Future
    from types import SimpleNamespace
    from gasops_app import operational_progress as progress

    store=Store(tmp_path/"state.sqlite3")
    fragments,reruns=[],[]
    def fragment(**kwargs):
        def capture(func):
            fragments.append(func)
            return func
        return capture
    now=[NOW]
    monkeypatch.setattr(progress,"utc_now",lambda:now[0])
    monkeypatch.setattr(progress,"st",SimpleNamespace(
        fragment=fragment,caption=lambda _:None,rerun=lambda:reruns.append(True)))
    retry=NOW+timedelta(minutes=1)
    progress.watch(store,None,{},retry_at=retry)
    assert not reruns
    now[0]=retry
    fragments[-1]()
    assert len(reruns)==1

    progress.watch(store,Future(),{},flow_attempts={})
    assert len(reruns)==1
    ops.checkpoint(store,retry.isoformat(),bulk_flow_attempts={"group":{"numeric_cells":112}})
    fragments[-1]()
    assert len(reruns)==2


def test_idle_page_observes_shared_cache_changes(monkeypatch,tmp_path):
    from types import SimpleNamespace
    from gasops_app import operational_progress as progress

    store=Store(tmp_path/"shared.sqlite3")
    fragments,reruns=[],[]
    def fragment(**kwargs):
        def capture(func):
            fragments.append(func)
            return func
        return capture
    monkeypatch.setattr(progress,"background_active",lambda _:True)
    monkeypatch.setattr(progress,"st",SimpleNamespace(
        fragment=fragment,caption=lambda _:None,rerun=lambda:reruns.append(True)))
    progress.watch(store,None,{})
    assert not reruns
    ops.checkpoint(store,NOW.isoformat(),connections={"srg":{"valid":1}})
    fragments[-1]()
    assert reruns==[True]


@pytest.fixture
def shared_seed(provider):
    from gasops_app import entsog_shared_cache as shared
    from gasops_app.entsog_bulk import groups,load_group
    from gasops_app.italian_network_sources import load_catalog
    network,store,run=provider
    load_catalog(store)
    for group in groups(network):load_group(store,group,DAY-timedelta(days=13),DAY,NOW)
    return network,store,run,shared.export(store,network,NOW)


def test_shared_seed_first_paint_is_offline_and_keeps_provider_pause(shared_seed,tmp_path,monkeypatch):
    from gasops_app import entsog_shared_cache as shared
    from gasops_app.event_recovery import provider_paused
    from gasops_app.italian_network_page import overview_cache_day
    network,_,_,text=shared_seed
    store=Store(tmp_path/"new-instance.sqlite3")
    checked=NOW+timedelta(days=3)
    ops.checkpoint(store,checked.isoformat(),provider_throttle={"entsog":checked.isoformat()},
                   provider_retry_at={"entsog":(checked+timedelta(minutes=1)).isoformat()})
    monkeypatch.setattr(public_data.requests,"get",lambda *a,**kw:pytest.fail("First paint must not query any provider"))
    assert shared.install(store,text,network,checked,source="test_public_cache")==3
    context=source_context(network,(),{},checked,store=Store(store.path),first=DAY-timedelta(days=13),last=DAY)
    records=[r for s in context["snapshots"] for r in s.records]
    assert len({(r.point_direction,r.gas_day) for r in records})==16*14
    assert all(s.cached and s.acquired==NOW and s.partial for s in context["snapshots"])
    assert provider_paused(ops.journal(store),"entsog",checked)
    assert overview_cache_day(network,context["snapshots"],checked)==DAY
    assert overview_cache_day(network,context["snapshots"],checked,DAY+timedelta(days=1))==DAY+timedelta(days=1)


@pytest.mark.parametrize("defect",["private_key","duplicate","unit","future","schema_bool","scope","oversized"])
def test_shared_seed_rejects_bad_bundle_atomically(shared_seed,tmp_path,defect,monkeypatch):
    from gasops_app import entsog_shared_cache as shared
    network,_,_,text=shared_seed
    obj=json.loads(text)
    if defect=="private_key":obj["entries"][1]["key"]="gme-private-cache"
    elif defect=="duplicate":obj["entries"].append(obj["entries"][1])
    elif defect=="future":obj["entries"][1]["acquired_at"]=(NOW+timedelta(seconds=1)).isoformat()
    elif defect=="schema_bool":obj["schema_version"]=True
    elif defect=="oversized":monkeypatch.setattr(shared,"MAX_BYTES",10)
    else:
        row=obj["entries"][1]
        payload=json.loads(row["payload"])
        payload["operationalData"][0]["unit" if defect=="unit" else "operatorKey"]="invalid"
        row["payload"]=json.dumps(payload)
    target=Store(tmp_path/"isolated.sqlite3")
    with pytest.raises(ValueError):shared.install(target,json.dumps(obj),network,NOW,source="fixture")
    assert not target.cached_entries("italian-map-",limit=10)
    assert not target.cached_entries("entsog-",limit=10)


def test_shared_seed_never_exports_private_state_or_overwrites_newer_local(shared_seed,tmp_path):
    from gasops_app import entsog_shared_cache as shared
    from gasops_app.entsog_bulk import groups,load_group
    network,store,run,text=shared_seed
    store.cache("private-session","2026-11-26T10:00:00+00:00","must-never-be-shared")
    assert "must-never-be-shared" not in shared.export(store,network,NOW)
    target=Store(tmp_path/"newer.sqlite3")
    shared.install(target,text,network,NOW,source="fixture")
    run["now"]=NOW+timedelta(minutes=2);run["value"]=2_000_000
    for group in groups(network):load_group(target,group,DAY-timedelta(days=13),DAY,run["now"],refresh=True)
    assert shared.install(target,text,network,run["now"],source="older")==0
    context=source_context(network,(),{},run["now"],store=target,first=DAY,last=DAY)
    assert all(r.value==2 for s in context["snapshots"] for r in s.records if r.gas_day==DAY)


def test_shared_seed_preserves_good_cells_when_newer_bundle_has_holes(shared_seed,tmp_path):
    from gasops_app import entsog_shared_cache as shared
    from gasops_app.entsog_bulk import groups,load_group
    from gasops_app.italian_network_sources import load_catalog
    network,_,run,original=shared_seed
    target=Store(tmp_path/"reader.sqlite3")
    shared.install(target,original,network,NOW,source="first")
    newer=Store(tmp_path/"publisher.sqlite3")
    run["now"]=NOW+timedelta(minutes=2);run["fail_day"]=DAY
    load_catalog(newer)
    for group in groups(network):load_group(newer,group,DAY-timedelta(days=13),DAY,run["now"])
    shared.install(target,shared.export(newer,network,run["now"]),network,run["now"],source="newer_partial")
    context=source_context(network,(),{},run["now"],store=target,first=DAY,last=DAY)
    assert len({r.point_direction for s in context["snapshots"] for r in s.records if r.gas_day==DAY})==16


def test_shared_cache_sync_works_during_entsog_embargo_and_is_bounded(shared_seed,tmp_path,monkeypatch):
    from gasops_app import entsog_shared_cache as shared
    network,_,_,text=shared_seed
    target=Store(tmp_path/"cdn-reader.sqlite3")
    ops.checkpoint(target,NOW.isoformat(),provider_throttle={"entsog":NOW.isoformat()},
        provider_retry_at={"entsog":(NOW+timedelta(minutes=1)).isoformat()})
    calls=[]
    class Body:
        def __enter__(self):return self
        def __exit__(self,*a):pass
        def raise_for_status(self):pass
        def iter_content(self,**kw):yield text.encode()
    def get(url,**kw):
        assert url==shared.URL
        calls.append(url);return Body()
    monkeypatch.setattr(public_data.requests,"get",get)
    shared.sync(target,network,now=NOW)
    shared.sync(target,network,now=NOW+timedelta(minutes=1))
    assert calls==[shared.URL]
    assert len(source_context(network,(),{},NOW,store=target,first=DAY,last=DAY)["snapshots"])==16


def test_shared_collector_stops_on_503_and_retains_previous_public_copy(shared_seed,monkeypatch):
    from scripts import refresh_entsog_shared_cache as collector
    from gasops_app import entsog_shared_cache as shared
    from gasops_app.public_data import SourceUnavailable
    network,store,run,text=shared_seed
    calls=[]
    def unavailable(*a,**kw):
        calls.append(1)
        raise SourceUnavailable("provider busy",code="http_error",http_status=503,retry_after_seconds=60)
    monkeypatch.setattr(collector,"load_group",unavailable)
    report=collector.collect(store,network,NOW,clock=lambda:NOW,pause=lambda _:None)
    assert calls==[1] and report[2]["http_status"]==503
    assert [r["source"] for r in report]==["srg","srg","network"]
    current=json.loads(shared.export(store,network,NOW))["entries"]
    assert all(entry in current for entry in json.loads(text)["entries"])
    assert len(current)==5  # two SRG days survived the map request failure


def test_shared_seed_is_installed_before_background_worker_starts(shared_seed,tmp_path,monkeypatch):
    from gasops_app import entsog_shared_cache as shared
    network,_,_,text=shared_seed
    seed=tmp_path/"seed.json";seed.write_text(text)
    monkeypatch.setattr(shared,"BUNDLED",seed)
    monkeypatch.setattr(ops,"utc_now",lambda:NOW)
    monkeypatch.setattr(ops,"network_allowed",lambda:True)
    target=Store(tmp_path/"app.sqlite3")
    ready=Event()
    def check(worker):
        assert target.cached("italian-map-opd-v1") is not None
        ready.set()
    monkeypatch.setattr(ops._BackgroundRefresh,"_run",check)
    try:
        worker=ops.start_background(target,bootstrap=True)
        assert ready.wait(2)
        assert len(source_context(network,(),{},NOW,store=target,first=DAY,last=DAY)["snapshots"])==16
    finally:
        worker.stop.set();worker.thread.join(timeout=2)
        ops._BACKGROUND.pop(target.path.resolve(),None)


def test_overview_waits_for_broad_coverage_before_auto_advancing_day(shared_seed):
    from gasops_app.entsog_bulk import groups,load_group
    from gasops_app.italian_network_page import overview_cache_day
    network,store,run,_=shared_seed
    run["now"]=NOW+timedelta(days=2)
    target=DAY+timedelta(days=1)
    latest=groups(network)
    load_group(store,latest[0],target,target,run["now"])
    def selected():
        context=source_context(network,(),{},run["now"],store=store,first=DAY-timedelta(days=13),last=target)
        return overview_cache_day(network,context["snapshots"],run["now"])
    assert selected()==DAY
    load_group(store,latest[1],target,target,run["now"])
    assert selected()==target


def test_pending_map_wakes_for_shared_copy_without_waiting_for_provider_job(shared_seed,tmp_path,monkeypatch):
    from concurrent.futures import Future
    from types import SimpleNamespace
    from gasops_app import operational_progress as progress,entsog_shared_cache as shared
    network,_,_,text=shared_seed
    store=Store(tmp_path/"waiting-map.sqlite3")
    fragments=[];reruns=[]
    def fragment(**kw):
        def capture(func):fragments.append(func);return func
        return capture
    monkeypatch.setattr(progress,"background_active",lambda _:True)
    monkeypatch.setattr(progress,"st",SimpleNamespace(fragment=fragment,caption=lambda _:None,rerun=lambda:reruns.append(True)))
    progress.watch(store,Future(),{},flow_attempts={},shared_cache={})
    assert not reruns
    shared.install(store,text,network,NOW,source="public_cdn")
    fragments[-1]()
    assert reruns==[True]


def test_shared_collector_deadline_still_exports_last_valid_copy(shared_seed):
    from scripts import refresh_entsog_shared_cache as collector
    from gasops_app import entsog_shared_cache as shared
    network,store,_,text=shared_seed
    ticks=iter((0,151))
    assert collector.collect(store,network,NOW,clock=lambda:NOW,pause=lambda _:None,elapsed=lambda:next(ticks))==[]
    assert shared.export(store,network,NOW)==text


def test_publisher_does_not_roll_back_newer_branch_when_cdn_collector_is_old(shared_seed,tmp_path,monkeypatch):
    import base64,hashlib,subprocess
    from pathlib import Path
    from types import SimpleNamespace
    from gasops_app import entsog_shared_cache as shared
    from gasops_app.entsog_bulk import groups,load_group
    network,store,run,old=shared_seed
    run["now"]=NOW+timedelta(minutes=1);run["value"]=2_000_000
    for group in groups(network):load_group(store,group,DAY-timedelta(days=13),DAY,run["now"],refresh=True)
    current=shared.export(store,network,run["now"])
    digest=hashlib.sha1(f"blob {len(current.encode())}\0".encode()+current.encode()).hexdigest()
    local=tmp_path/"collector.json";local.write_text(old)
    calls=[]
    def api(args,**kw):
        calls.append(args)
        path=args[2]
        if "/git/ref/" in path:value={"object":{"sha":"main"}}
        elif "/git/blobs/" in path:value={"content":base64.b64encode(current.encode()).decode()}
        elif "/contents/" in path:
            assert "PUT" not in args,"Stale collector must not replace the current branch"
            value={"sha":digest}
        else:raise AssertionError(path)
        return SimpleNamespace(returncode=0,stdout=json.dumps(value))
    monkeypatch.setattr(subprocess,"run",api)
    monkeypatch.setenv("GITHUB_REPOSITORY","fixture/GasOps")
    monkeypatch.setenv("GITHUB_SHA","a"*40)
    lines=(Path(__file__).parents[1]/".github/workflows/entsog-shared-cache.yml").read_text().splitlines()
    start=next(i for i,s in enumerate(lines) if "python - <<'PY'" in s)+1
    code="\n".join(s[10:] for s in lines[start:] if s.strip()!="PY")
    code=code.replace("/tmp/entsog-cache.json",str(local))
    exec(compile(code,"workflow-publisher","exec"),{})
    assert len(calls)==3 and not any("PUT" in args for args in calls)


def test_recent_daily_flows_and_srg_arrive_before_wide_503(provider,monkeypatch):
    from gasops_app import entsog_bulk,event_recovery
    network,store,run=provider
    real=entsog_bulk.load_group
    order=[]
    def bulk(s,group,first,last,now,**kw):
        order.append(("bulk",first,last))
        if first!=last:
            raise public_data.SourceUnavailable("fixture",code="http_error",http_status=503,retry_after_seconds=60)
        return real(s,group,first,last,now,**kw)
    monkeypatch.setattr(entsog_bulk,"load_group",bulk)
    real_srg=ops.load_range
    def srg(s,first,last,**kw):
        order.append(("srg",first,last))
        return real_srg(s,first,last,**kw)
    monkeypatch.setattr(ops,"load_range",srg)
    ops.synchronize(store,network,(("srg","srg",None,DAY,DAY,False),),NOW,
        clock=lambda:NOW,pause=0,bulk_day=DAY,recent_days=(DAY-timedelta(days=1),DAY))
    assert order[:4]==[("bulk",d,d) for d in (DAY-timedelta(days=1),DAY) for _ in range(2)]
    assert order[4]==("srg",DAY,DAY) and order[5]==("bulk",DAY-timedelta(days=13),DAY)
    saved=ops.journal(store)
    assert event_recovery.provider_paused(saved,"entsog",NOW)
    assert saved["attempts"]["srg"][str(DAY)][1:]==[True,True]
    context=source_context(network,(),{},NOW,store=Store(store.path),first=DAY-timedelta(days=1),last=DAY)
    rows=[r for s in context["snapshots"] for r in s.records]
    assert len({(r.point_direction,r.gas_day) for r in rows})==32
    assert all(s.partial for s in context["snapshots"])  # no qualification promotion


def test_recent_retry_skips_failed_window_and_accounts_only_due_groups(provider,monkeypatch):
    from concurrent.futures import Future
    from gasops_app import entsog_bulk,event_recovery
    network,store,run=provider
    previous=DAY-timedelta(days=1)
    groups=entsog_bulk.groups(network)
    attempts={entsog_bulk.attempt_key(groups[0],previous,1):{
        "at":NOW.isoformat(),"outcome":"complete"},
        entsog_bulk.attempt_key(groups[1],previous,1):{
        "at":NOW.isoformat(),"outcome":"failed","http_status":503,"reason_code":"http_error"}}
    ops.checkpoint(store,NOW.isoformat(),bulk_flow_attempts=attempts)
    event_recovery.throttle(store,ops.journal(store),"entsog",NOW,
        {"reason_code":"http_error","http_status":503,"retry_after_seconds":60})
    assert not entsog_bulk.recent_days_due(network,ops.journal(store),NOW)
    later=NOW+timedelta(seconds=61)
    assert entsog_bulk.recent_days_due(network,ops.journal(store),later)==(DAY,)
    # The failed previous day waits 15 minutes; the newest day can progress
    # after Retry-After, rather than repeating the same failed wide request.
    monkeypatch.setattr(ops,"network_allowed",lambda:True)
    monkeypatch.setattr(ops,"plan",lambda *a,**kw:())
    monkeypatch.setattr(entsog_bulk,"indicators_due",lambda *a,**kw:False)
    captured=[]
    def submit(s,now,lanes,scope):
        captured.append(lanes["entsog"][0]);f=Future();f.set_result(None);return f
    monkeypatch.setattr(ops,"_submit_lanes",submit)
    ops.schedule(store,network,later,sources=("network",),maintain_current=True)
    assert captured==[2]


def test_current_srg_plan_uses_single_days_before_history(provider):
    network,_,_=provider
    work=ops.plan(network,{},NOW,sources=("srg",))
    assert [(a,b) for _,_,_,a,b,_ in work[:2]]==[(DAY,DAY),(DAY-timedelta(days=1),DAY-timedelta(days=1))]
    assert all(b<DAY-timedelta(days=1) for _,_,_,_,b,_ in work[2:])


def test_srg_query_uses_exact_direction_keys_without_redundant_filters():
    from gasops_app.entsog import query_params
    params=query_params(DAY,DAY)
    assert set(params["pointDirection"].split(","))==set(QUERY_POINTS)
    assert "operatorKey" not in params and "directionKey" not in params
    assert params["periodType"]=="day" and params["timeZone"]=="CET"


def test_fresh_recent_cache_does_not_restore_wide_request_priority(provider,monkeypatch):
    from gasops_app import entsog_bulk
    network,store,_=provider
    order=[]
    monkeypatch.setattr(entsog_bulk,"recover",lambda *a,**kw:(order.append("wide") or False))
    real=ops.load_range
    def srg(*a,**kw):order.append("srg");return real(*a,**kw)
    monkeypatch.setattr(ops,"load_range",srg)
    ops.synchronize(store,network,(("srg","srg",None,DAY,DAY,False),),NOW,
        clock=lambda:NOW,pause=0,bulk_day=DAY,recent_days=())
    assert order==["srg","wide"]


def test_shared_daily_cache_preserves_history_in_same_v1_bundle(shared_seed,tmp_path,monkeypatch):
    from gasops_app import entsog_bulk,entsog_shared_cache as shared
    network,store,run,_=shared_seed
    later=NOW+timedelta(minutes=1);run["now"]=later
    for group in entsog_bulk.groups(network):
        for day in (DAY-timedelta(days=1),DAY):entsog_bulk.load_group(store,group,day,day,later)
        entsog_bulk.load_group(store,group,DAY,DAY,later,detailed=True)
    text=shared.export(store,network,later)
    assert len(json.loads(text)["entries"])==9
    target=Store(tmp_path/"cold.sqlite3")
    monkeypatch.setattr(public_data.requests,"get",lambda *a,**kw:pytest.fail("offline read"))
    shared.install(target,text,network,later,source="public")
    context=source_context(network,(),{},later,store=target,first=DAY-timedelta(days=13),last=DAY)
    rows=[r for s in context["snapshots"] for r in s.records if r.indicator=="Physical Flow"]
    assert len({(r.point_direction,r.gas_day) for r in rows})==224


def test_shared_collector_recent_days_are_separate_native_requests(provider,monkeypatch):
    from scripts import refresh_entsog_shared_cache as collector
    network,store,_=provider
    calls=[];real=collector.load_group
    def load(s,group,first,last,now,**kw):
        calls.append((first,last,kw.get("detailed")))
        return real(s,group,first,last,now,**kw)
    monkeypatch.setattr(collector,"load_group",load)
    collector.collect(store,network,NOW,clock=lambda:NOW,pause=lambda _:None)
    assert len(calls)==6 and all(a==b for a,b,_ in calls)
    assert calls[:2]==[(DAY-timedelta(days=1),DAY-timedelta(days=1),False)]*2
    assert calls[2:4]==[(DAY,DAY,False)]*2


@pytest.fixture
def shared_srg_seed(shared_seed):
    from gasops_app import entsog_shared_cache as shared
    network,store,run,_=shared_seed
    for first,last in ((DAY-timedelta(days=1),DAY-timedelta(days=1)),(DAY,DAY),(DAY-timedelta(days=13),DAY)):
        ops.load_range(store,first,last,now=NOW)
    return network,store,run,shared.export(store,network,NOW)


def test_shared_srg_first_paint_and_reboot_use_native_cache_without_http(shared_srg_seed,tmp_path,monkeypatch):
    from gasops_app import entsog_shared_cache as shared
    network,_,_,text=shared_srg_seed
    seed=tmp_path/'seed.json';seed.write_text(text)
    monkeypatch.setattr(shared,'BUNDLED',seed)
    monkeypatch.setattr(ops,'utc_now',lambda:NOW)
    monkeypatch.setattr(ops,'network_allowed',lambda:True)
    monkeypatch.setattr(public_data.requests,'get',lambda *a,**kw:pytest.fail('Cold KPI must not fetch'))
    ready=Event()
    def run(worker):
        assert observed(network,worker.store,NOW,DAY).demand_actual.value==3
        ready.set()
    monkeypatch.setattr(ops._BackgroundRefresh,'_run',run)
    store=Store(tmp_path/'reboot.sqlite3')
    worker=ops.start_background(store,bootstrap=True)
    try:
        assert ready.wait(2)
        reopened=Store(store.path)
        for day in (DAY,DAY-timedelta(days=7)):
            measure=observed(network,reopened,NOW,day).demand_actual
            assert measure.value==3 and measure.coverage.valid==3 and measure.coverage.expected==3
            assert measure.retrieved_at==NOW
    finally:
        worker.stop.set();worker.thread.join(timeout=2)
        ops._BACKGROUND.pop(store.path.resolve(),None)


def test_shared_srg_tail_fits_with_all_map_history_and_details(shared_srg_seed):
    from gasops_app import entsog_bulk,entsog_shared_cache as shared
    network,store,_,_=shared_srg_seed
    for group in entsog_bulk.groups(network):
        for day in (DAY-timedelta(days=1),DAY):entsog_bulk.load_group(store,group,day,day,NOW)
        entsog_bulk.load_group(store,group,DAY,DAY,NOW,detailed=True)
    obj=json.loads(shared.export(store,network,NOW))
    assert obj['schema_version']==1 and len(obj['entries'])==12
    assert len(json.dumps(obj).encode())<shared.MAX_BYTES


@pytest.mark.parametrize('defect',['unit','direction','point','open_at_acquisition','wide','future'])
def test_shared_srg_rejects_bad_source_atomically(shared_srg_seed,tmp_path,defect):
    from gasops_app import entsog_shared_cache as shared
    from gasops_app.entsog import RANGE_CACHE
    network,_,_,text=shared_srg_seed
    obj=json.loads(text)
    entry=next(r for r in obj['entries'] if r['key']==f'{RANGE_CACHE}{DAY}:{DAY}')
    payload=json.loads(entry['payload'])
    row=payload['operationalData'][0]
    if defect=='unit':row['unit']='m3/d'
    elif defect=='direction':row['directionKey']='entry'
    elif defect=='point':row['pointKey']='ITP-foreign'
    elif defect=='open_at_acquisition':entry['acquired_at']=gas_day_bounds(DAY)[0].isoformat()
    elif defect=='wide':entry['key']=f'{RANGE_CACHE}{DAY-timedelta(days=14)}:{DAY}'
    elif defect=='future':entry['key']=f'{RANGE_CACHE}{DAY+timedelta(days=1)}:{DAY+timedelta(days=1)}'
    entry['payload']=json.dumps(payload)
    target=Store(tmp_path/'invalid.sqlite3')
    with pytest.raises(ValueError):shared.install(target,json.dumps(obj),network,NOW,source='invalid')
    assert target.cached(shared.CATALOG) is None


@pytest.mark.parametrize('change',['omission','null','conflict','newer_local'])
def test_shared_srg_preserves_omissions_but_keeps_explicit_revision_evidence(shared_srg_seed,tmp_path,change):
    from copy import deepcopy
    from gasops_app import entsog_shared_cache as shared
    from gasops_app.entsog import RANGE_CACHE
    network,_,_,text=shared_srg_seed
    obj=json.loads(text)
    key=f'{RANGE_CACHE}{DAY}:{DAY}'
    # Isolate a single native day so a separate historical edition cannot mask it.
    obj['entries']=[r for r in obj['entries'] if not r['key'].startswith(RANGE_CACHE) or r['key']==key]
    target=Store(tmp_path/'revisions.sqlite3')
    shared.install(target,json.dumps(obj),network,NOW,source='first')
    prior=target.cached(key)
    later=NOW+timedelta(minutes=1)
    obj['generated_at']=later.isoformat()
    entry=next(r for r in obj['entries'] if r['key']==key)
    entry['acquired_at']=later.isoformat()
    payload=json.loads(entry['payload'])
    if change=='omission':payload['operationalData'].pop()
    elif change=='null':payload['operationalData'][-1]['value']=None
    elif change=='conflict':
        row=deepcopy(payload['operationalData'][-1]);row['value']=9_000_000
        payload['operationalData'].append(row)
    else:
        target.cache(key,(later+timedelta(minutes=1)).isoformat(),prior[1])
    payload['meta']['count']=payload['meta']['total']=len(payload['operationalData'])
    entry['payload']=json.dumps(payload)
    shared.install(target,json.dumps(obj),network,later+timedelta(minutes=2),source='newer')
    measure=observed(network,target,later+timedelta(minutes=2),DAY).demand_actual
    if change in ('omission','newer_local'):
        assert measure.value==3 and measure.coverage.valid==3
        if change=='omission':assert target.cached(key)==prior
    else:
        assert measure.value is None and measure.coverage.valid==2
        assert target.cached(key)[0]==later.isoformat()


def test_shared_srg_publication_metadata_and_original_age_are_not_promoted(shared_srg_seed,tmp_path):
    from gasops_app import entsog_shared_cache as shared
    from gasops_app.entsog import RANGE_CACHE
    network,_,_,text=shared_srg_seed
    obj=json.loads(text)
    for entry in obj['entries']:
        if not entry['key'].startswith(RANGE_CACHE):continue
        payload=json.loads(entry['payload'])
        for row in payload['operationalData']:row['flowStatus']='Provisional'
        payload['meta']['total']=2*len(payload['operationalData'])
        entry['payload']=json.dumps(payload)
    later=NOW+timedelta(days=2)
    store=Store(tmp_path/'aged.sqlite3')
    shared.install(store,json.dumps(obj),network,later,source='public')
    ctx=source_context(network,(),{},later,store=store,first=DAY,last=DAY)
    assert all('metadati_totale_discordante' in m.flags[DAY] for _,_,m in ctx['srg'])
    measure=observed(network,store,later,DAY).demand_actual
    assert measure.value==3 and measure.retrieved_at==NOW and measure.freshness=='stale'
    assert any('non confermato' in w for w in measure.warnings)


@pytest.mark.parametrize('day,hours',[(date(2026,3,28),23),(date(2026,10,24),25)])
def test_shared_srg_preserves_dst_gas_day(provider,tmp_path,day,hours):
    from gasops_app import entsog_shared_cache as shared
    from gasops_app.italian_network_sources import load_catalog
    from gasops_app.entsog import cached_windows
    network,store,run=provider
    now=gas_day_bounds(day)[1]+timedelta(hours=1);run['now']=now
    load_catalog(store);ops.load_range(store,day,day,now=now)
    target=Store(tmp_path/'dst.sqlite3')
    shared.install(target,shared.export(store,network,now),network,now,source='public')
    windows=cached_windows(target,day,day,now)
    assert len(windows)==1 and windows[0][2].valid_slots==3
    assert (gas_day_bounds(day)[1]-gas_day_bounds(day)[0]).total_seconds()==hours*3600
    assert combine([windows[0][2]],day,day).rows.iloc[0].demand_gwh==3


def test_shared_srg_collector_stops_on_503_and_retains_native_kpi(shared_srg_seed,monkeypatch):
    from scripts import refresh_entsog_shared_cache as collector
    from gasops_app import entsog_shared_cache as shared
    from gasops_app.public_data import SourceUnavailable
    from gasops_app.event_recovery import provider_paused
    network,store,_,text=shared_srg_seed
    calls=[]
    def unavailable(*a,**kw):
        calls.append(1)
        raise SourceUnavailable('busy',code='http_error',http_status=503,retry_after_seconds=60)
    monkeypatch.setattr(collector,'load_range',unavailable)
    monkeypatch.setattr(collector,'load_catalog',lambda *a,**kw:pytest.fail('SRG pause must stop collection'))
    report=collector.collect(store,network,NOW,clock=lambda:NOW,pause=lambda _:None)
    assert calls==[1] and report[0]['source']=='srg' and report[0]['http_status']==503
    assert provider_paused(ops.journal(store),'entsog',NOW)
    assert shared.export(store,network,NOW)==text


def test_shared_srg_new_daily_editions_do_not_evict_history(shared_srg_seed):
    from gasops_app import entsog_shared_cache as shared
    from gasops_app.entsog import RANGE_CACHE
    network,store,run,_=shared_srg_seed
    for step in (1,2,3):
        run['now']=NOW+timedelta(days=step)
        day=DAY+timedelta(days=step)
        ops.load_range(store,day,day,now=run['now'])
    # A later backfill of an old day must not displace the newest gas days.
    ops.load_range(store,DAY-timedelta(days=8),DAY-timedelta(days=8),now=run['now'])
    obj=json.loads(shared.export(store,network,run['now']))
    keys={r['key'] for r in obj['entries'] if r['key'].startswith(RANGE_CACHE)}
    assert keys=={f'{RANGE_CACHE}{DAY-timedelta(days=13)}:{DAY}',
                  *(f'{RANGE_CACHE}{DAY+timedelta(days=i)}:{DAY+timedelta(days=i)}' for i in (2,3))}


def test_shared_srg_catalogue_timeout_cannot_start_work_after_deadline(provider,monkeypatch):
    from scripts import refresh_entsog_shared_cache as collector
    network,store,_=provider
    tick=[0];real=collector.load_catalog
    def catalogue(*args,**kw):
        value=real(*args,**kw);tick[0]=151
        return value
    monkeypatch.setattr(collector,'load_catalog',catalogue)
    monkeypatch.setattr(collector,'load_group',lambda *a,**kw:pytest.fail('No request after deadline'))
    report=collector.collect(store,network,NOW,clock=lambda:NOW,pause=lambda _:None,elapsed=lambda:tick[0])
    assert len(report)==2 and all(r['source']=='srg' and r['outcome']=='received' for r in report)
