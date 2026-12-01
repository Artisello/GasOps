"""Opt-in live validation of Piombino quantity parser, isolated from production."""
import argparse
from datetime import date
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from gasops_app import piombino_quantities as q
from gasops_app.italian_network import load_network_assets
from gasops_app.italian_network_sources import load_catalog
from gasops_app.piombino_probe import _identity
from gasops_app.public_data import SourceUnavailable,acquisition_diagnostic_fields
from gasops_app.store import Store
from gasops_app.models import utc_now


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--day",required=True,type=date.fromisoformat)
    parser.add_argument("--output",type=Path,default=Path("igor-piombino-quantities-acceptance.json"))
    args=parser.parse_args()
    report={"gas_day":str(args.day),"event_coverage_certified":False,"outage_certified":False}
    with TemporaryDirectory() as directory:
        store=Store(Path(directory)/"acceptance.sqlite3")
        binding=q.binding_for(load_network_assets())
        try:
            catalog=load_catalog(store)
            if binding is None or catalog.get("failed") or not _identity(binding,catalog):
                report["outcome"]="catalog_unverified"
            else:
                result=q.load(store,binding,args.day)
                report.update(result,acquired=result["acquired"].isoformat(),outcome="received")
                if result.get("failed"):
                    report["outcome"]="refresh_failed"
        except (SourceUnavailable,ValueError,OSError) as exc:
            report.update(acquisition_diagnostic_fields(exc),outcome="failed")
    report["checked_at"]=utc_now().isoformat()
    args.output.write_text(json.dumps(report,indent=2,ensure_ascii=False),encoding="utf-8")
    print(json.dumps(report,ensure_ascii=False),flush=True)


if __name__=="__main__":
    main()
