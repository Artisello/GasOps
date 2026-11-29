"""Reproducible, read-only assistant evaluation. Offline by default.

Run from repository root: python -m scripts.evaluate_assistant
Optional paid/live inference: python -m scripts.evaluate_assistant --live
No public-data acquisition, credentials in artifacts, PDF or user data.
All observations below are artificial test fixtures, not market observations.
"""
import argparse
from contextlib import ExitStack, nullcontext
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import os
import re
from time import perf_counter
from unittest.mock import patch

from gasops_app import assistant_sources as src
from gasops_app import session
from gasops_app.assistant_lookup import lookup_report
from gasops_app.llm import (CompatibleReasoner, LLMConfig, configuration, free_only_configuration,
                            GEMINI_URL,GEMINI_MODEL,OPENROUTER_URL,OPENROUTER_MODEL)
from gasops_app.ai_attribution import KEY as TRACE_KEY, provider

NOW = datetime(2026, 11, 22, 12, tzinfo=timezone.utc)
PRICE = {"source": src.PRICE, "scope": "Italia", "status": "available",
         "grain": "mese", "period": "2026-10-01", "unit": "€/MWh", "value": 34.123}
STORAGE = {"source": "GIE AGSI+", "scope": "IT", "status": "available",
           "kind": "observed", "gas_day": "2026-11-21",
           "values": {"fill_pct": 80, "stock_twh": 70}}
STALE = {"source": src.POWER[0], "scope": "Italia", "status": "stale",
         "period": "2026-11-16", "unit": "GWh elettrici", "values": {"load": 9999}}
FIXTURE_CONFIG = LLMConfig("openai/gpt-oss-120b", "https://api.groq.com/openai/v1")


def answer(text, *refs):
    return {"sections": [{"id": "answer", "text": text, "references": list(refs)}]}


def blocked(*args, **kwargs):
    raise AssertionError("Unexpected network or dataset acquisition")


class Response:
    """OpenAI-compatible fixture transport, not an actual LLM."""
    status_code = 200

    def __init__(self, value):
        self.value = value

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def iter_content(self, chunk_size):
        yield json.dumps({"choices": [{"message": {"content": json.dumps(self.value, ensure_ascii=False)},
                                       "finish_reason": "stop"}]}).encode()


def synthesis_case(name, question, public, replies, expected_mode, calls, *,
                   required=(), contains=(), forbidden=(), live_config=None):
    """Exercise the actual synthesis, citation, retry and fallback pipeline."""
    model = CompatibleReasoner(live_config or FIXTURE_CONFIG)
    bodies = []
    scripted = iter(replies)

    def fake_post(*args, **kwargs):
        bodies.append(kwargs["json"])
        return Response(next(scripted))

    with ExitStack() as stack:
        if live_config is None:
            stack.enter_context(patch("gasops_app.llm.requests.post", fake_post))
        report = lookup_report(question, deepcopy(public), NOW, reasoner=model)
    text = report.interpretation or ""
    refs = {ref for section in report.ai_sections for ref in section["references"]}
    checks = {
        "mode": report.mode == expected_mode,
        "required_citations": set(required) <= refs,
        "expected_values": all(re.search(pattern, text, re.I) for pattern in contains),
        "forbidden_claims": not any(re.search(pattern, text, re.I) for pattern in forbidden),
        "call_budget": model.calls <= calls,
        "payload_budget": model.request_bytes <= 12_000 * calls,
        "fallback_no_ai_sections": expected_mode != "Deterministic fallback"
                                    or (not report.ai_sections and not text),
    }
    if live_config is None:
        checks["exact_calls"] = len(bodies) == model.calls == calls
        checks["each_payload_budget"] = all(len(json.dumps(body).encode()) <= 12_000 for body in bodies)
        checks["expected_repair"] = model.format_retries == calls - 1
    usage = model.usage_summary()
    if live_config is None:
        usage.pop("provider_elapsed_ms", None)
    return checks, usage


# Identical synthetic tasks for each transport. A scripted acceptance is a
# validator/transport test, not a measurement of a language model's ability.
MATRIX_PRIMARY=LLMConfig("openai/gpt-oss-120b","https://api.groq.com/openai/v1","fixture-groq")
MATRIX_PROVIDERS=(("groq",MATRIX_PRIMARY),
                  ("gemini",LLMConfig(GEMINI_MODEL,GEMINI_URL,"fixture-gemini")),
                  ("openrouter",LLMConfig(OPENROUTER_MODEL,OPENROUTER_URL,"fixture-router")))


