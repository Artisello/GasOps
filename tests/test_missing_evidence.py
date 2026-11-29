from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
import json

from gasops_app.early_warning import screen
from gasops_app.gas_calendar import closed_gas_day
from gasops_app.system_status import Measure, Coverage
from gasops_app.operational_priorities import build
from gasops_app.missing_evidence import build as evidence

NOW=datetime(2026,11,29,12,tzinfo=timezone.utc)
DAY=closed_gas_day(NOW)


def fixture(**kw):
    d=dict(gas_day=DAY,attention=(),balance_diagnostics={},event_monitoring={},
           early_warning={},programmed_actual={},revision_reconciliation={})
    d.update(kw)
    return SimpleNamespace(**d)


def test_current_qualified_but_missing_baseline_is_visible_not_alert():
    m=Measure(Decimal(100),"GWh/d",DAY,"ENTSOG:SRG:sectors","fixture",
              retrieved_at=NOW-timedelta(hours=1),scope="SRG",status="observed",
              freshness="fresh",coverage=Coverage(1,1))
    row=next(r for r in screen(DAY,NOW,{"demand":m},{},{})["rows"] if r["id"]=="demand")
    assert row["value"]=="100" and row["state"]=="unknown"
    plain=build(fixture(),NOW)
    result=build(fixture(early_warning={"rows":[row]}),NOW)
    assert result["rows"]==plain["rows"]
    data=result["missing_evidence"]
    assert data["unknown_comparisons"]==data["actionable_comparisons"]==1
    group=data["rows"][0]
    assert group["source_id"]=="ENTSOG:SRG:sectors" and group["family"]=="missing"
    assert group["items"][0]["period"]==str(DAY-timedelta(days=1))
    assert group["items"][0]["role"]=="baseline"


def test_many_unknown_comparisons_group_without_flooding_primary_queue():
    programs=[dict(state="unknown",reason="copia_mancante",point_direction=f"p{i}",
                   basis=basis,label=f"Point {i}",direction="entry")
              for i in range(16) for basis in ("Nomination","Renomination")]
    revisions=[dict(state="unknown",reason="copia_mancante",point_direction=f"p{i}",
                    indicator="Physical Flow",label=f"Point {i}",direction="entry")
               for i in range(16)]
    r=build(fixture(programmed_actual={"rows":programs+[programs[0]]},
                    revision_reconciliation={"rows":revisions}),NOW)
    assert r["rows"]==build(fixture(),NOW)["rows"]
    d=r["missing_evidence"]
    assert d["unknown_comparisons"]==48 and d["actionable_groups"]==1
    assert d["rows"][0]["comparison_count"]==48 and d["actionable_items"]==48
    assert json.dumps(r,allow_nan=False)


def test_nonrecoverable_and_unclassified_reasons_are_not_refresh_tasks():
    programs=[dict(state="unknown",reason=reason,point_direction=f"p{i}",basis="Nomination")
              for i,reason in enumerate(("programma_nullo","giorno_non_concluso","future_code"))]
    revisions=[dict(state="unknown",reason="seconda_edizione_mancante",
                    point_direction="p",indicator="Physical Flow")]
    d=evidence(fixture(programmed_actual={"rows":programs},revision_reconciliation={"rows":revisions}))
    assert d["unknown_comparisons"]==4 and not d["rows"]
    assert d["deferred_reasons"]=={"giorno_non_concluso":1,"programma_nullo":1,"seconda_edizione_mancante":1}
    assert d["unclassified_reasons"]=={"future_code":1}


def test_group_counts_distinguish_seven_missing_periods_from_one_comparison():
    issues=[dict(period=str(DAY-timedelta(days=i)),reason="misura_mancante") for i in range(1,8)]
    row=dict(state="unknown",id="withdrawal",label="Erogazione",reason="comparatore_non_qualificato",
             current={"source_id":"GIE:AGSI+:IT"},baseline_issues=issues)
    d=evidence(fixture(early_warning={"rows":[row,row]}))
    assert d["unknown_comparisons"]==d["actionable_comparisons"]==1
    assert d["actionable_items"]==7 and d["rows"][0]["count"]==7
    assert d["rows"][0]["comparison_count"]==1


def test_cutoff_gap_requires_archive_not_current_refresh():
    p=dict(state="unknown",reason="programma_aggiornato_dopo_cutoff",point_direction="p",
           basis="Nomination",label="Point")
    d=evidence(fixture(programmed_actual={"rows":[p]}))
    assert d["rows"][0]["family"]=="archive"
    assert "precedente al cutoff" in d["rows"][0]["next_check"]
    assert "non ricostruisce il passato" in d["rows"][0]["next_check"]
