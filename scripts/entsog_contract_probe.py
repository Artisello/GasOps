"""Opt-in public ENTSOG contract probe. No database or qualification writes."""
import argparse
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, quote
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

BASE = "https://transparency.entsog.eu/api/v1/"
TARVISIO = "IT-TSO-0001ITP-00040entry"
SRG = "IT-TSO-0001DIS-00005exit,IT-TSO-0001FNC-00006exit,IT-TSO-0001FNC-00005exit"
MAX_BYTES = 1_000_000
STOP_HTTP = {401, 403, 429, 503}
FIELDS = ("operatorKey", "pointKey", "directionKey", "indicator", "periodType",
          "periodFrom", "periodTo", "unit", "value", "flowStatus", "lastUpdateDateTime",
          "isNA", "dataSet")


def cases(day):
    def ops(point, start, end, zone, indicator="Physical Flow", limit=20):
        return {"pointDirection": point, "from": str(start), "to": str(end),
                "indicator": indicator, "periodType": "day", "timeZone": zone,
                "limit": limit, "offset": 0}
    def event(point):
        return {"operatorKey": "IT-TSO-0001", "pointKey": point, "directionKey": "entry",
                "from": str(day), "to": str(day+timedelta(days=1)),
                "timeZone": "CET", "limit": 200}
    older = day-timedelta(days=14)
    return [
        ("tarvisio_cet", "operationaldatas", ops(TARVISIO, day, day, "CET")),
        ("tarvisio_wet", "operationaldatas", ops(TARVISIO, day, day, "WET")),
        ("tarvisio_wet_wider", "operationaldatas", ops(TARVISIO, day, day+timedelta(days=1), "WET")),
        ("tarvisio_older_wet", "operationaldatas", ops(TARVISIO, older, older, "WET")),
        ("tarvisio_nomination", "operationaldatas", ops(TARVISIO, day, day, "WET", "Nomination")),
        ("srg_cet", "operationaldatas", ops(SRG, day, day, "CET")),
        ("srg_wet", "operationaldatas", ops(SRG, day, day, "WET")),
        ("piombino_interruptions", "interruptions", event("LNG-00069")),
        ("gorizia_interruptions", "interruptions", event("ITP-00049")),
    ]


def programme_cases(day):
    """Explicit opt-in controls; the normal nine-case probe stays unchanged."""
    points={"tarvisio":TARVISIO,"mazara":"IT-TSO-0001ITP-00093entry"}
    return [(f"{label}_{indicator.lower()}_cet","operationaldatas",
             {"pointDirection":point,"from":str(day),"to":str(day),"indicator":indicator,
              "periodType":"day","timeZone":"CET","limit":20,"offset":0})
            for label,point in points.items() for indicator in ("Nomination","Renomination")]


def interruption_cases(day):
    def events(point,first):
        return {"operatorKey":"IT-TSO-0001","pointKey":point,"directionKey":"entry",
                "from":str(first),"to":str(day+timedelta(days=1)),"timeZone":"CET","limit":200}
    return [
        ("piombino_covering_interruptions","interruptions",events("LNG-00069",day-timedelta(days=1))),
        ("ravenna_interruptions","interruptions",events("LNG-00082",day)),
        ("piombino_firm_interruption_indicators","operationaldatas",
         {"pointDirection":"IT-TSO-0001LNG-00069entry","from":str(day),"to":str(day),
          "indicator":"Firm Interruption Planned - Interrupted,Firm Interruption Unplanned - Interrupted",
          "periodType":"day","timeZone":"CET","limit":20,"offset":0}),
    ]


def bulk_flow_cases(day):
    """Opt-in: 16 directions, split into two 8-point, 14-day scopes."""
    groups=(
        ("ITP-00008entry","ITP-00008exit","ITP-00040entry","ITP-00040exit",
         "ITP-00049entry","ITP-00049exit","ITP-00074entry","ITP-00093entry"),
        ("ITP-00136entry","ITP-00136exit","ITP-00278exit","LNG-00004entry",
         "LNG-00015entry","LNG-00019entry","LNG-00069entry","LNG-00082entry"),
    )
    return [(f"bulk_flow_{i+1}","operationaldatas",
             {"pointDirection":",".join("IT-TSO-0001"+p for p in points),
              "from":str(day-timedelta(days=13)),"to":str(day),"indicator":"Physical Flow",
              "periodType":"day","timeZone":"CET","limit":500,"offset":0})
            for i,points in enumerate(groups)]