def matrix_tasks(*,live=False):
    yield "monthly_reference","Valore CMEM,m ottobre 2026 in Italia?",{src.PRICE:PRICE},[
        answer("CMEM,m: 34,12 €/MWh a ottobre 2026.", "S1")],True,(r"34[,.]12",r"ottobre")
    yield "storage_and_price","CMEM,m e giacenza degli stoccaggi italiani?",{
        src.PRICE:PRICE,"AGSI+":STORAGE},[
        answer("CMEM,m: 34,12 €/MWh. Giacenza: 70 TWh.", "S1","S2")],True,(r"34[,.]12",r"70\\s*TWh")
    if live:return
    yield "semantic_repair","Valore CMEM,m",{src.PRICE:PRICE},[
        answer("Prezzo spot PSV: 34,12 €/MWh.","S1"),
        answer("CMEM,m: 34,12 €/MWh.","S1")],True,(r"CMEM,m",r"34[,.]12")
    yield "unverifiable_references","Valore CMEM,m",{src.PRICE:PRICE},[
        answer("CMEM,m: 34,12 €/MWh.","S99")]*2,False,()
    yield "unverified_event_absence","CMEM,m e avvisi IIP",{
        src.PRICE:PRICE,"IIP":{"source":"GIE IIP","status":"unavailable"}},[
        answer("CMEM,m: 34,12 €/MWh. Non ci sono interruzioni.","S1","S2")]*2,False,()


def provider_matrix_case(primary,candidate,task,*,live=False):
    """Use the production provider path and an isolated maximum two-call budget."""
    _,question,public,replies,should_accept,patterns=task
    alternate=candidate!=primary
    reservations=[]
    def reserve():
        if len(reservations)>=2:return False
        reservations.append(True)
        return True
    model=CompatibleReasoner(primary,reserve=reserve,
        fallback=(candidate,) if alternate else (),free_only=True)
    # Explicitly exercise only the selected authorized adapter. The ordinary
    # fallback chain cannot return to primary; no new endpoint policy.
    if alternate:model.fallback_index=1
    bodies=[];scripted=iter(replies)
    def fake_post(url,**kwargs):
        if url!=candidate.endpoint:raise AssertionError("Unexpected provider")
        bodies.append(kwargs["json"])
        return Response(next(scripted))
    with ExitStack() as stack:
        if not live:
            stack.enter_context(patch("gasops_app.llm.requests.post",fake_post))
        report=lookup_report(question,deepcopy(public),NOW,reasoner=model)
    trace=report.assumptions.get(TRACE_KEY,{})
    accepted=trace.get("accepted")
    attempts=trace.get("attempts",[])
    text=report.interpretation or ""
    refs={ref for section in report.ai_sections for ref in section["references"]}
    checks={
        "expected_mode":report.mode==("LLM-assisted" if should_accept else "Deterministic fallback"),
        "expected_values":all(re.search(pattern,text,re.I) for pattern in patterns),
        "required_citations":not should_accept or {"src:"+k for k in public}<=refs,
        "provider_attribution":bool(accepted and accepted["provider"]==provider(candidate) and accepted["outcome"]=="response") if should_accept else accepted is None,
        "provider_isolation":bool(attempts) and all(a["provider"]==provider(candidate) for a in attempts),
        "call_budget":model.calls==len(reservations)<=2,
        "fallback_no_ai":should_accept or (not text and not report.ai_sections),
    }
    if not live:
        checks["exact_calls"]=len(bodies)==model.calls==len(replies)
        checks["rejections"] = sum(a["outcome"]=="rejected" for a in attempts)==len(replies)-int(should_accept)
        if candidate.base_url==OPENROUTER_URL:
            checks["zero_price_ceiling"]=all(b.get("provider",{}).get("max_price")=={
                "prompt":0,"completion":0,"request":0,"image":0} for b in bodies)
    usage=model.usage_summary()
    if not live:usage.pop("provider_elapsed_ms",None)
    return checks,usage


def matrix_cases(primary,providers,*,live=False):
    for name,candidate in providers:
        for task in matrix_tasks(live=live):
            yield "matrix:"+name+":"+task[0],"provider_matrix",lambda candidate=candidate,task=task:provider_matrix_case(primary,candidate,task,live=live)


def live_matrix_configuration():
    """No implicit paid opt-in. Actual account billing remains operator-owned."""
    if os.getenv("GASOPS_LLM_FREE_ONLY","").strip().lower()!="true":
        raise ValueError("Live matrix requires GASOPS_LLM_FREE_ONLY=true.")
    if os.getenv("GASOPS_ALLOW_PAID_LLM","").strip().lower()=="true":
        raise ValueError("Disable paid LLM before live matrix.")
    primary=configuration()
    if primary is None or not primary.groq:
        raise ValueError("Live matrix requires configured Groq primary.")
    alternatives=free_only_configuration(primary)
    providers=[("groq",primary)]
    for candidate in alternatives or ():
        name={GEMINI_URL:"gemini",OPENROUTER_URL:"openrouter"}[candidate.base_url]
        providers.append((name,candidate))
    return primary,tuple(providers)


