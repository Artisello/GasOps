"""Run typed tools, publish execution status and validate their shared results."""

from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
import logging
from typing import Protocol

from pydantic import BaseModel, ConfigDict

from .models import AGENT_LABELS, Agent, Finding, Result, Run, utc_now

LOGGER = logging.getLogger(__name__)


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


@dataclass(frozen=True)
class Tool:
    description: str
    arguments: type[Arguments]
    invoke: Callable[[Arguments], Result]


@dataclass(frozen=True)
class Call:
    agent: Agent
    arguments: Arguments


class ModelUnavailable(RuntimeError):
    """Controlled, credential-free provider message."""


class Reasoner(Protocol):
    label: str

    def route(self, run: Run, tools: Mapping[Agent, Tool]) -> list[Call]: ...

    def review(self, run: Run, tools: Mapping[Agent, Tool]) -> list[Call]: ...

    def summarize(self, run: Run) -> tuple[str | None, list[Agent]]: ...


def _execute_batch(
    run: Run,
    calls: list[Call],
    tools: Mapping[Agent, Tool],
    notify: Callable[[Run], None],
) -> None:
    if not calls:
        return
    for call in calls:
        run.steps[call.agent].status = "queued"
    notify(run)
    with ThreadPoolExecutor(max_workers=min(6, len(calls))) as executor:
        pending = {}
        for call in calls:
            step = run.steps[call.agent]
            step.status = "running"
            step.started_at = utc_now()
            step.finished_at = None
            pending[executor.submit(tools[call.agent].invoke, call.arguments)] = call.agent
        notify(run)
        for future in as_completed(pending):
            agent = pending[future]
            try:
                result = future.result()
                if result.agent != agent:
                    raise ValueError("Agent identifier mismatch")
            except Exception:
                LOGGER.exception("GasOps tool failed for %s", agent)
                result = Result(
                    agent=agent, status="failed",
                    summary="Esecuzione non riuscita. I dettagli sono nel registro locale dell’app.",
                    findings=[Finding(
                        id=f"execution-{agent}", title=f"Errore nell’agente {AGENT_LABELS[agent]}",
                        severity="high", detail="Lo strumento non ha restituito risultati validi.",
                        category="Esecuzione",
                    )],
                )
            run.results[agent] = result
            run.steps[agent].status = result.status
            run.steps[agent].finished_at = utc_now()
            notify(run)


def _fallback(run: Run, stage: str, error: Exception) -> None:
    LOGGER.warning("Model %s failed (%s)", stage, type(error).__name__)
    run.mode = "Deterministic fallback"
    detail = " "+str(error) if isinstance(error,ModelUnavailable) else ""
    run.warnings.append(f"Sintesi AI non utilizzabile.{detail} Il rapporto usa i risultati validati." if stage=="sintesi" else
                        f"Modello non disponibile nella fase di {stage}.{detail} Il rapporto usa i risultati validati.")


TRACE_KEY="supervisor_decisions_v1"
DEPENDENT_AGENTS=frozenset((Agent.MARKET,Agent.FORECAST,Agent.SCENARIO))


def _quality_blocker(run):
    result=run.results.get(Agent.QUALITY)
    if result is None:return "quality_missing"
    if result.status not in ("completed","review"):return "quality_unavailable"
    if result.values.get("usable_demand_periods")==0:return "no_usable_demand"
    return None


def _gated_batch(run: Run, calls: dict[Agent, Call], tools: Mapping[Agent, Tool],
                 notify: Callable[[Run], None]) -> None:
    calls=dict(calls)
    if DEPENDENT_AGENTS.intersection(calls):
        if Agent.QUALITY not in run.results and Agent.QUALITY in tools:
            quality=calls.pop(Agent.QUALITY,Call(Agent.QUALITY,Arguments()))
            _execute_batch(run,[quality],tools,notify)
        blocker=_quality_blocker(run)
        if blocker:
            for agent in Agent:
                if agent not in DEPENDENT_AGENTS or agent not in calls:continue
                calls.pop(agent)
                run.results[agent]=Result(agent=agent,status="skipped",
                    summary="Calcolo non eseguito: controllo qualità non disponibile o serie senza osservazioni utilizzabili.")
                step=run.steps[agent]
                step.status="skipped"
                step.finished_at=utc_now()
                run.assumptions[TRACE_KEY]["blocked_agents"][agent.value]=blocker
            notify(run)
    _execute_batch(run,list(calls.values()),tools,notify)