def bulk_coverage(rows,params):
    """Count numeric candidates, never infer revision completeness."""
    first,last=map(date.fromisoformat,(params["from"],params["to"]))
    points=set(params["pointDirection"].split(","))
    zone=ZoneInfo("Europe/Rome")
    values={}
    for r in rows:
        try:
            point="".join(str(r[k]) for k in ("operatorKey","pointKey","directionKey"))
            start=datetime.fromisoformat(r["periodFrom"])
            stop=datetime.fromisoformat(r["periodTo"])
            if start.utcoffset() is None or stop.utcoffset() is None:continue
            local=start.astimezone(zone)
            day=local.date()
            expected_start=datetime.combine(day,datetime.min.time(),zone)+timedelta(hours=6)
            expected_stop=datetime.combine(day+timedelta(days=1),datetime.min.time(),zone)+timedelta(hours=6)
            if (point not in points or not first<=day<=last or start!=expected_start or stop!=expected_stop
                or r["indicator"]!="Physical Flow" or r["periodType"].lower()!="day"
                or r["unit"].lower()!="kwh/d" or str(r.get("isNA")).lower() in ("true","1")):continue
            number=Decimal(str(r["value"]))
            if not number.is_finite() or number<0:continue
            values.setdefault((point,day),set()).add(number)
        except (KeyError,ValueError,TypeError,AttributeError,InvalidOperation):
            continue
    return {"expected":len(points)*((last-first).days+1),
            "numeric_candidates":sum(len(v)==1 for v in values.values()),
            "conflicting_cells":sum(len(v)>1 for v in values.values()),
            "point_counts":{p:sum(k[0]==p and len(v)==1 for k,v in values.items()) for p in sorted(points)},
            "qualified":False}


def summarize(body, endpoint, params=None):
    result = {"sha256": sha256(body).hexdigest(), "bytes": len(body)}
    try:
        payload = json.loads(body.decode("utf-8-sig"))
    except (ValueError, UnicodeError):
        return {**result, "schema": "non_json"}
    if not isinstance(payload, dict):
        return {**result, "schema": "unexpected"}
    meta = payload.get("meta")
    if payload == {"message": "No result found"}:
        return {**result, "schema": "provider_no_result"}
    result["meta"] = {k: meta[k] for k in ("count", "total", "offset", "limit")
                      if isinstance(meta, dict) and type(meta.get(k)) is int}
    if isinstance(meta,dict) and meta.get("timezone") in ("CET","CEST","WET","WEST","UTC"):
        result["response_timezone"] = meta["timezone"]
    keys = ("operationalData", "operationaldatas", "operationaldata") if endpoint == "operationaldatas" else ("interruptions", "interruption")
    rows = next((payload[k] for k in keys if isinstance(payload.get(k), list)), None)
    if rows is None or any(not isinstance(r, dict) for r in rows):
        return {**result, "schema": "no_recognized_array"}
    result["schema"] = "records"
    result["received"] = len(rows)
    if params and endpoint=="operationaldatas" and params.get("indicator")=="Physical Flow" and "," in params.get("pointDirection",""):
        result["bulk_coverage"]=bulk_coverage(rows,params)
    # A bounded projection of public operational fields, not arbitrary provider text.
    if endpoint in ("operationaldatas","interruptions"):
        fields=FIELDS+("id","interruptionType","capacityType","restorationInformation") if endpoint=="interruptions" else FIELDS
        selected = [{k: r.get(k) for k in fields} for r in rows]
        result["records"] = selected[:40]
        result["record_projection_truncated"] = len(selected)>40
        result["projection_sha256"] = sha256(json.dumps(
            sorted(json.dumps(r,sort_keys=True) for r in selected)).encode()).hexdigest()
    return result


