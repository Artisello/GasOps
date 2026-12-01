"""Opt-in live production bootstrap benchmark in a disposable SQLite database."""
import argparse
from datetime import date,timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from gasops_app import operational_acquisition as ops
from gasops_app.entsog_bulk import diagnostics
from gasops_app.gas_calendar import closed_gas_day
from gasops_app.gas_data import cached_sources,entsog_cache_audit
from gasops_app.italian_network import load_network_assets,verified_bindings
from gasops_app.models import utc_now
from gasops_app.store import Store
from gasops_app.public_data import cached_only


def benchmark(store,network,day,*,sha,clock=utc_now,elapsed=monotonic):
    now=clock()
    if not closed_gas_day(now)-timedelta(days=76)<=day<=closed_gas_day(now):
        raise ValueError("Choose a closed 14-day window inside 90-day history.")
    first=day-timedelta(days=13)
    # Refuse a non-empty cache: otherwise this is not a cold benchmark.
    if store.cached_entries("italian-map-",limit=1) or store.cached_entries("entsog-",limit=1) or ops.journal(store):
        raise ValueError("Benchmark requires a disposable cold cache.")
    started=elapsed()
    # Production bootstrap path only: no extra per-point, event or SRG queries.
    # Includes catalogue acquisition, the two bulk groups and journal commits.
    ops.synchronize(store,network,(),now,clock=clock,bulk_day=day)
    bootstrap_seconds=round(elapsed()-started,3)
    read_started=elapsed()
    captured=clock()
    reopened=Store(store.path)
    cache_audit={}
    with cached_only():
        snapshots,_,_,notices=cached_sources(reopened,network,captured,first,day,network_audit=cache_audit)
        saved=ops.journal(reopened)
        audit=entsog_cache_audit({"first":first,"last":day,"snapshots":snapshots,
            "entsog_cache_audit":cache_audit,"notices":notices},network,saved,day,captured)
    projection_seconds=round(elapsed()-read_started,3)
    attempts=diagnostics(network,saved,day,captured)
    groups=attempts["groups"]
    expected=len(verified_bindings(network))*14
    numeric=audit["projected"]
    bulk_cells=sum(len(r.get("bulk_flow_days",[])) for r in audit["points"])
    return {"version":1,"commit_sha":sha,"gas_day":str(day),"first":str(first),
            "started_at":now.isoformat(),"captured_at":captured.isoformat(),
            "scope":"Disposable SQLite; production bootstrap only; no browser timing",
            "bootstrap_seconds":bootstrap_seconds,"reopen_projection_seconds":projection_seconds,
            "total_seconds":round(elapsed()-started,3),"expected_cells":expected,
            "projected_cells":numeric,"bulk_projected_cells":bulk_cells,
            "full_numeric_grid":expected==224 and numeric==expected and bulk_cells==expected,
            "group_attempts_recorded":sum(r["outcome"]!="not_recorded" for r in groups),
            "group_fresh_successes":sum(r["outcome"]=="complete" and r.get("cache_reused") is False for r in groups),
            "catalog":attempts["catalog"],"groups":groups,"provider_paused":ops.journal(reopened).get("provider_retry_at",{}).get("entsog"),
            "cache_audit":audit,"qualification_changed":False,"operational_certification":False,
            "limitation":"End-to-end bootstrap and cache projection only; not Streamlit UI latency or a comparison against an identical sequential run."}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--day",required=True,type=date.fromisoformat)
    parser.add_argument("--sha",required=True)
    parser.add_argument("--output",type=Path,default=Path("igor-entsog-bulk-benchmark.json"))
    args=parser.parse_args()
    with TemporaryDirectory(prefix="igor-entsog-bulk-bench-") as directory:
        report=benchmark(Store(Path(directory)/"benchmark.sqlite3"),load_network_assets(),args.day,sha=args.sha)
    args.output.write_text(json.dumps(report,indent=2,ensure_ascii=False,allow_nan=False),encoding="utf-8")
    print(json.dumps({k:v for k,v in report.items() if k!="cache_audit"},ensure_ascii=False),flush=True)


if __name__=="__main__":
    main()
