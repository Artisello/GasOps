from datetime import date,datetime,timedelta,timezone
import json
import pytest
from gasops_app import entsog,srg_history as h,operational_acquisition as ops
from gasops_app import operational_demand_forecast as f
from gasops_app.data import ROME
from gasops_app.store import Store

NOW=datetime(2026,12,1,18,tzinfo=timezone.utc)

def seed_month(store,first,last,*,value_for_day=None,key=None,acquired=NOW):
    rows=[]
    for i in range((last-first).days+1):
        day=first+timedelta(days=i)
        for point in entsog.POINTS:
            rows.append({"operatorKey":point[:11],"pointKey":point[11:-4],"directionKey":"exit",
                "indicator":"Physical Flow","periodType":"day","unit":"kWh/d",
                "periodFrom":datetime.combine(day,datetime.min.time().replace(hour=6),ROME).isoformat(),
                "periodTo":datetime.combine(day+timedelta(days=1),datetime.min.time().replace(hour=6),ROME).isoformat(),
                "flowStatus":"Provisional","value":100_000_000 if value_for_day is None else value_for_day(day)})
    store.cache(key or entsog.monthly_key(first),acquired.isoformat(),json.dumps({"operationalData":rows,
        "meta":{"count":len(rows),"total":len(rows),"offset":0,"limit":500}}))


def test_history_plan_bounded_and_skips_complete_month(tmp_path):
    store=Store(tmp_path/"history.sqlite3")
    seed_month(store,date(2026,10,1),date(2026,10,31))
    work=h.plan(store,{},NOW)
    assert len(work)==h.BATCH==6
    assert work[0]==(date(2026,11,1),date(2026,11,30))
    assert work[1]==(date(2026,9,1),date(2026,9,30))
    assert all(first!=date(2026,10,1) for first,_ in work)
    assert not h.plan(store,{"srg_history_last_batch":NOW.isoformat()},NOW)
    assert not h.plan(store,{"provider_throttle":{"entsog":NOW.isoformat()}},NOW)
    assert len(list(entsog.month_windows(date(2026,11,30),entsog.FORECAST_MONTHS)))==37


def test_forecast_reads_old_months_without_network_or_demo(tmp_path,monkeypatch):
    store=Store(tmp_path/"history.sqlite3")
    seed_month(store,date(2024,1,1),date(2024,1,31))
    seed_month(store,date(2026,11,1),date(2026,11,30))
    monkeypatch.setattr(entsog,"retrieve",lambda *a,**kw:pytest.fail("Unexpected network request"))
    b=f.cached_bundle(store,NOW)
    s,_=f.history(b,NOW)
    assert s.notna().sum()==61
    assert s.loc["2024-01-01"]==300
    assert s.loc["2026-11-30"]==300
    assert s.loc["2025-01-01"]!=s.loc["2025-01-01"]


def test_monthly_cache_feeds_overview_and_daily_cache_avoids_monthly_refetch(tmp_path):
    from gasops_app.gas_data import source_context
    from gasops_app.italian_network import load_network_assets
    from gasops_app.operational_snapshot import state_for_day
    from gasops_app.system_status import build_status

    store=Store(tmp_path/"history.sqlite3")
    network=load_network_assets()
    first,last=date(2026,11,1),date(2026,11,30)
    seed_month(store,first,last)
    context=source_context(network,(),{},NOW,store=store,first=last,last=last)
    state=state_for_day(context,{},NOW,last,all_srg=True)
    status=build_status(network,context["snapshots"],state,NOW,gas_day=last)
    assert status.demand_actual.value==300 and status.demand_actual.coverage.valid==3
    assert f.cached_bundle(store,NOW).origin.latest_period==str(last)

    rolling=Store(tmp_path/"daily.sqlite3")
    end=last-timedelta(days=14)
    for left,right in ((first,end),(end+timedelta(days=1),last)):
        seed_month(rolling,left,right,key=f"{entsog.RANGE_CACHE}{left}:{right}")
    assert all(a!=first for a,_ in h.plan(rolling,{},NOW))


def test_backfill_stops_after_failure_and_preserves_journal(tmp_path,monkeypatch):
    store=Store(tmp_path/"history.sqlite3")
    work=h.plan(store,{},NOW)
    calls=[]
    def fetch(store,first,end,**kw):
        calls.append((first,end))
        raise entsog.SourceUnavailable("Fixture transport failure")
    monkeypatch.setattr(entsog,"load_history_month",fetch)
    h.recover(store,work,clock=lambda:NOW,pause=lambda _:None)
    assert calls==list(work[:1])
    saved=ops.journal(store)
    assert saved["srg_history_last_batch"]==NOW.isoformat()
    assert saved["srg_history_batch"]["state"]=="finished"
    assert saved["srg_history_batch"]["attempted"]==1
    assert saved["srg_history_batch"]["planned"]==h.BATCH
    assert saved["srg_history_attempts"][str(work[0][0])]["outcome"]=="failed"
    assert not h.plan(store,saved,NOW)


def test_backfill_reuses_existing_month_cache_key_and_single_request(monkeypatch):
    calls=[]
    def retrieve(store,**kwargs):
        calls.append(kwargs)
        return "fixture"
    monkeypatch.setattr(entsog,"retrieve",retrieve)
    assert entsog.load_history_month(None,date(2024,1,1),date(2024,1,31),now=NOW)=="fixture"
    assert calls[0]["key"]=="entsog-srg-three-v4-2024-01"
    assert calls[0]["attempts"]==1 and calls[0]["timeout"]==(5,65)
    assert calls[0]["params"]["from"]=="2024-01-01" and calls[0]["params"]["to"]=="2024-01-31"


def test_failed_cached_copy_records_provider_pause(tmp_path,monkeypatch):
    store=Store(tmp_path/"history.sqlite3")
    work=h.plan(store,{},NOW)
    calls=[]
    def fetch(store,first,end,**kw):
        calls.append((first,end))
        return entsog.Month({}, {}, NOW-timedelta(days=1),True,True,valid_slots=3,
                           refresh_reason_code="rate_limit",refresh_http_status=429,
                           refresh_retry_after_seconds=3600)
    monkeypatch.setattr(entsog,"load_history_month",fetch)
    h.recover(store,work,clock=lambda:NOW,pause=lambda _:None)
    assert calls==list(work[:1])
    saved=ops.journal(store)
    record=saved["srg_history_attempts"][str(work[0][0])]
    assert record["outcome"]=="failed" and record["http_status"]==429
    assert h.provider_paused(saved,"entsog",NOW+timedelta(minutes=30))
    assert saved["srg_history_batch"]["stop_reason"]=="provider_pause"


def test_incomplete_latest_month_stays_out_of_monthly_backfill(tmp_path):
    store=Store(tmp_path/"history.sqlite3")
    now=NOW+timedelta(days=2)
    assert h.plan(store,{},now)[0]==(date(2026,11,1),date(2026,11,30))


