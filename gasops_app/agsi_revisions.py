"""AGSI+ national gross/net revision diagnostics. No substitution of values."""
from datetime import timedelta
from .agsi_flow_audit import audit_window
from .freshness import timestamp
from .gas_calendar import closed_gas_day,gas_day_bounds

RETRY=timedelta(hours=6)
MAX_EXTRA=2
DAYS=14
UNRESOLVED={"discrepancy","precision_conflict","net_missing","gross_missing"}
# Missing measures belong to normal coverage/publication recovery, not
# arithmetic revision recovery. Keep them visible in the diagnostic journal.
TARGETED={"discrepancy","precision_conflict"}


def record(saved,result,days,now):
    if result.get("failed") or result.get("no_observation") or result.get("scope")!="IT":
        return
    journal=saved.setdefault("agsi_flow_revisions",{})
    for row in audit_window(result,days,now)["rows"]:
        day=row["gas_day"]
        at=timestamp(row.get("retrieved_at"))
        from datetime import date
        if at is None or at<gas_day_bounds(date.fromisoformat(day))[1] or at>now:
            continue
        editions=journal.setdefault(day,[])
        entry={k:row.get(k) for k in ("retrieved_at","publication_status","withdrawal_gwh_d",
                    "injection_gwh_d","net_withdrawal_gwh_d","residual_gwh_d","consistency","precision_basis")}
        if editions:
            prior=timestamp(editions[-1]["retrieved_at"])
            if prior is not None and at<prior:continue
            if at==prior:
                if entry!=editions[-1]:
                    editions[-1]={**editions[-1],"consistency":"conflicting_records"}
                continue
        editions.append(entry)
        journal[day]=editions[-2:]
    for day in sorted(journal)[:-DAYS]:del journal[day]


def due(saved,now,first,last):
    closed=closed_gas_day(now)
    candidates=[]
    for day,editions in saved.get("agsi_flow_revisions",{}).items():
        from datetime import date
        d=date.fromisoformat(day)
        if not max(first,closed-timedelta(days=DAYS-1))<=d<=min(last,closed) or not editions:continue
        if editions[-1]["consistency"] not in TARGETED:continue
        attempt=saved.get("attempts",{}).get("agsi",{}).get(day)
        if attempt and not attempt[1]:continue  # Ordinary failure recovery owns this day.
        if attempt and len(attempt)>=3 and not attempt[2] and d==closed:
            from .publication_refresh import gie_publication_check
            if now<gie_publication_check(d):continue
        at=timestamp(attempt[0]) if attempt else timestamp(editions[-1]["retrieved_at"])
        if at is not None and now-at>=RETRY:candidates.append((at,d))
    return tuple(d for _,d in sorted(candidates)[:MAX_EXTRA])


def review(saved):
    rows=[]
    for day,editions in sorted(saved.get("agsi_flow_revisions",{}).items()):
        if not editions:continue
        old=editions[0] if len(editions)>1 else None
        new=editions[-1]
        state="unverified"
        if old is not None:
            if old["consistency"] in UNRESOLVED and new["consistency"]=="consistent":
                state="revision_consistent" if new["publication_status"]=="C" else "revision_review"
            elif new["consistency"] in UNRESOLVED:state="still_unresolved"
            else:state="review"
        rows.append({"gas_day":day,"previous":old,"latest":new,"revision_state":state})
    return {"rows":rows,"tolerance_changed":False,"cross_source_equivalence_verified":False,
            "limitation":"Coerenza interna delle pubblicazioni AGSI+, non riconciliazione fisica o indipendente."}
