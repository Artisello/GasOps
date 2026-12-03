"""Collect a bounded public cache for all app instances, outside user sessions."""
import argparse
from datetime import timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import sleep,monotonic

from gasops_app import entsog_shared_cache as shared
from gasops_app.entsog_bulk import groups,load_group
from gasops_app.event_recovery import provider_paused,throttle
from gasops_app.gas_calendar import closed_gas_day
from gasops_app.italian_network import load_network_assets
from gasops_app.italian_network_sources import load_catalog
from gasops_app.models import utc_now
from gasops_app.operational_acquisition import journal
from gasops_app.public_data import acquisition_diagnostic_fields,refresh_diagnostic_fields
from gasops_app.store import Store


def collect(store,network,now,*,history=False,clock=utc_now,pause=sleep,elapsed=monotonic):
    started=elapsed()
    catalog=load_catalog(store)
    if catalog.get("failed"):
        throttle(store,journal(store),"entsog",clock(),refresh_diagnostic_fields(catalog))
        return []
    day=closed_gas_day(now)
    # First serve D-1 and the briefing's D-2, then optional history/details.
    # A two-day LNG query returned 503 while the same group/day succeeded.
    # Publish the briefing day before attempting the newest day/history.
    windows=[(day-timedelta(days=1),day-timedelta(days=1),False),(day,day,False)]
    if history:windows.append((day-timedelta(days=13),day,False))
    windows.append((day-timedelta(days=1),day-timedelta(days=1),True))
    attempts=[]
    for first,last,detailed in windows:
        for group in groups(network):
            if elapsed()-started>=150:return attempts
            if provider_paused(journal(store),"entsog",clock()):return attempts
            fields={"reason_code":None,"http_status":None}
            try:
                result=load_group(store,group,first,last,clock(),refresh=True,detailed=detailed)
                if result["failed"]:fields=refresh_diagnostic_fields(result)
                attempts.append({"first":str(first),"last":str(last),"detailed":detailed,
                    "points":len(group),"outcome":"failed" if result["failed"] else "received",**fields})
            except (ValueError,RuntimeError,OSError) as error:
                fields=acquisition_diagnostic_fields(error)
                attempts.append({"first":str(first),"last":str(last),"detailed":detailed,"outcome":"failed",**fields})
            if throttle(store,journal(store),"entsog",clock(),fields) or fields.get("http_status") in (401,403,429,503):return attempts
            pause(.5)
    return attempts


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,default=shared.BUNDLED)
    parser.add_argument("--previous",type=Path)
    parser.add_argument("--history",action="store_true")
    args=parser.parse_args()
    network=load_network_assets();now=utc_now()
    with TemporaryDirectory() as folder:
        store=Store(Path(folder)/"public.sqlite3")
        for path in (shared.BUNDLED,args.previous):
            if path and path.exists():
                try:shared.install(store,path.read_text(),network,now,source="previous_public_cache")
                except (ValueError,TypeError,KeyError):pass
        shared.sync(store,network,now=now)
        attempts=collect(store,network,now,history=args.history)
        text=shared.export(store,network,utc_now())
        # Validate before atomic replacement. No failed acquisition erases a file.
        args.output.parent.mkdir(parents=True,exist_ok=True)
        temporary=args.output.with_suffix(".tmp")
        temporary.write_text(text)
        temporary.replace(args.output)
        print(json.dumps({"entries":len(json.loads(text)["entries"]),"attempts":attempts}))
    return 0


if __name__=="__main__":raise SystemExit(main())