def test_stratified_forecast_cache_keeps_older_window_visible(tmp_path):
    store=Store(tmp_path/"history.sqlite3")
    seed_month(store,date(2026,9,1),date(2026,9,30))
    _,old=store.cached(entsog.monthly_key(date(2026,9,1)))
    old_first=date(2026,9,3)
    old_last=date(2026,9,30)
    store.cache(f"{entsog.RANGE_CACHE}{old_first}:{old_last}",(NOW-timedelta(days=1)).isoformat(),old)
    seed_month(store,date(2026,11,1),date(2026,11,30))
    _,recent=store.cached(entsog.monthly_key(date(2026,11,1)))
    for i in range(24):
        first=date(2026,11,1)+timedelta(days=i)
        store.cache(f"{entsog.RANGE_CACHE}{first}:2026-11-30",NOW.isoformat(),recent)
    args=(store,date(2026,9,2),date(2026,11,30),NOW)
    assert all(a!=old_first for a,b,m in entsog.cached_ranges(*args))
    windows=entsog.cached_ranges(*args,stratified=True)
    assert len(windows)==25
    assert any(a==old_first and b==old_last for a,b,m in windows)
    assert len({(a,b) for a,b,m in windows})==len(windows)

def test_history_batch_lifecycle_and_bound(tmp_path,monkeypatch):
    store=Store(tmp_path/"history.sqlite3")
    work=h.plan(store,{},NOW)
    calls=[]
    def fetch(store,first,end,**kw):
        batch=ops.journal(store)["srg_history_batch"]
        assert batch["state"]=="running" and batch["attempted"]==len(calls)
        calls.append(first)
        return entsog.Month({}, {}, NOW,False,False,
            valid_slots=((end-first).days+1)*len(entsog.FIELDS))
    monkeypatch.setattr(entsog,"load_history_month",fetch)
    h.recover(store,work,clock=lambda:NOW,pause=lambda _:None)
    assert len(calls)==6
    assert ops.journal(store)["srg_history_batch"]["state"]=="finished"
    assert ops.journal(store)["srg_history_batch"]["attempted"]==6
    assert not h.plan(store,ops.journal(store),NOW+timedelta(minutes=1))


def test_partial_refresh_cannot_erase_previously_observed_month_cells(tmp_path,monkeypatch):
    from gasops_app import public_data
    store=Store(tmp_path/"history.sqlite3")
    first,last=date(2026,10,1),date(2026,10,31)
    seed_month(store,first,last)
    key=entsog.monthly_key(first)
    before=store.cached(key)
    payload=json.loads(before[1])
    payload["operationalData"].pop()
    payload["meta"].update(count=92,total=92)
    class Response:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def raise_for_status(self):pass
        def iter_content(self,**kwargs):yield json.dumps(payload).encode()
    monkeypatch.setattr(public_data,"utc_now",lambda:NOW+timedelta(hours=1))
    monkeypatch.setattr(public_data.requests,"get",lambda *a,**kw:Response())
    result=entsog.load_history_month(store,first,last,now=NOW+timedelta(hours=1),refresh=True)
    assert result.failed and result.cached and result.valid_slots==93
    assert result.retrieved_at==NOW and result.refresh_reason_code=="pagination_incomplete"
    assert store.cached(key)==before


def test_explicit_missing_value_is_not_silently_replaced_from_prior_month(tmp_path):
    store=Store(tmp_path/"history.sqlite3")
    first,last=date(2026,10,1),date(2026,10,31)
    seed_month(store,first,last)
    _,raw=store.cached(entsog.monthly_key(first))
    payload=json.loads(raw)
    payload["operationalData"][-1]["value"]=None
    parser=entsog.monthly_parser(store,first,last,NOW,allow_partial=True)
    result=parser(json.dumps(payload),NOW+timedelta(hours=1))
    assert result.valid_slots==92
    assert sum(v is None for v in result.values.values())==1


def test_monthly_parser_accepts_additional_coverage_without_redating_previous_copy(tmp_path):
    store=Store(tmp_path/"history.sqlite3")
    first,last=date(2026,10,1),date(2026,10,31)
    seed_month(store,first,last)
    key=entsog.monthly_key(first)
    _,full=store.cached(key)
    partial=json.loads(full)
    partial["operationalData"].pop()
    partial["meta"].update(count=92,total=92)
    store.cache(key,NOW.isoformat(),json.dumps(partial))
    parser=entsog.monthly_parser(store,first,last,NOW,allow_partial=True)
    at=NOW+timedelta(hours=1)
    result=parser(full,at)
    assert result.valid_slots==93 and result.retrieved_at==at
    assert store.cached(key)[0]==NOW.isoformat()


@pytest.mark.parametrize("reason",["pagination_incomplete","no_observation","conflicting_records"])
def test_scoped_month_failure_does_not_block_other_months(tmp_path,monkeypatch,reason):
    store=Store(tmp_path/"history.sqlite3")
    work=h.plan(store,{},NOW)
    calls=[]
    def fetch(store,first,end,**kw):
        calls.append(first)
        if len(calls)==1:
            raise entsog.SourceUnavailable("Fixture month-local failure",code=reason)
        return entsog.Month({}, {}, NOW,False,False,
            valid_slots=((end-first).days+1)*len(entsog.FIELDS))
    monkeypatch.setattr(entsog,"load_history_month",fetch)
    h.recover(store,work,clock=lambda:NOW,pause=lambda _:None)
    saved=ops.journal(store)
    assert calls==[first for first,_ in work]
    batch=saved["srg_history_batch"]
    assert batch["attempted"]==6 and batch["complete"]==5 and batch["failed"]==1
    assert batch["partial"]==0 and batch["stop_reason"]=="planned_months_attempted"
    assert saved["srg_history_attempts"][str(work[0][0])]["reason_code"]==reason

@pytest.mark.parametrize("reason,status",[("connection",None),("access_denied",403),("http_error",503),("http_error",500),("pagination_incomplete",503)])
def test_global_or_ambiguous_failure_still_stops_batch(tmp_path,monkeypatch,reason,status):
    store=Store(tmp_path/"history.sqlite3")
    work=h.plan(store,{},NOW)
    calls=[]
    def fetch(store,first,end,**kw):
        calls.append(first)
        raise entsog.SourceUnavailable("Fixture provider failure",code=reason,http_status=status)
    monkeypatch.setattr(entsog,"load_history_month",fetch)
    h.recover(store,work,clock=lambda:NOW,pause=lambda _:None)
    assert calls==[work[0][0]]
    batch=ops.journal(store)["srg_history_batch"]
    assert batch["attempted"]==1 and batch["failed"]==1
    assert batch["stop_reason"]=="request_failure"


def test_journal_success_without_cache_repaired_after_short_cooldown(tmp_path):
    store=Store(tmp_path/"history.sqlite3")
    first=date(2026,11,1)
    saved={"srg_history_attempts":{str(first):{"at":NOW.isoformat(),"outcome":"complete"}}}
    assert all(a!=first for a,_ in h.plan(store,saved,NOW+timedelta(minutes=14)))
    assert h.plan(store,saved,NOW+timedelta(minutes=15))[0][0]==first
    seed_month(store,first,date(2026,11,30))
    assert all(a!=first for a,_ in h.plan(store,saved,NOW+timedelta(minutes=15)))


def test_empty_array_has_scoped_diagnostic():
    with pytest.raises(entsog.SourceSchemaError) as err:
        entsog.parse_month({"operationaldatas":[]},date(2026,11,1),date(2026,11,30),NOW)
    assert err.value.diagnostic_code=="no_observation"


