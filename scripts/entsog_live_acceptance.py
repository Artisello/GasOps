"""Opt-in live acceptance of the production ENTSOG loaders in a disposable cache.

One closed day, one sequential pass, no retries beyond existing loader bounds.
This is not a production deployment test or a certified national balance.
"""
import argparse
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import json
from time import monotonic, sleep

from gasops_app.entsog import FIELDS, load_range
from gasops_app.entsog_confirmation import _chronology, sector_state, point_state
from gasops_app.entsog_publication import classify
from gasops_app.event_recovery import point_diagnostics
from gasops_app.gas_calendar import closed_gas_day
from gasops_app.italian_network import load_network_assets, verified_bindings
from gasops_app.italian_network_sources import load_catalog, load_point
from gasops_app.italian_network_events import load_interruptions
from gasops_app.models import utc_now
from gasops_app.operational_acquisition import _verified
from gasops_app.public_data import SourceUnavailable, acquisition_diagnostic_fields, refresh_diagnostic_fields
from gasops_app.store import Store

STOP_HTTP={401,403,429,503}


def acceptance(store, network, day, *, sha, clock=utc_now, pause=sleep, elapsed=monotonic,
               budget_seconds=2100, checkpoint=lambda report:None):
    now=clock()
    if not closed_gas_day(now)-timedelta(days=89)<=day<=closed_gas_day(now):
        raise ValueError("Select a closed gas day within 90 days.")
    bindings=tuple(sorted(verified_bindings(network),key=lambda b:b.point_direction))
    if not bindings:raise ValueError("No verified point directions.")
    report={"version":1,"commit_sha":sha,"gas_day":str(day),"started_at":now.isoformat(),
            "scope":"Disposable cache; actual production loaders; one closed gas day",
            "catalog":{},"srg":{},"points":{},"interruptions":{},
            "stopped_reason":None,"qualification_changed":False,"national_balance_certified":False}
    points=report["points"]
    events=report["interruptions"]
    for b in bindings:
        points[b.point_direction]={"outcome":"not_attempted","numeric":False,"confirmed":False,"qualified":False}
        events[b.point_direction]={"outcome":"not_attempted","complete":False}
    report["srg"]={"outcome":"not_attempted","numeric":0,"confirmed":0,"qualified":False,"expected":len(FIELDS)}
    started=elapsed()
    streak=0
    def persist():
        report["summary"]={
            "point_expected":len(bindings),
            "point_attempted":sum(r["outcome"] not in ("not_attempted","identity_unverified") for r in points.values()),
            "point_numeric":sum(r["numeric"] for r in points.values()),
            "point_confirmed":sum(r["confirmed"] for r in points.values()),
            "point_revision_scope_complete":sum(bool(r.get("revision_scope_complete")) for r in points.values()),
            "point_qualified":sum(r["qualified"] for r in points.values()),
            "event_expected":len(bindings),
            "event_attempted":sum(r["outcome"] not in ("not_attempted","identity_unverified") for r in events.values()),
            "event_complete":sum(r["complete"] for r in events.values()),
            "srg_numeric":report["srg"]["numeric"],"srg_expected":len(FIELDS),
            "srg_confirmed":report["srg"]["confirmed"],"srg_qualified":report["srg"]["qualified"]}
        groups={"border_entry":[b for b in bindings if b.external_id.startswith("ITP-") and b.direction=="entry"],
                "border_exit":[b for b in bindings if b.external_id.startswith("ITP-") and b.direction=="exit"],
                "lng_entry":[b for b in bindings if b.external_id.startswith("LNG-") and b.direction=="entry"]}
        report["summary"]["groups"]={name:{"expected":len(group),
            "numeric":sum(points[b.point_direction]["numeric"] for b in group),
            "qualified":sum(points[b.point_direction]["qualified"] for b in group)} for name,group in groups.items()}
        checkpoint(report)
    def call(row, loader, project):
        nonlocal streak
        if report["stopped_reason"]:return
        if elapsed()-started>=budget_seconds:
            report["stopped_reason"]="time_budget"
            return
        begin=elapsed()
        try:
            result=loader()
            row.update(project(result),outcome="received")
        except (SourceUnavailable,ValueError,OSError) as exc:
            row.update(acquisition_diagnostic_fields(exc),outcome="failed")
        row["duration_seconds"]=round(elapsed()-begin,3)
        code=row.get("reason_code")
        streak=streak+1 if code in ("timeout","connection") else 0
        if row.get("http_status") in STOP_HTTP or code in ("rate_limit","access_denied") or row.get("retry_after_seconds") is not None:
            report["stopped_reason"]="provider_pause"
        elif streak>=2:
            report["stopped_reason"]="consecutive_transport_failures"
        persist()
        print(json.dumps({"scope":row.get("scope"),**row},ensure_ascii=False),flush=True)
        if not report["stopped_reason"]:pause(2)
    catalog=None
    def catalogue(result):
        nonlocal catalog
        catalog=result
        return {"verified":sum(_verified(b,result) and b.point_direction not in result.get("conflicts",()) for b in bindings),
                "expected":len(bindings),"cached":bool(result.get("cached")),"failed":bool(result.get("failed"))}
    report["catalog"]["scope"]="catalog"
    call(report["catalog"],lambda:load_catalog(store,refresh=True),catalogue)
    if catalog is None or catalog.get("failed") or catalog.get("cached"):
        report["stopped_reason"]=report["stopped_reason"] or "catalog_unverified"
    def srg(result):
        keys=[(day,f) for f in FIELDS]
        numeric=sum(result.values.get(k) is not None for k in keys)
        confirmed=sum(result.values.get(k) is not None and result.publications.get(k)=="confirmed"
                      and _chronology(day,result.retrieved_at,result.revisions.get(k)) for k in keys)
        state=sector_state(result,day)
        return {"numeric":numeric,"confirmed":confirmed,"qualified":state=="confirmed",
                "state":state,"metadata_warning":bool(result.metadata_warning),
                "acquired_at":result.retrieved_at.isoformat(),"cached":result.cached,"failed":result.failed,
                "reason_code":result.refresh_reason_code,"http_status":result.refresh_http_status,
                "retry_after_seconds":result.refresh_retry_after_seconds}
    report["srg"]["scope"]="srg"
    call(report["srg"],lambda:load_range(store,day,day,refresh=True,now=clock()),srg)
    for b in bindings:
        key=b.point_direction
        points[key]["scope"]="flow:"+key
        events[key]["scope"]="events:"+key
        if report["stopped_reason"]:break
        if not _verified(b,catalog) or key in catalog.get("conflicts",()):
            points[key]["outcome"]=events[key]["outcome"]="identity_unverified"
            continue
        def flow(result):
            rows=[r for r in result.records if r.indicator=="Physical Flow" and r.gas_day==day
                  and r.quality_status=="valid" and r.value is not None and r.value>=0]
            numeric=len(rows)==1
            r=rows[0] if numeric else None
            confirmed=bool(r and classify(r.indicator,r.publication_status)=="confirmed"
                           and _chronology(day,r.retrieved_at,r.observed_at))
            state=point_state(result,day)
            return {"numeric":numeric,"confirmed":confirmed,"qualified":numeric and confirmed and state=="confirmed",
                    "revision_scope_complete":not result.partial and not result.failed,
                    "state":state,"value_gwh_d":str(r.value) if r else None,
                    "publication_status":r.publication_status if r else None,
                    "acquired_at":result.acquired.isoformat(),"partial_reasons":list(result.partial_reasons),
                    "cached":result.cached,"failed":result.failed,"reason_code":result.refresh_reason_code,
                    "http_status":result.refresh_http_status,"retry_after_seconds":result.refresh_retry_after_seconds}
        call(points[key],lambda:load_point(store,b,day,day,refresh=True,now=clock()),flow)
    for b in bindings:
        key=b.point_direction
        if report["stopped_reason"]:break
        if not _verified(b,catalog) or key in catalog.get("conflicts",()):continue
        def event(result):
            rows=point_diagnostics(network,{},day,clock(),{key:result})
            row=next(r for r in rows if r["point_direction"]==key)
            return {"complete":row["state"]=="complete","state":row["state"],
                    "acquired_at":result["acquired"].isoformat(),"received_records":result["received_records"],
                    "reported_total":result["reported_total"],"cached":result["cached"],
                    "failed":result["failed"],"partial":result["partial"],
                    **(refresh_diagnostic_fields(result) if result["failed"] else {})}
        call(events[key],lambda:load_interruptions(store,b,day,day,refresh=True),event)
    report["completed_at"]=clock().isoformat()
    report["elapsed_seconds"]=round(elapsed()-started,3)
    persist()
    return report


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--day",type=date.fromisoformat,required=True)
    parser.add_argument("--sha",required=True)
    parser.add_argument("--output",type=Path,default=Path("igor-entsog-live-acceptance.json"))
    args=parser.parse_args()
    def save(report):
        tmp=args.output.with_suffix(".tmp")
        tmp.write_text(json.dumps(report,indent=2,ensure_ascii=False),encoding="utf-8")
        tmp.replace(args.output)
    with TemporaryDirectory(prefix="igor-entsog-acceptance-") as directory:
        report=acceptance(Store(Path(directory)/"acceptance.sqlite3"),load_network_assets(),
                          args.day,sha=args.sha,checkpoint=save)
    print("LIVE ACCEPTANCE:",json.dumps(report["summary"]),flush=True)


if __name__=="__main__":
    main()
