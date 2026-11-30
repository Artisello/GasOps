"""Explicit, read-only Terna access probe. Never exposes credentials or response bodies."""
from datetime import timedelta
from math import isfinite

from .data import ROME
from .models import utc_now
from .public_data import SourceUnavailable, network_allowed, acquisition_diagnostic_fields
from . import terna_power as power

SERVICES = ("OAuth", "Actual Generation", "Total Load", "Load Forecast", "Wind Production Forecast")


def probe(client, secret, service, *, now=None):
    if service == "OAuth":
        with power.fresh_oauth():
            return _probe(client, secret, service, now=now)
    return _probe(client, secret, service, now=now)


def _probe(client, secret, service, *, now=None, token=None):
    if service not in SERVICES:
        raise ValueError("Servizio non supportato")
    now = now or utc_now()
    result = {"service": service, "checked_at": now.isoformat(),
              "oauth": "Non verificato", "status": "Non verificato",
              "detail": "", "business_id": None}
    if not network_allowed():
        result["detail"] = "Accesso rete disattivato."
        return result
    try:
        if token is None:
            token = power.get_token(client, secret)
        result["oauth"] = "OK"
        if service == "OAuth":
            result["status"] = "OK"
            return result
        observed = service in ("Actual Generation", "Total Load")
        day = power.latest_day(now) if observed else now.astimezone(ROME).date()
        if observed:
            kind = "generation" if service == "Actual Generation" else "load"
            url = power.GEN if kind == "generation" else power.LOAD
            params = power.dates(day, day, now)
            params.update({"type": list(power.SOURCES)} if kind == "generation" else {"biddingZone": "Italy"})
        else:
            from . import terna_forward as forward
            kind = "load" if service == "Load Forecast" else "wind"
            url = forward.LOAD if kind == "load" else forward.WIND
            params = {"dateFrom": day.strftime("%d/%m/%Y"),
                      "dateTo": (day + timedelta(days=1)).strftime("%d/%m/%Y"),
                      "sessionType": forward.SESSION}
        payload = power._json_request("GET", url, params=params,
            headers={"Authorization": "Bearer " + token, "Accept": "application/json"})
        result["status"] = "HTTP 200"
        evidence={}
        try:
            rows = power.parse_power(payload, kind, day, day) if observed else forward.parse(payload, kind, day, day, now,evidence=evidence)
            from .entsog import _start
            hours = (_start(day + timedelta(days=1)) - _start(day)).total_seconds() / 3600
            if observed:
                metrics = power.SOURCES if kind == "generation" else ("load",)
                valid = sum(
                    len([r for r in rows if r.get("metric") == metric]) == 1
                    and any(r.get("metric") == metric and r.get("gas_day") == str(day)
                            and r.get("valid_slots") == r.get("expected_slots")
                            and r.get("expected_slots") in power.expected_slot_counts(day,metric)
                            and r.get("gwh") is not None and not isinstance(r["gwh"], bool)
                            and isfinite(r["gwh"]) and r["gwh"] >= 0 for r in rows)
                    for metric in metrics
                )
                total = len(metrics)
            else:
                # The forward parser has already required every zone and time slot.
                valid = int(len(rows) == 1 and rows[0].get("day") == str(day)
                            and rows[0].get("metric") == kind
                            and rows[0].get("minutes") in (15, 60)
                            and rows[0].get("slots") == int(hours * 60 / rows[0]["minutes"])
                            and rows[0].get("gwh") is not None and not isinstance(rows[0]["gwh"], bool)
                            and isfinite(rows[0]["gwh"]) and rows[0]["gwh"] >= 0)
                total = 1
            result["coverage"] = {"day": str(day), "valid": valid, "expected": total}
            if observed and kind=="generation":
                result["quantity_diagnostic"]=power.quantity_diagnostic(rows)
            result["detail"] = "Copertura validata." if valid == total else "Accesso riuscito; copertura incompleta."
            if not observed and valid!=total and forward.missing_next_civil_tail(evidence,day):
                result["detail"]="Giorno civile completo; mancano le ore 00–06 del giorno successivo per il giorno gas."
        except (ValueError, KeyError, TypeError, IndexError, OverflowError) as error:
            result["detail"] = "Accesso riuscito; schema o copertura non validabile."
            if detail:=power.timestamp_diagnostic(error):
                result["timestamp_diagnostic"]=detail
        finally:
            if evidence:result["forecast_diagnostic"]=evidence
    except power.TernaHTTPError as error:
        if result["oauth"] != "OK":
            result["oauth"] = "HTTP " + str(error.status)
        result.update(status="HTTP " + str(error.status), detail=str(error),
                      business_id=error.business_id,reason_code=error.diagnostic_code)
    except SourceUnavailable as error:
        fields=acquisition_diagnostic_fields(error)
        status=fields["http_status"]
        result.update(status=f"HTTP {status}" if status is not None else "Non disponibile",
                      detail=str(error),reason_code=fields["reason_code"])
        if result["oauth"]!="OK" and status is not None:
            result["oauth"]=f"HTTP {status} · non validato"
    return result


def probe_all(client, secret, *, now=None):
    """One explicit OAuth and at most four service requests; metadata only."""
    now = now or utc_now()
    results = {}
    report = {"checked_at": now.isoformat(), "services": results,
              "coverage_passed": False, "operational_certification": False}

    def deferred(service, detail, oauth="Non verificato"):
        return {"service": service, "checked_at": now.isoformat(), "oauth": oauth,
                "status": "Non verificato", "detail": detail, "business_id": None}

    if not client or not secret or not network_allowed():
        for service in SERVICES:
            results[service] = deferred(service, "Credenziali assenti o rete disattivata.")
        return report
    with power.token_batch():
        try:
            with power.fresh_oauth():
                token = power.get_token(client, secret)
        except SourceUnavailable as error:
            fields=acquisition_diagnostic_fields(error)
            status = f"HTTP {fields['http_status']}" if fields["http_status"] is not None else "Non disponibile"
            results["OAuth"] = {**deferred("OAuth", "Autenticazione non riuscita o non validata.", status),
                                "status": status,"reason_code":fields["reason_code"]}
            for service in SERVICES[1:]:
                results[service] = deferred(service, "Non interrogato: OAuth non riuscito.", status)
            return report
        results["OAuth"] = {**deferred("OAuth", "", "OK"), "status": "OK"}
        blocked = False
        for service in SERVICES[1:]:
            if blocked:
                results[service] = deferred(service, "Non interrogato: token rifiutato o quota raggiunta.", "OK")
                continue
            result = _probe(client, secret, service, now=now, token=token)
            results[service] = result
            blocked = result["status"] in ("HTTP 401", "HTTP 429")
    report["coverage_passed"] = all(
        r["status"] == "HTTP 200" and r.get("coverage", {}).get("expected", 0) > 0
        and r["coverage"]["valid"] == r["coverage"]["expected"]
        for service, r in results.items() if service != "OAuth"
    )
    return report