def probe(label, endpoint, params, *, timeout=20):
    url = BASE+endpoint+"?"+urlencode(params,quote_via=quote)
    result = {"case": label, "url": url, "started_at": datetime.now(timezone.utc).isoformat(),
              "timeout_seconds":timeout}
    try:
        with urlopen(Request(url, headers={"Accept": "application/json",
                     "User-Agent": "GasOps-public-contract-probe/1.0"}), timeout=timeout) as response:
            result["http_status"] = response.status
            result["retry_after_present"] = bool(response.headers.get("Retry-After"))
            body = response.read(MAX_BYTES+1)
            if len(body)>MAX_BYTES:
                return {**result, "schema": "response_too_large"}
            return {**result, **summarize(body, endpoint, params)}
    except HTTPError as exc:
        # Keep status and a digest/shape of public error bodies, not arbitrary messages.
        info={**result, "http_status": exc.code,
              "retry_after_present": bool(exc.headers.get("Retry-After"))}
        try:
            with exc:
                body=exc.read(MAX_BYTES+1)
        except (OSError, TimeoutError):
            return {**info, "schema":"error_body_unavailable"}
        return {**info, **(summarize(body, endpoint) if len(body)<=MAX_BYTES else {"schema":"response_too_large"})}
    except (URLError, OSError, TimeoutError) as exc:
        return {**result, "transport_error": type(exc).__name__}


def compare(results, a, b):
    left,right=results.get(a,{}),results.get(b,{})
    hashes=(left.get("projection_sha256"),right.get("projection_sha256"))
    return {"left":a,"right":b,"same_projection":hashes[0]==hashes[1]
            if all(hashes) and left.get("http_status")==right.get("http_status")==200 else None}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--day",type=date.fromisoformat)
    parser.add_argument("--output",type=Path,default=Path("igor-entsog-contract-probe.json"))
    parser.add_argument("--timeout",type=int,default=20,choices=(20,35,65))
    parser.add_argument("--case",action="append",help="Run only named cases (repeatable)")
    args=parser.parse_args()
    local=datetime.now(ZoneInfo("Europe/Rome"))
    closed=local.date()-timedelta(days=1 if local.hour>=6 else 2)
    day=args.day or closed-timedelta(days=2)
    if day>closed-timedelta(days=1):
        parser.error("Choose a gas day at least one day before the last closed day.")
    selected=cases(day)
    if args.case:
        selected+=programme_cases(day)+interruption_cases(day)+bulk_flow_cases(day)
        names=set(args.case)
        if names-{label for label,_,_ in selected}:parser.error("Unknown case name.")
        selected=[case for case in selected if case[0] in names]
    results={}
    transport_streak=0
    stopped=None
    for label, endpoint, params in selected:
        item=probe(label,endpoint,params,timeout=args.timeout)
        results[label]=item
        print(label, item.get("http_status"),item.get("received"),item.get("meta"),item.get("bulk_coverage"),flush=True)
        transport_streak=transport_streak+1 if item.get("transport_error") else 0
        if item.get("http_status") in STOP_HTTP or item.get("retry_after_present"):
            stopped="provider_pause"
            break
        if transport_streak>=2:
            stopped="consecutive_transport_failures"
            break
        time.sleep(2)
    report={"version":2,"stopped_reason":stopped,"gas_day":str(day),"completed_at":datetime.now(timezone.utc).isoformat(),
            "requests":list(results.values()),"planned":len(selected),
            "attempted":len(results),"http_responses":sum("http_status" in r for r in results.values()),
            "comparisons":[compare(results,"tarvisio_cet","tarvisio_wet"),
                           compare(results,"srg_cet","srg_wet")],
            "qualification_changed":False,"limitation":"Diagnostic only; no interpretation of meta.total or HTTP 404 as no data."}
    args.output.write_text(json.dumps(report,indent=2,ensure_ascii=False),encoding="utf-8")
    print("Report:",args.output)


if __name__=="__main__":
    main()