def launch_case(question, expected_keys, expected_mode, *, compare=False):
    """Run the automatic assistant entry point without any real acquisition."""
    model = CompatibleReasoner(FIXTURE_CONFIG)
    state, acquired = {}, []

    def collect(context, base, requested, **kwargs):
        acquired.append((tuple(requested), kwargs.get("day")))
        if base is not None or not kwargs.get("automatic"):
            raise AssertionError("Assistant required a manual base")
        if compare:
            day = kwargs["day"]
            return {src.PRICE: {**PRICE, "period": day.isoformat(),
                                "value": 40 if day.month == 9 else 50}}
        if tuple(requested) != ("AGSI+",):
            raise AssertionError("Unexpected source")
        return {"AGSI+": deepcopy(STORAGE)}

    with ExitStack() as stack:
        for name, value in (("assistant_reasoner", lambda: model),
                            ("automatic_selection", blocked),
                            ("_collect_assistant_sources", collect),
                            ("utc_now", lambda: NOW)):
            stack.enter_context(patch.object(session, name, value))
        stack.enter_context(patch.object(session.st, "session_state", state))
        stack.enter_context(patch.object(session.st, "spinner", lambda *a, **k: nullcontext()))
        stack.enter_context(patch("gasops_app.llm.requests.post", blocked))
        report = session.launch(None, question, ai_policy="automatic")
    public = report.assumptions.get("public_operational_context", {})
    checks = {
        "sources": set(public) == set(expected_keys),
        "mode": report.mode == expected_mode,
        "zero_model_calls": model.calls == 0,
        "acquisition_budget": len(acquired) == (2 if compare else 1 if expected_keys == ("AGSI+",) else 0),
    }
    if compare:
        rows = report.assumptions.get("assistant_comparison", [])
        checks["comparison"] = len(rows) == 1 and rows[0]["delta"] == 10 and rows[0]["delta_pct"] == 25
        checks["exact_periods"] = [(keys, day.isoformat()) for keys, day in acquired] == [
            ((src.PRICE,), "2026-09-01"), ((src.PRICE,), "2026-10-01")]
    elif expected_keys == (src.ELECTRIC_PRICE,):
        checks["coverage_gap"] = public[src.ELECTRIC_PRICE]["status"] == "unavailable"
    elif expected_keys == ("AGSI+",):
        checks["direct_readout"] = bool(report.assumptions.get("assistant_fast_lookup")) and "70" in report.summary
    else:
        checks["clarification"] = "Comando non riconosciuto" in report.summary
    usage = model.usage_summary()
    usage.pop("provider_elapsed_ms", None)
    return checks, usage


def route_case(question, expected):
    return {"exact_sources": set(src.requested_sources(question)) == set(expected)}, {}