@pytest.mark.parametrize("clicked,paused,cooling,allowed,busy,expected",[
    (False,False,False,True,False,False),
    (True,False,False,True,False,True),
    (True,True,False,True,False,False),
    (True,False,True,True,False,False),
    (True,False,False,False,False,False),
    (True,False,False,True,True,False),
])
def test_lab_recovery_control_is_explicit_and_respects_limits(monkeypatch,clicked,paused,cooling,allowed,busy,expected):
    from types import SimpleNamespace
    from gasops_app import operational_demand_forecast_page as page,operational_progress
    calls=[]
    captions=[]
    watched=[]
    store=object()
    job=object()
    def button(*args,**kwargs):
        assert kwargs["disabled"]==(paused or cooling or busy or not allowed)
        return clicked and not kwargs["disabled"]
    def schedule(*args,**kwargs):
        calls.append((args,kwargs))
        return job
    monkeypatch.setattr(page,"st",SimpleNamespace(button=button,caption=captions.append))
    monkeypatch.setattr(ops,"network_allowed",lambda:allowed)
    monkeypatch.setattr(ops,"schedule",schedule)
    monkeypatch.setattr(ops,"journal",lambda _:{"connections":{}})
    monkeypatch.setattr(operational_progress,"watch",lambda *a:watched.append(a))
    recovery={"provider_pause_active":paused,"provider_retry_at":(NOW+timedelta(minutes=30)).isoformat(),
        "last_batch":NOW.isoformat() if cooling else None,
        "lane":{"state":"running"} if busy else {}}
    assert bool(page.recovery_control(store,NOW,recovery))==expected
    if expected:
        assert calls==[((store,None,NOW),{"sources":("srg",),"maintain_current":True,"forecast_history":True})]
        assert watched==[(store,job,{})]
    else:assert not calls and not watched


def test_expired_provider_pause_is_not_presented_as_active(monkeypatch,tmp_path):
    from gasops_app import operational_demand_forecast_page as page
    store=Store(tmp_path/"history.sqlite3")
    old=NOW-timedelta(hours=2)
    ops.checkpoint(store,old.isoformat(),provider_throttle={"entsog":old.isoformat()},
                   provider_retry_at={"entsog":(old+timedelta(minutes=30)).isoformat()})
    monkeypatch.setattr(page,"cached_bundle",lambda *a:None)
    r=page.current_report(store,NOW)["history_recovery"]
    assert r["provider_pause"]==old.isoformat()
    assert not r["provider_pause_active"]
    assert r["provider_retry_at"]==(old+timedelta(minutes=30)).isoformat()


def test_lab_reads_shared_multiyear_cache_without_session_or_network(tmp_path,monkeypatch):
    from gasops_app.predictive_page import srg_study_data
    store=Store(tmp_path/"history.sqlite3")
    seed_month(store,date(2024,1,1),date(2024,1,31))
    seed_month(store,date(2026,11,1),date(2026,11,30))
    monkeypatch.setattr(entsog,"retrieve",lambda *a,**kw:pytest.fail("Unexpected network request"))
    bundle,frame=srg_study_data(store,NOW)
    series,_=f.history(bundle,NOW)
    assert len(frame)==f.WINDOW
    assert frame["demand_gwh"].notna().sum()==61
    assert frame["demand_gwh"].equals(series)
    assert frame.loc["2024-01-01","power_gwh"]==100
    assert frame.loc["2025-01-01"].isna().all()


def test_lab_masks_all_sectors_on_incomplete_day(tmp_path):
    from gasops_app.predictive_page import srg_study_data
    store=Store(tmp_path/"history.sqlite3")
    first,last=date(2026,11,1),date(2026,11,30)
    seed_month(store,first,last)
    key=entsog.monthly_key(first)
    stamp,raw=store.cached(key)
    payload=json.loads(raw)
    payload["operationalData"].pop()
    payload["meta"].update(count=89,total=89)
    store.cache(key,stamp,json.dumps(payload))
    _,frame=srg_study_data(store,NOW)
    assert frame["demand_gwh"].notna().sum()==29
    assert frame.loc["2026-11-30",["demand_gwh",*entsog.FIELDS]].isna().all()


def test_lab_has_no_synthetic_fallback_when_cache_empty(tmp_path):
    from gasops_app.predictive_page import srg_study_data
    assert srg_study_data(Store(tmp_path/"history.sqlite3"),NOW)==(None,None)


def test_integrated_srg_acceptance_from_sqlite_to_lab_export_and_assistant(tmp_path,monkeypatch):
    """Synthetic provider-format fixture, never evidence of live source skill."""
    from math import cos, sin, tau, fsum
    from streamlit.testing.v1 import AppTest
    from gasops_app import operational_demand_forecast_page as page,assistant_srg,session,public_data
    from gasops_app.italiano import numero
    store=Store(tmp_path/"integrated.sqlite3")
    monkeypatch.setattr(entsog,"retrieve",lambda *a,**kw:pytest.fail("Unexpected ENTSOG retrieval"))
    monkeypatch.setattr(public_data.requests,"get",lambda *a,**kw:pytest.fail("Unexpected HTTP retrieval"))
    monkeypatch.setattr(ops,"network_allowed",lambda:False)
    monkeypatch.setattr(session,"database",lambda:store)
    monkeypatch.setattr(session,"utc_now",lambda:NOW)
    seed_month(store,date(2026,11,1),date(2026,11,30))
    partial=page.current_report(store,NOW)
    assert partial["observed_days"]==30
    assert partial["publication_state"]=="insufficient_history" and "points" not in partial
    assert not partial["risk"]["available"]
    assert assistant_srg.report(assistant_srg.QUESTION,store,NOW).assumptions[assistant_srg.KEY]==partial

    # Populate every calendar month through the same parser and SQLite keys.
    def value(day):
        return int(100_000_000+30_000_000*cos(tau*day.toordinal()/365.2425)
                   +5_000_000*sin(day.toordinal()/2)+2_000_000*day.weekday())
    for first,last in entsog.month_windows(date(2026,11,30),36):
        seed_month(store,first,last,value_for_day=value)
    started=NOW-timedelta(minutes=1)
    ops.checkpoint(store,NOW.isoformat(),replace={"cycle_owner":ops._OWNER,
        "cycle":{"entsog":{"state":"running","queued_at":started.isoformat(),"started_at":started.isoformat()}},
        "srg_history_batch":{"state":"running","started_at":started.isoformat(),"planned":6,"attempted":4}})
    paused=page.current_report(store,NOW)
    assert paused["annual_candidate_ready"] and paused["history_recovery"]["batch_active"]
    assert paused["publication_state"]=="acquiring" and "points" not in paused and not paused["risk"]["available"]
    assert assistant_srg.report(assistant_srg.QUESTION,store,NOW).assumptions[assistant_srg.KEY]==paused

    # A previous process's unfinished marker must not suppress valid results.
    ops.checkpoint(store,NOW.isoformat(),replace={"cycle_owner":"previous-process"})
    report=page.current_report(store,NOW)
    assert report["available"] and report["observed_days"]==1096
    assert report["history_recovery"]["lane"]["state"]=="interrupted"
    assert not report["history_recovery"]["batch_active"]
    assert len(report["points"])==7 and report["risk"]["available"]
    assert not report["risk"]["calibrated_probability"]
    assert report["replay_history"]["selection_last_target"]<report["replay_history"]["calibration_first"]
    for row in report["risk"]["tails"].values():
        assert not row["validated"] and not row["independence_verified"]
        if row["available"]:assert row["cvar"]>=row["var"]>=0
        else:assert row["var"] is None and row["cvar"] is None

    # Render the actual existing page and capture the bytes supplied to its
    # download widget; do not mock the numerical report or the renderer.
    exports=[]
    original_download=page.st.download_button
    def download(label,data,*args,**kwargs):
        if kwargs.get("key")=="overview_srg_forecast_export":
            exports.append(json.loads(data))
        return original_download(label,data,*args,**kwargs)
    monkeypatch.setattr(page.st,"download_button",download)
    builds=[]
    original_build=page.build
    def counted_build(*args,**kwargs):
        builds.append(True)
        return original_build(*args,**kwargs)
    monkeypatch.setattr(page,"build",counted_build)
    page._computed.clear()
    app=AppTest.from_string("from gasops_app import session,operational_demand_forecast_page as page\npage.panel(session.database(),session.utc_now())",default_timeout=45).run()
    assert not app.exception
    assert exports==[report] and len(builds)==1
    app.run()
    assert not app.exception
    assert exports==[report,report] and len(builds)==1

    run=assistant_srg.report(assistant_srg.QUESTION,store,NOW)
    assert run.assumptions[assistant_srg.KEY]==exports[0]
    assert run.input_sha256==report["source_fingerprint"] and not run.ai_usage
    assert numero(fsum(p["estimate"] for p in report["points"]),1)+" GWh" in run.summary
    assert "non consumi nazionali" in run.summary
    assert "Nessuna probabilità calibrata" in run.summary
    json.dumps(exports[0],allow_nan=False)