def execute(
    run: Run,
    tools: Mapping[Agent, Tool],
    defaults: list[Call],
    required: set[Agent],
    validate: Callable[[Run], list[Finding]],
    notify: Callable[[Run], None],
    reasoner: Reasoner | None = None,
    *, planned_only: bool = False,
) -> Run:
    """Run the quality gate, bounded batches and a deterministic validation pass."""
    calls = {call.agent: call for call in defaults}
    summary_only = bool(reasoner and (planned_only or (getattr(reasoner,"summary_only_full",False) and required==set(tools))))
    trace={"routing":"local_plan" if not reasoner or summary_only else "model_plan",
           "planned_agents":[a.value for a in Agent if a in calls],
           "selected_agents":[],"review_agents":[],"blocked_agents":{},
           "validation":"pending","synthesis":"not_requested" if reasoner is None else "pending"}
    run.assumptions[TRACE_KEY]=trace
    if reasoner:
        run.mode, run.model = "LLM-assisted", reasoner.label
    if reasoner and not summary_only:
        try:
            proposed = {call.agent: call for call in reasoner.route(run, tools)}
            if not proposed:
                raise ValueError("No analytical tool was selected")
            calls = {**proposed, **{key: call for key, call in calls.items() if key in required}}
        except Exception as error:
            trace["routing"]="local_fallback"
            _fallback(run, "selezione degli strumenti", error)

    trace["selected_agents"]=[a.value for a in Agent if a in calls]
    _gated_batch(run, calls, tools, notify)

    if reasoner and run.mode == "LLM-assisted" and not summary_only:
        try:
            followups = {
                call.agent: call for call in reasoner.review(run, tools)
                if call.agent not in run.results
            }
            trace["review_agents"]=[a.value for a in Agent if a in followups]
            _gated_batch(run, followups, tools, notify)
        except Exception as error:
            _fallback(run, "verifica degli strumenti", error)

    findings = [finding for result in run.results.values() for finding in result.findings]
    try:
        independent=list(validate(run))
        findings.extend(independent)
        run.validated_at=utc_now()
        trace["validation"]="conflict" if any(f.severity=="high" for f in independent) else "completed"
    except Exception as error:
        LOGGER.warning("Independent validation failed (%s)",type(error).__name__)
        run.validated_at=None
        trace["validation"]="failed"
        findings.append(Finding(id="independent-validation-failed",title="Validazione indipendente non conclusa",
                                severity="high",detail="Impossibile completare i controlli incrociati. Verificare i risultati prima dell’utilizzo.",
                                category="Validazione indipendente"))
    run.findings = list({finding.id: finding for finding in findings}.values())
    if trace["validation"] in ("conflict","failed"):
        run.warnings.append("Controlli indipendenti non superati: risultati locali da verificare. Sintesi AI non pubblicata.")
        if reasoner:
            run.mode="Deterministic fallback"
            trace["synthesis"]="blocked_validation"
    elif trace["blocked_agents"]:
        run.warnings.append("Alcuni agenti non sono stati eseguiti: base dati non utilizzabile o controllo qualità non concluso.")
    summary = [run.results[agent].summary for agent in Agent if agent in run.results]
    review_count = sum(finding.severity in {"high", "medium"} for finding in run.findings)
    if review_count:
        summary.append(f"Revisione richiesta per {review_count} rilievi.")
    if summary:
        run.summary = " ".join(summary)

    if reasoner and run.mode == "LLM-assisted":
        # No model request for a run consisting solely of failed/skipped
        # tools. Public-only lookup reports can still use usable evidence.
        from .assistant_sources import useful_source
        public=run.assumptions.get("public_operational_context") or {}
        usable=any(r.status in ("completed","review") and r.evidence for r in run.results.values())
        if not usable and not any(useful_source(item) for item in public.values()):
            # Custom Reasoner implementations may produce grounded summaries
            # from completed tool outputs without citations; retain that
            # protocol, but never summarize an exclusively blocked run.
            usable=any(r.status in ("completed","review") for r in run.results.values())
            if not usable:
                run.mode="Deterministic fallback"
                trace["synthesis"]="blocked_no_evidence"
                run.warnings.append("Sintesi AI non eseguita: nessun risultato analitico o dato pubblico utilizzabile.")
    if reasoner and run.mode == "LLM-assisted":
        try:
            narrative, references = reasoner.summarize(run)
            public=run.assumptions.get("public_operational_context") or {}
            source_refs=[ref for section in run.ai_sections for ref in section.get("references",[])
                         if isinstance(ref,str) and ref.startswith("src:") and ref[4:] in public]
            if not isinstance(narrative,str) or not narrative.strip() or not (references or source_refs):
                raise ValueError("No grounded AI answer")
            run.interpretation, run.interpretation_sources = narrative, references
            run.model=reasoner.label
            trace["synthesis"]="accepted"
        except Exception as error:
            run.ai_sections=[]
            trace["synthesis"]="rejected"
            _fallback(run, "sintesi", error)
    if trace["synthesis"]=="pending":trace["synthesis"]="not_attempted"
    trace["agent_statuses"]={a.value:run.steps[a].status for a in Agent}
    trace["executed_agents"]=[a.value for a in Agent if run.steps[a].started_at is not None]

    if reasoner and callable(getattr(reasoner,"usage_summary",None)):
        run.ai_usage=reasoner.usage_summary()
    if reasoner:
        from .ai_attribution import record_run
        record_run(run,reasoner)
    run.finished_at = utc_now()
    notify(run)
    return run