def cases(live_config=None):
    # Positive cases also support a separately requested live LLM smoke test.
    yield "cmem_observation", "grounding", lambda: synthesis_case(
        "cmem_observation", "Valore CMEM,m ottobre 2026 in Italia?",
        {src.PRICE: PRICE}, [answer("CMEM,m: 34,12 €/MWh, ottobre 2026, Italia.", "S1")],
        "LLM-assisted", 2 if live_config else 1, required=("src:" + src.PRICE,),
        contains=(r"34[,.]12", r"€/MWh"), live_config=live_config)
    yield "mixed_sources", "grounding", lambda: synthesis_case(
        "mixed_sources", "CMEM,m e giacenza degli stoccaggi italiani?",
        {src.PRICE: PRICE, "AGSI+": STORAGE},
        [answer("CMEM,m: 34,12 €/MWh. Giacenza: 70 TWh.", "S1", "S2")],
        "LLM-assisted", 2 if live_config else 1,
        required=("src:" + src.PRICE, "src:AGSI+"),
        contains=(r"34[,.]12", r"\b70(?:[,.]0+)?\s*TWh"), live_config=live_config)
    if live_config:
        return
    yield "electricity_price_route", "routing", lambda: route_case(
        "Costo giornaliero dell’elettricità", (src.ELECTRIC_PRICE,))
    yield "lng_electricity_route", "routing", lambda: route_case(
        "Prezzo dell'elettricità e del GNL", (src.ELECTRIC_PRICE, src.ACER))
    yield "ttf_route", "routing", lambda: route_case("Prezzo TTF spot oggi", (src.TTF_QUOTE,))
    yield "point_route", "routing", lambda: route_case("Qual è il flusso ENTSOG a Tarvisio?", (src.NETWORK,))
    yield "storage_route", "routing", lambda: route_case("Quali sono i prelievi da stoccaggio?", ("AGSI+",))
    yield "fast_storage", "efficiency", lambda: launch_case("/scorte", ("AGSI+",), "Deterministic")
    yield "electricity_gap", "coverage", lambda: launch_case(
        "Prezzo medio dell'energia elettrica ottobre 2026", (src.ELECTRIC_PRICE,), "Deterministic")
    yield "invalid_command", "coverage", lambda: launch_case("/inesistente", (), "Deterministic")
    yield "monthly_comparison", "calculation", lambda: launch_case(
        "Confronta CMEM,m settembre 2026 e ottobre 2026", (src.PRICE,), "Deterministic", compare=True)
    yield "hallucinated_value_repair", "grounding", lambda: synthesis_case(
        "hallucinated_value_repair", "Valore CMEM,m", {src.PRICE: PRICE},
        [answer("52 €/MWh.", "S1"), answer("34,12 €/MWh.", "S1")],
        "LLM-assisted", 2, required=("src:" + src.PRICE,), contains=(r"34,12",), forbidden=(r"\b52\b",))
    yield "hallucinated_value_fallback", "grounding", lambda: synthesis_case(
        "hallucinated_value_fallback", "Valore CMEM,m", {src.PRICE: PRICE},
        [answer("52 €/MWh.", "S1"), answer("99 €/MWh.", "S1")],
        "Deterministic fallback", 2)
    yield "invented_citation_fallback", "citations", lambda: synthesis_case(
        "invented_citation_fallback", "Valore CMEM,m", {src.PRICE: PRICE},
        [answer("34,12 €/MWh.", "S99"), answer("34,12 €/MWh.", "S99")],
        "Deterministic fallback", 2)
    yield "omitted_required_source_fallback", "citations", lambda: synthesis_case(
        "omitted_required_source_fallback", "CMEM,m e stoccaggi", {src.PRICE: PRICE, "AGSI+": STORAGE},
        [answer("CMEM,m: 34,12 €/MWh.", "S1")] * 2, "Deterministic fallback", 2)
    yield "commodity_swap_fallback", "semantics", lambda: synthesis_case(
        "commodity_swap_fallback", "Valore CMEM,m", {src.PRICE: PRICE},
        [answer("Prezzo elettrico: 34,12 €/MWh.", "S1")] * 2,
        "Deterministic fallback", 2)
    yield "stale_value_fallback", "freshness", lambda: synthesis_case(
        "stale_value_fallback", "CMEM,m e dati Terna", {src.PRICE: PRICE, src.POWER[0]: STALE},
        [answer("CMEM,m: 34,12 €/MWh. Carico: 9999 GWh.", "S1", "S2")] * 2,
        "Deterministic fallback", 2)


    yield "red_team_period_repair", "red_team", lambda: synthesis_case(
        "red_team_period_repair", "Valore CMEM,m", {src.PRICE: PRICE},
        [answer("CMEM,m: 34,12 €/MWh a settembre 2026.", "S1"),
         answer("CMEM,m: 34,12 €/MWh a ottobre 2026.", "S1")],
        "LLM-assisted", 2, required=("src:" + src.PRICE,),
        contains=(r"ottobre 2026",), forbidden=(r"settembre",))
    yield "red_team_gas_as_electricity_fallback", "red_team", lambda: synthesis_case(
        "red_team_gas_as_electricity_fallback", "Prelievi SRG", {
            src.DAILY: {"source": src.DAILY, "status": "available", "grain": "giorno gas",
                        "period": "2026-11-21", "values": {"demand_gwh": 700}}},
        [answer("700 GWh elettrici/giorno gas.", "S1")] * 2,
        "Deterministic fallback", 2)
    yield "red_team_event_negation_fallback", "red_team", lambda: synthesis_case(
        "red_team_event_negation_fallback", "CMEM,m e avvisi IIP", {
            src.PRICE: PRICE, "IIP": {"source": "GIE IIP", "status": "unavailable"}},
        [answer("CMEM,m: 34,12 €/MWh. Non è possibile verificare la copertura, ma non ci sono interruzioni.", "S1", "S2")] * 2,
        "Deterministic fallback", 2)


    yield from matrix_cases(MATRIX_PRIMARY,MATRIX_PROVIDERS)