def test_history_plan_prioritizes_unattempted_months_and_reserves_retry_slot(tmp_path):
    store=Store(tmp_path/"history.sqlite3")
    old=NOW-timedelta(hours=3)
    saved={"srg_history_attempts":{
        "2026-11-01":{"at":old.isoformat(),"outcome":"failed","reason_code":"http_error","http_status":502,"failure_streak":3},
        "2026-10-01":{"at":(old-timedelta(hours=1)).isoformat(),"outcome":"failed","reason_code":"timeout","failure_streak":2}}}
    work=h.plan(store,saved,NOW)
    assert len(work)==h.BATCH
    assert [a for a,_ in work]==[date(2026,m,1) for m in (9,10,8,7,6,5)]
    assert date(2026,11,1) not in [a for a,_ in work]
    # A failed month still obeys its cooldown even when all other months
    # are available.
    saved["srg_history_attempts"]["2026-10-01"]["at"]=NOW.isoformat()
    assert h.plan(store,saved,NOW)[1][0]==date(2026,11,1)


@pytest.mark.parametrize("reason,status",[("timeout",None),("http_error",502)])
def test_single_transient_month_failure_allows_other_months(tmp_path,monkeypatch,reason,status):
    store=Store(tmp_path/"history.sqlite3")
    work=h.plan(store,{},NOW)
    calls=[];delays=[]
    def fetch(store,first,end,**kw):
        calls.append(first)
        if len(calls)==1:
            raise entsog.SourceUnavailable("Fixture transient failure",code=reason,http_status=status)
        return entsog.Month({}, {}, NOW,False,False,
            valid_slots=((end-first).days+1)*len(entsog.FIELDS))
    monkeypatch.setattr(entsog,"load_history_month",fetch)
    h.recover(store,work,clock=lambda:NOW,pause=delays.append)
    batch=ops.journal(store)["srg_history_batch"]
    assert calls==[first for first,_ in work]
    assert batch["planned_months"]==[str(first) for first in calls]
    assert batch["transient_failures"]==1 and batch["complete"]==5
    assert batch["failed"]==1 and batch["stop_reason"]=="planned_months_attempted"
    assert delays[0]==h.TRANSIENT_PROBE_PAUSE


@pytest.mark.parametrize("positions",[(1,2),(1,3)])
def test_second_transient_failure_stops_even_after_success(tmp_path,monkeypatch,positions):
    store=Store(tmp_path/"history.sqlite3")
    work=h.plan(store,{},NOW)
    calls=[];delays=[]
    def fetch(store,first,end,**kw):
        calls.append(first)
        if len(calls) in positions:
            raise entsog.SourceUnavailable("Fixture timeout",code="timeout")
        return entsog.Month({}, {}, NOW,False,False,
            valid_slots=((end-first).days+1)*len(entsog.FIELDS))
    monkeypatch.setattr(entsog,"load_history_month",fetch)
    h.recover(store,work,clock=lambda:NOW,pause=delays.append)
    batch=ops.journal(store)["srg_history_batch"]
    assert calls==[first for first,_ in work[:positions[1]]]
    assert batch["transient_failures"]==2
    assert batch["stop_reason"]=="transient_failure_budget"
    assert delays.count(h.TRANSIENT_PROBE_PAUSE)==1


def test_transient_probe_cannot_bypass_retry_after(tmp_path,monkeypatch):
    store=Store(tmp_path/"history.sqlite3")
    work=h.plan(store,{},NOW)
    calls=[]
    def fetch(store,first,end,**kw):
        calls.append(first)
        return entsog.Month({}, {}, NOW-timedelta(days=1),True,True,valid_slots=3,
                           refresh_reason_code="http_error",refresh_http_status=502,
                           refresh_retry_after_seconds=3600)
    monkeypatch.setattr(entsog,"load_history_month",fetch)
    h.recover(store,work,clock=lambda:NOW,pause=lambda _:pytest.fail("Unexpected probe"))
    saved=ops.journal(store)
    assert calls==[work[0][0]]
    assert saved["srg_history_batch"]["stop_reason"]=="provider_pause"
    assert h.provider_paused(saved,"entsog",NOW+timedelta(minutes=30))


def test_repair_reproduces_three_missing_months_and_unblocks_seasonal_gate(tmp_path,monkeypatch):
    store=Store(tmp_path/"history.sqlite3")
    missing={date(2024,7,1),date(2025,1,1),date(2025,7,1)}
    for first,end in entsog.month_windows(date(2026,11,30),36):
        if first not in missing:seed_month(store,first,end)
    old=NOW-timedelta(hours=3)
    attempts={str(a):{"outcome":"failed","at":old.isoformat(),"reason_code":"timeout","failure_streak":1} for a in missing}
    attempts["2025-07-01"].update(reason_code="http_error",http_status=502,failure_streak=3)
    ops.checkpoint(store,old.isoformat(),replace={"srg_history_attempts":attempts})
    series,_=f.history(f.cached_bundle(store,NOW),NOW)
    assert series.notna().sum()==1003
    assert not f._annual_ready(series)
    calls=[]
    def fetch(store,a,b,*,now,refresh):
        assert refresh and (b-a).days<7
        calls.append((a,b))
        seed_month(store,a,b,key=entsog.history_slice_key(a,b),acquired=now)
        month=a.replace(day=1)
        end=month.replace(day=31)
        return next(m for left,right,m in entsog.cached_history_slices(store,month,end,now) if (left,right)==(a,b))
    monkeypatch.setattr(entsog,"load_history_slice",fetch)
    monkeypatch.setattr(entsog,"load_history_month",lambda *a,**kw:pytest.fail("Unexpected monthly retry"))
    monkeypatch.setattr(entsog,"retrieve",lambda *a,**kw:pytest.fail("Unexpected network request"))
    work=h.plan(store,ops.journal(store),NOW)
    assert [a for a,_ in work]==[date(2025,1,1),date(2025,7,1),date(2024,7,1)]
    h.recover(store,work,clock=lambda:NOW,pause=lambda _:None)
    series,_=f.history(f.cached_bundle(store,NOW),NOW)
    assert series.notna().sum()==1024 and not f._annual_ready(series)
    assert not h.plan(store,ops.journal(store),NOW+timedelta(minutes=1))
    later=NOW+timedelta(minutes=3)
    work=h.plan(store,ops.journal(store),later)
    assert [a for a,_ in work]==[date(2025,1,8),date(2025,7,8),date(2024,7,8)]
    h.recover(store,work,clock=lambda:later,pause=lambda _:None)
    series,_=f.history(f.cached_bundle(store,later),later)
    assert series.notna().sum()==1045 and f._annual_ready(series)
    saved=ops.journal(store)
    assert saved["srg_history_attempts"]==attempts
    assert len(saved["srg_history_slice_attempts"])==6
    assert saved["srg_history_batch"]["complete"]==3
    assert all(w["mode"]=="slice" for w in saved["srg_history_batch"]["planned_windows"])
    assert len(calls)==len(set(calls))==6


def test_complete_repaired_month_skipped_and_original_acquisition_preserved(tmp_path):
    store=Store(tmp_path/"history.sqlite3")
    first,end=date(2025,1,1),date(2025,1,31)
    for i,(a,b) in enumerate(entsog.history_slices(first,end)):
        seed_month(store,a,b,key=entsog.history_slice_key(a,b),acquired=NOW-timedelta(hours=i))
    copies=entsog.cached_history_slices(store,first,end,NOW)
    assert len(copies)==5
    assert sorted(m.retrieved_at for _,_,m in copies)==[NOW-timedelta(hours=i) for i in reversed(range(5))]
    assert not h._missing_days(None,copies,first,end)
    assert entsog.cached_month(store,first,end,NOW) is None
    b=f.cached_bundle(store,NOW)
    s,flags=f.history(b,NOW)
    assert s.notna().sum()==31
    assert "acquisition_oldest="+(NOW-timedelta(hours=4)).isoformat() in flags["2025-01-31"]
    assert not any(a.month==1 and a.year==2025 for a,_ in h.plan(store,{},NOW))


def test_short_window_loader_preserves_previous_raw_copy_on_silent_omission(tmp_path,monkeypatch):
    from gasops_app import public_data
    store=Store(tmp_path/"history.sqlite3")
    a,b=date(2025,7,1),date(2025,7,7)
    key=entsog.history_slice_key(a,b)
    seed_month(store,a,b,key=key,acquired=NOW-timedelta(hours=1))
    before=store.cached(key)
    payload=json.loads(before[1])
    payload["operationalData"].pop()
    payload["meta"].update(count=20,total=20)
    requests=[]
    class Response:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def raise_for_status(self):pass
        def iter_content(self,**kwargs):yield json.dumps(payload).encode()
    def get(*args,**kwargs):
        requests.append(kwargs)
        return Response()
    monkeypatch.setattr(public_data,"utc_now",lambda:NOW)
    monkeypatch.setattr(public_data.requests,"get",get)
    month=entsog.load_history_slice(store,a,b,now=NOW,refresh=True)
    assert len(requests)==1
    assert requests[0]["params"]["from"]==str(a) and requests[0]["params"]["to"]==str(b)
    assert month.failed and month.cached and month.valid_slots==21
    assert month.retrieved_at==NOW-timedelta(hours=1) and store.cached(key)==before
    with pytest.raises(entsog.SourceSchemaError):
        entsog.load_history_slice(store,a,b+timedelta(days=1),now=NOW)


def test_failed_slice_has_own_backoff_and_does_not_repeat_same_month_in_batch(tmp_path):
    store=Store(tmp_path/"history.sqlite3")
    a,b=date(2025,7,1),date(2025,7,7)
    # Complete other months so the first task must be the targeted repair.
    for left,right in entsog.month_windows(date(2026,11,30),36):
        if left!=a:seed_month(store,left,right)
    saved={"srg_history_attempts":{str(a):{"at":(NOW-timedelta(hours=3)).isoformat(),
        "outcome":"failed","reason_code":"timeout","failure_streak":1}},
        "srg_history_slice_attempts":{h._slice_id(a,b):{"at":NOW.isoformat(),
            "outcome":"failed","reason_code":"timeout","failure_streak":1}}}
    assert h.plan(store,saved,NOW)==((a+timedelta(days=7),b+timedelta(days=7)),)
    # No extra requests when a Retry-After embargo is active.
    saved["provider_throttle"]={"entsog":NOW.isoformat()}
    assert h.plan(store,saved,NOW+timedelta(minutes=3))==()


def test_history_plan_ignores_expired_month_and_missing_days_before_exact_horizon(tmp_path,monkeypatch):
    store=Store(tmp_path/"history.sqlite3")
    now=NOW+timedelta(days=2)
    last=h.closed_gas_day(now)
    first=last-timedelta(days=entsog.FORECAST_DAYS-1)
    assert first==date(2023,12,3)
    month_start=first.replace(day=1)
    month_end=date(2023,12,31)
    expired=(date(2023,11,1),date(2023,11,30))
    monkeypatch.setattr(entsog,"month_windows",lambda *a:iter(((month_start,month_end),expired)))
    # Missing December 1-2 cannot trigger a repair; November is not read.
    seed_month(store,first,month_end,acquired=now)
    reads=[]
    original=entsog.cached_month
    def read(store,a,b,at):
        reads.append((a,b))
        return original(store,a,b,at)
    monkeypatch.setattr(entsog,"cached_month",read)
    assert h.plan(store,{},now)==()
    assert reads==[(month_start,month_end)]
    # A missing day inside the horizon must still be repaired.
    seed_month(store,first+timedelta(days=1),month_end,acquired=now)
    saved={"srg_history_attempts":{str(month_start):{"at":(now-timedelta(hours=3)).isoformat(),
        "outcome":"failed","reason_code":"timeout","failure_streak":1}}}
    assert h.plan(store,saved,now)==((month_start,date(2023,12,7)),)


def test_missing_days_detects_empty_csv_totals_but_preserves_observed_zero(tmp_path):
    store=Store(tmp_path/"history.sqlite3")
    first,last=date(2025,7,1),date(2025,7,31)
    end=first+timedelta(days=6)
    seed_month(store,first,end,key=entsog.history_slice_key(first,end),value_for_day=lambda _:0)
    copies=entsog.cached_history_slices(store,first,last,NOW)
    bundle=entsog.combine([m for _,_,m in copies],first,last)
    assert bundle.rows.loc[bundle.rows["period"]==str(first),"demand_gwh"].iloc[0] in (0,0.0,"0.0","0")
    assert bundle.rows.loc[bundle.rows["period"]==str(end+timedelta(days=1)),"demand_gwh"].iloc[0]==""
    assert h._missing_days(None,copies,first,last)=={
        end+timedelta(days=i) for i in range(1,25)}