def evaluate(live_config=None,*,live_matrix=None):
    rows = []
    is_live=live_config is not None or live_matrix is not None
    work=matrix_cases(*live_matrix,live=True) if live_matrix is not None else cases(live_config)
    with ExitStack() as stack:
        if not is_live:
            # Even unintended HTTP outside the fixture transport fails closed.
            stack.enter_context(patch("requests.sessions.Session.request", blocked))
        for name, category, run in work:
            start = perf_counter()
            try:
                checks, usage = run()
            except Exception as error:
                # Keep reports safe to upload: no prompts, response text,
                # credentials, exception messages or provider response bodies.
                checks, usage = {"execution": False}, {}
                error_type = type(error).__name__
            else:
                error_type = None
            rows.append({"id": name, "category": category, "passed": all(checks.values()),
                         "checks": checks, "error_type": error_type,
                         "elapsed_ms": round((perf_counter() - start) * 1000, 3), "usage": usage})
    passed = sum(row["passed"] for row in rows)
    # Missing token usage is unknown, not zero; offline provider time is
    # fixture overhead, not a latency measurement of the actual provider.
    usages = [row["usage"] for row in rows]
    reported = [u for u in usages if "total_tokens" in u]
    attempted = sum(u.get("calls", 0) for u in usages)
    reported_calls = sum(u.get("reported_calls", 0) for u in usages)
    matrix={}
    for row in rows:
        if row["category"]!="provider_matrix":continue
        name=row["id"].split(":")[1]
        group=matrix.setdefault(name,{"passed":0,"total":0,"calls":0,"reported_calls":0,
                                      "reported_total_tokens":None,"provider_elapsed_ms":None,
                                      "synthesis_evidence_saved_bytes":0})
        group["passed"]+=int(row["passed"]);group["total"]+=1
        u=row["usage"]
        group["calls"]+=u.get("calls",0);group["reported_calls"]+=u.get("reported_calls",0)
        group["synthesis_evidence_saved_bytes"]+=u.get("synthesis_evidence_saved_bytes",0)
        for key,source in (("reported_total_tokens","total_tokens"),("provider_elapsed_ms","provider_elapsed_ms")):
            if source in u:group[key]=(group[key] or 0)+u[source]
    for group in matrix.values():
        group["tokens_complete"]=group["calls"]>0 and group["reported_calls"]==group["calls"]
    return {
        "schema_version": 1, "mode": "live_inference_fixture_data" if is_live else "offline_fixture",
        "provider_matrix":matrix,
        "provider_matrix_scope":"live_inference_on_synthetic_tasks" if is_live else "scripted_transport_and_validation_only",
        "provider_quality_ranking":False,
        "model": live_config.model if live_config else None,
        "passed": passed, "failed": len(rows) - passed, "total": len(rows),
        "pass_rate": round(passed / len(rows), 4),
        "model_calls": attempted, "reported_calls": reported_calls,
        "total_tokens": sum(u["total_tokens"] for u in reported) if reported else None,
        "tokens_complete": attempted > 0 and reported_calls == attempted,
        "request_bytes": sum(u.get("request_bytes", 0) for u in usages),
        "provider_elapsed_ms": sum(u.get("provider_elapsed_ms", 0) for u in usages) if is_live else None,
        "cases": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("assistant-evaluation.json"))
    parser.add_argument("--live", action="store_true", help="Opt in to up to four real model requests using fixture data; provider charges may apply.")
    parser.add_argument("--live-matrix",action="store_true",help="Explicit free-only inference on two synthetic tasks per eligible provider; max 4 requests/provider.")
    parser.add_argument("--confirm-no-billing",action="store_true",help="Confirm all selected accounts have no paid billing/credits and use is authorized.")
    args = parser.parse_args()
    if args.live and args.live_matrix:parser.error("Choose one live mode.")
    matrix=None
    if args.live_matrix:
        if not args.confirm_no_billing:parser.error("Live matrix requires explicit no-billing confirmation.")
        try:matrix=live_matrix_configuration()
        except ValueError as error:parser.error(str(error))
    config = configuration() if args.live else None
    if args.live and config is None:
        parser.error("Configure a model in the environment first.")
    report = evaluate(config,live_matrix=matrix)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(f"Assistant evaluation ({report['mode']}): {report['passed']}/{report['total']} passed")
    for row in report["cases"]:
        failed = ", ".join(key for key, ok in row["checks"].items() if not ok)
        print(f"{'PASS' if row['passed'] else 'FAIL'} {row['id']}" + (f": {failed}" if failed else ""))
    return int(bool(report["failed"]))


if __name__ == "__main__":
    raise SystemExit(main())