def test_export_explains_actual_1033_day_history_and_retry_eligibility(tmp_path):
    from gasops_app import operational_demand_forecast_page as page
    store=Store(tmp_path/"history.sqlite3")
    now=NOW+timedelta(days=1)
    gaps={date(2024,7,1),date(2025,7,1)}
    for first,end in entsog.month_windows(date(2026,11,30),36):
        if first not in gaps:seed_month(store,first,end)
    saved={"srg_history_attempts":{str(a):{"outcome":"failed","at":now.isoformat(),
           "reason_code":"http_error","http_status":502,"failure_streak":3} for a in gaps}}
    ops.checkpoint(store,now.isoformat(),replace=saved)
    report=page.current_report(store,now)
    assert report["report_schema"]=="srg_forecast_v2_repair_diagnostics"
    assert report["observed_days"]==1033 and not report["available"]
    assert report["observed_days_last_730"]==698
    evidence=report["annual_readiness"]
    assert evidence["first"]=="2024-12-01" and evidence["last"]=="2026-11-30"
    assert evidence["valid_days"]==699 and evidence["calendar_days"]==730
    assert not evidence["ready"] and not report["annual_candidate_ready"]
    assert [m for m in evidence["months"] if m["missing_days"]]==[
        {"month":7,"valid_days":31,"required_days":40,"missing_days":9}]
    recovery=report["history_recovery"]
    assert recovery["slice_attempts"]=={}
    assert recovery['eligibility']['readiness_priority']==evidence
    assert {k:v for k,v in recovery["eligibility"].items() if k!='readiness_priority'}=={"state":"retry_backoff",
        "next_eligible_at":(now+timedelta(hours=1)).isoformat(),"windows":[]}
    later=now+timedelta(hours=1)
    eligibility={}
    work=h.plan(store,ops.journal(store),later,diagnostics=eligibility)
    assert work==((date(2025,7,1),date(2025,7,7)),(date(2024,7,1),date(2024,7,7)))
    assert eligibility["state"]=="eligible"
    assert eligibility["windows"]==[{"first":str(a),"last":str(b),"mode":"slice"} for a,b in work]
    json.dumps(report,allow_nan=False)


@pytest.mark.parametrize("state",["provider_pause","batch_cooldown"])
def test_recovery_plan_explains_existing_global_wait(tmp_path,state):
    store=Store(tmp_path/"history.sqlite3")
    saved=({"provider_throttle":{"entsog":NOW.isoformat()}} if state=="provider_pause"
           else {"srg_history_last_batch":NOW.isoformat()})
    diagnostics={}
    assert not h.plan(store,saved,NOW,diagnostics=diagnostics)
    assert diagnostics["state"]==state and diagnostics["windows"]==[]
    expected=NOW+(timedelta(minutes=30) if state=="provider_pause" else h.INTERVAL)
    assert diagnostics["next_eligible_at"]==expected.isoformat()


def test_forecast_cache_recomputes_when_engine_changes_but_snapshot_does_not(tmp_path,monkeypatch):
    from gasops_app import operational_demand_forecast_page as page
    store=Store(tmp_path/"history.sqlite3")
    seed_month(store,date(2026,11,1),date(2026,11,30))
    revision=["old-engine"]
    builds=[]
    original=page.build
    def counted(*args,**kwargs):
        builds.append(revision[0])
        return original(*args,**kwargs)
    monkeypatch.setattr(page,"build",counted)
    monkeypatch.setattr(page,"_engine_revision",lambda:revision[0])
    page._computed.clear()
    try:
        first=page.current_report(store,NOW)
        assert page.current_report(store,NOW)==first
        assert first["engine_revision"]=="old-engine"
        revision[0]="new-engine"
        second=page.current_report(store,NOW)
        assert second["engine_revision"]=="new-engine"
        assert second["source_fingerprint"]==first["source_fingerprint"]
        assert second["source_acquired"]==first["source_acquired"]
        assert page.current_report(store,NOW)==second
        assert builds==["old-engine","new-engine"]
    finally:
        page._computed.clear()


def test_engine_revision_changes_with_imported_forecast_source(tmp_path):
    from gasops_app import operational_demand_forecast_page as page
    for name in page._ENGINE_FILES:
        (tmp_path/name).write_text("# original",encoding="utf-8")
    first=page._engine_revision(tmp_path)
    assert len(first)==64 and page._engine_revision(tmp_path)==first
    (tmp_path/"forecast.py").write_text("# revised",encoding="utf-8")
    assert page._engine_revision(tmp_path)!=first

@pytest.mark.parametrize("warm",[False,True])
def test_recent_ordinary_work_precedes_history_even_on_cold_store(tmp_path,monkeypatch,warm):
    store=Store(tmp_path/"history.sqlite3")
    if warm:
        seed_month(store,date(2026,10,1),date(2026,10,31))
    history_work=h.plan(store,{},NOW)
    day=ops.closed_gas_day(NOW)
    ordinary=(("srg","srg",None,day,day,True),)
    calls=[]
    def recover(_store,work,**kw):
        assert tuple(work)==history_work
        calls.append("history")
    def load(*a,**kw):
        calls.append("ordinary")
        raise entsog.SourceUnavailable("Fixture transport failure",code="timeout")
    monkeypatch.setattr(h,"recover",recover)
    monkeypatch.setattr(ops,"load_range",load)
    ops.synchronize(store,None,ordinary,NOW,history_work=history_work,
                    clock=lambda:NOW,pause=0)
    assert calls==["ordinary","history"]


def test_recent_rate_limit_defers_older_srg(tmp_path,monkeypatch):
    store=Store(tmp_path/"history.sqlite3")
    work=h.plan(store,{},NOW)
    day=ops.closed_gas_day(NOW)
    calls=[]
    def load(*a,**kw):
        calls.append("ordinary")
        return entsog.Month({}, {}, NOW-timedelta(days=1),True,True,valid_slots=3,
                           refresh_reason_code="rate_limit",refresh_http_status=429,
                           refresh_retry_after_seconds=3600)
    monkeypatch.setattr(ops,"load_range",load)
    monkeypatch.setattr(entsog,"load_history_month",lambda *a,**kw:pytest.fail("Provider embargo bypass"))
    ops.synchronize(store,None,(("srg","srg",None,day,day,True),),NOW,
                    history_work=work,clock=lambda:NOW,pause=0)
    assert calls==["ordinary"]
    saved=ops.journal(store)
    assert "srg_history_batch" not in saved
    assert h.provider_paused(saved,"entsog",NOW+timedelta(minutes=30))


def test_history_503_resumes_with_slice_after_retry_after(tmp_path,monkeypatch):
    store=Store(tmp_path/"history.sqlite3")
    work=h.plan(store,{},NOW)
    def unavailable(*a,**kw):
        raise entsog.SourceUnavailable("Provider 503",code="http_error",http_status=503,retry_after_seconds=60)
    monkeypatch.setattr(entsog,"load_history_month",unavailable)
    h.recover(store,work,clock=lambda:NOW,pause=lambda _:None)
    saved=ops.journal(Store(store.path))
    assert saved["srg_history_batch"]["attempted"]==1
    assert saved["provider_retry_at"]["entsog"]==(NOW+timedelta(seconds=60)).isoformat()
    monkeypatch.setattr(ops,"network_allowed",lambda:True)
    retry={}
    assert ops.schedule(store,None,NOW+timedelta(seconds=30),sources=("srg",),
                        maintain_current=True,forecast_history=True,retry=retry) is None
    assert retry["at"]==NOW+timedelta(seconds=60)
    resumed=h.plan(store,saved,NOW+h.INTERVAL)
    first,last=work[0]
    assert (first,first+timedelta(days=6)) in resumed and (first,last) not in resumed


def test_cold_report_exposes_safe_ordinary_errors_and_durability(tmp_path,monkeypatch):
    from gasops_app import operational_demand_forecast_page as page
    store=Store(tmp_path/"history.sqlite3")
    monkeypatch.setenv("GASOPS_STATE_DIR","/private/example")
    day=str(ops.closed_gas_day(NOW))
    row={"at":NOW.isoformat(),"outcome":"failed","reason_code":"http_error",
         "http_status":502,"window_days":1,"private":"never export"}
    ops.checkpoint(store,NOW.isoformat(),request_attempts={"srg":{"first":day,"last":day,**row}},
                   daily_request_failures={"srg":{day:row}})
    report=page.current_report(Store(store.path),NOW)
    recovery=report["history_recovery"]
    assert not report["available"] and not recovery["attempts"]
    assert recovery["ordinary_srg"]["latest_request"]["http_status"]==502
    assert recovery["ordinary_srg"]["recent_failed_days"][0]["day"]==day
    assert recovery["ordinary_srg"]["failed_days_recorded"]==1
    assert recovery["storage"]=={"state_directory_configured":True,"durability":"unverified",
        "readable_srg_bundle":False,"acquisition_journal_present":True}
    assert "never export" not in json.dumps(recovery) and "/private/example" not in json.dumps(recovery)


def test_cached_public_editions_reuse_parsing_but_not_mutable_results(tmp_path,monkeypatch):
    store=Store(tmp_path/"history.sqlite3")
    first,last=date(2026,10,1),date(2026,10,31)
    seed_month(store,first,last)
    original=entsog.parse_month
    calls=[]
    def parse(*a,**kw):
        calls.append(True)
        return original(*a,**kw)
    entsog._parsed_cached_edition.cache_clear()
    monkeypatch.setattr(entsog,"parse_month",parse)
    try:
        one=entsog.cached_month(store,first,last,NOW)
        expected=one.values.copy()
        one.values.clear()
        two=entsog.cached_month(store,first,last,NOW)
        assert two.values==expected and len(calls)==1
        # Same acquisition timestamp with corrected content must miss.
        seed_month(store,first,last,value_for_day=lambda _:200_000_000)
        three=entsog.cached_month(store,first,last,NOW)
        assert three.values!=expected and len(calls)==2
        assert entsog._parsed_cached_edition.cache_info().maxsize==96
        assert entsog.cached_month(store,first,last,NOW-timedelta(seconds=1)) is None
    finally:
        entsog._parsed_cached_edition.cache_clear()

def test_reserved_slice_is_attempted_before_second_fresh_timeout(tmp_path,monkeypatch):
    store=Store(tmp_path/"history.sqlite3")
    old=NOW-timedelta(hours=3)
    saved={"srg_history_attempts":{
        "2026-11-01":{"at":old.isoformat(),"outcome":"failed",
                       "reason_code":"http_error","http_status":502,"failure_streak":1}}}
    ops.checkpoint(store,old.isoformat(),replace=saved)
    work=h.plan(store,ops.journal(store),NOW)
    assert len(work)==h.BATCH
    assert work[0]==(date(2026,10,1),date(2026,10,31))
    assert work[1]==(date(2026,11,1),date(2026,11,7))
    calls=[]
    def monthly(store,a,b,**kw):
        calls.append((a,b))
        raise entsog.SourceUnavailable("Fixture timeout",code="timeout")
    def slice_loader(store,a,b,**kw):
        calls.append((a,b))
        return entsog.Month({}, {}, NOW,False,False,
                            valid_slots=((b-a).days+1)*len(entsog.FIELDS))
    monkeypatch.setattr(entsog,"load_history_month",monthly)
    monkeypatch.setattr(entsog,"load_history_slice",slice_loader)
    h.recover(store,work,clock=lambda:NOW,pause=lambda _:None)
    assert calls==list(work[:3])
    batch=ops.journal(store)["srg_history_batch"]
    assert batch["complete"]==1 and batch["transient_failures"]==2
    assert batch["stop_reason"]=="transient_failure_budget"


def readiness_export_store(tmp_path):
    """Synthetic provider-format values, matching the operator's monthly counts."""
    import numpy as np
    now=datetime(2026,12,3,20,tzinfo=timezone.utc)
    store=Store(tmp_path/'readiness.sqlite3')
    counts={(2025,1):0,(2025,2):7,(2025,6):7,(2025,7):21,(2025,9):23,(2025,10):24,(2026,7):28}
    first_day=date(2024,12,1)
    def amount(day):
        if day.day>counts.get((day.year,day.month),31):return None
        t=(day-first_day).days
        return (1500+250*np.sin(2*np.pi*t/365.2425)+25*day.weekday()+.4*t)*1_000_000/3
    for a,b in entsog.month_windows(date(2026,12,2),25):
        seed_month(store,a,b,value_for_day=amount,acquired=now)
        # A missing acquisition is absence of rows, not an explicit provider null.
        key=entsog.monthly_key(a)
        payload=json.loads(store.cached(key)[1])
        payload['operationalData']=[r for r in payload['operationalData'] if r['value'] is not None]
        payload['meta']['count']=payload['meta']['total']=len(payload['operationalData'])
        store.cache(key,now.isoformat(),json.dumps(payload))
    # Make the noncritical retries older, as in the actual diagnostics.
    old=now-timedelta(hours=3)
    failed=[date(2025,m,1) for m in (10,9,7,6,2,1)]+[date(2026,7,1)]
    saved={'srg_history_attempts':{str(a):{'outcome':'failed','at':(old+timedelta(minutes=i)).isoformat(),
        'reason_code':'http_error','http_status':503,'retry_after_seconds':60,'failure_streak':1}
        for i,a in enumerate(failed)}}
    ops.checkpoint(store,old.isoformat(),replace=saved)
    return store,now,amount


def test_readiness_recovery_prioritizes_actual_blocking_seasons(tmp_path,monkeypatch):
    store,now,_=readiness_export_store(tmp_path)
    monkeypatch.setattr(entsog,'retrieve',lambda *a,**kw:pytest.fail('Planning is offline'))
    series,_=f.history(f.cached_bundle(store,now),now)
    evidence=f._annual_evidence(series.loc[series.first_valid_index():series.last_valid_index()])
    assert series.count()==630 and evidence['valid_days']==628
    assert {m['month']:m['missing_days'] for m in evidence['months'] if m['missing_days']}=={1:9,2:5,6:3}
    diagnostics={}
    work=h.plan(store,ops.journal(store),now,diagnostics=diagnostics)
    assert work[:3]==((date(2025,1,1),date(2025,1,7)),
                      (date(2025,2,8),date(2025,2,14)),(date(2025,6,8),date(2025,6,14)))
    assert len(work)<=h.BATCH and len({a.replace(day=1) for a,b in work})==len(work)
    assert diagnostics['readiness_priority']==evidence
    assert all((b-a).days<7 for a,b in work if a.year>=2025)


def test_coverage_repairs_unlock_existing_models_without_lowering_any_gate(tmp_path,monkeypatch):
    store,now,amount=readiness_export_store(tmp_path)
    calls=[]
    def fetch(store,a,b,*,now,refresh):
        calls.append((a,b))
        # Simulate the same upstream pause, after receiving the important cells.
        if a.month not in (1,2,6):
            raise entsog.SourceUnavailable('busy',code='http_error',http_status=503,retry_after_seconds=60)
        def recovered(day):
            value=amount(day)
            if value is not None:return value
            import numpy as np
            t=(day-date(2024,12,1)).days
            return (1500+250*np.sin(2*np.pi*t/365.2425)+25*day.weekday()+.4*t)*1_000_000/3
        seed_month(store,a,b,key=entsog.history_slice_key(a,b),value_for_day=recovered,acquired=now)
        return entsog.parse_month(json.loads(store.cached(entsog.history_slice_key(a,b))[1]),a,b,now,allow_partial=True)
    monkeypatch.setattr(entsog,'load_history_slice',fetch)
    work=h.plan(store,ops.journal(store),now)
    h.recover(store,work,clock=lambda:now,pause=lambda _:None)
    series,_=f.history(f.cached_bundle(store,now),now)
    assert series.count()==651 and not f._annual_ready(series)
    later=now+timedelta(minutes=3)
    work=h.plan(store,ops.journal(store),later)
    assert work[0]==(date(2025,1,8),date(2025,1,14))
    h.recover(store,work[:1],clock=lambda:later,pause=lambda _:None)
    bundle=f.cached_bundle(store,later)
    series,_=f.history(bundle,later)
    assert series.count()==658 and f._annual_ready(series)
    report=f.build(bundle,later,require_annual=True)
    assert report['available'] and report['annual_candidate_ready']
    assert set(report['selection_scores'])>={f.BASELINE,f.ANNUAL,f.ADAPTIVE}
    # A varying model must earn promotion against the unchanged weekly baseline.
    assert report['model']!=f.BASELINE
    assert report['selection_decision']['candidates'][report['model']]['eligible']
    from gasops_app.forecast_calendar import seasonal_reference
    import pandas as pd
    baseline=seasonal_reference(series,pd.to_datetime([p['day'] for p in report['points']]),True)
    assert any(abs(p['estimate']-b)>1 for p,b in zip(report['points'],baseline))


def test_readiness_priority_never_overrides_provider_or_slice_backoff(tmp_path):
    store,now,_=readiness_export_store(tmp_path)
    saved=ops.journal(store)
    saved['provider_retry_at']={'entsog':(now+timedelta(minutes=10)).isoformat()}
    saved['provider_throttle']={'entsog':now.isoformat()}
    assert h.plan(store,saved,now)==()
    saved=ops.journal(store)
    saved['srg_history_slice_attempts']={'2025-01-01:2025-01-07':{
        'outcome':'failed','at':now.isoformat(),'reason_code':'rate_limit','http_status':429,
        'retry_after_seconds':3600}}
    assert (date(2025,1,1),date(2025,1,7)) not in h.plan(store,saved,now)


def test_well_covered_recent_cycle_can_publish_verified_short_path_without_annual_risk(tmp_path,monkeypatch):
    import numpy as np
    store,now,_=readiness_export_store(tmp_path)
    bundle=f.cached_bundle(store,now)
    monkeypatch.setattr(f,'_risk_replay',lambda *a,**kw:pytest.fail('Annual risk gate must remain closed'))
    monkeypatch.setattr(np.random,'default_rng',lambda *a,**kw:pytest.fail('No Monte Carlo for short-term-only report'))
    report=f.build(bundle,now,require_annual=True)
    assert report['available'] and report['short_term_only']
    assert report['publication_state']=='evaluated_short_term'
    assert not report['annual_candidate_ready'] and not report['risk']['available']
    assert 'simulations' not in report['risk'] and 'tails' not in report['risk']
    assert f.ANNUAL not in report['selection_scores'] and f.ADAPTIVE not in report['selection_scores']
    assert report['model']==f.AUTOREGRESSIVE
    decision=report['short_term_validation']
    assert decision['candidate']==report['model'] and decision['candidates'][report['model']]['eligible']
    assert decision['selection_last_target']<decision['verification_first_origin']
    assert not decision['annual_coverage_verified'] and not decision['prospective_verified']
    assert decision['scores'][report['model']]['mae']<.95*decision['scores'][f.BASELINE]['mae']
    assert all(p['estimate']>=0 for p in report['points'])
    assert any(abs(p['estimate']-old['value'])>1 for p,old in zip(report['points'],report['history'][-7:]))
    from gasops_app.assistant_srg import lines
    text=' '.join(lines(report))
    assert 'Copertura annuale insufficiente' in text and 'rischio non pubblicato' in text


def test_short_term_candidate_failing_later_block_is_not_reselected_or_published(tmp_path,monkeypatch):
    store,now,_=readiness_export_store(tmp_path)
    bundle=f.cached_bundle(store,now)
    real=f._predictions
    last=f.history(bundle,now)[0].last_valid_index()
    split=last-timedelta(days=218)
    def fail_late(train,dates,models,**kw):
        predictions=real(train,dates,models,**kw)
        if train.index[-1]>=split and f.AUTOREGRESSIVE in predictions:
            predictions[f.AUTOREGRESSIVE]=predictions[f.AUTOREGRESSIVE]+10000
        return predictions
    monkeypatch.setattr(f,'_predictions',fail_late)
    report=f.build(bundle,now,require_annual=True)
    assert not report['available'] and not report['risk']['available']
    assert report['publication_state']=='insufficient_short_term_skill'
    assert report['selection_decision']['selected']==f.AUTOREGRESSIVE
    assert report['short_term_validation']['candidate']==f.AUTOREGRESSIVE
    assert report['reference']['model']==f.BASELINE
    assert 'points' not in report


def test_short_term_requires_recent_seasonal_support_and_still_waits_for_active_batch(tmp_path,monkeypatch):
    store,now,_=readiness_export_store(tmp_path)
    bundle=f.cached_bundle(store,now)
    monkeypatch.setattr(f,'_predictions',lambda *a,**kw:pytest.fail('Premature fit'))
    assert f.build(bundle,now,require_annual=True,history_in_progress=True)['publication_state']=='acquiring'
    seed_month(store,date(2026,1,1),date(2026,1,31),value_for_day=lambda _:None,acquired=now)
    report=f.build(f.cached_bundle(store,now),now,require_annual=True)
    assert not report['available'] and report['publication_state']=='insufficient_history'
