"""AGSI gross/net flow audit, separate from publication and freshness.

GIE v007 section 2.3 defines netWithdrawal = withdrawal - injection.
The existing 0.03 GWh/d review tolerance is retained, not calibrated.
No missing value is reconstructed and no sign convention is inferred.
"""
from decimal import Decimal, localcontext
import math

TOLERANCE=Decimal("0.03")
FIELDS=("withdrawal_gwh_d","injection_gwh_d","net_withdrawal_gwh_d")


def _decimal(value):
    if value is None or isinstance(value,bool):return None
    try:
        v=Decimal(str(value))
        if not v.is_finite() or not math.isfinite(float(v)):return None
        return v
    except (ValueError,TypeError,ArithmeticError):
        return None


def _json_number(value):
    if value is None:return None
    result=float(value)
    return result if math.isfinite(result) else None


def audit(row):
    """Normalized published numbers only. Decimal avoids float boundary errors."""
    w,i,n=(_decimal(row.get(k)) for k in FIELDS)
    if w is not None and w<0:w=None
    if i is not None and i<0:i=None
    if row.get("status")=="N":w=i=n=None
    with localcontext() as ctx:
        # Cover the full exponent span of finite normalized float inputs.
        ctx.prec=700
        computed=w-i if w is not None and i is not None else None
        residual=computed-n if computed is not None and n is not None else None
        reverse=(computed+n) if residual is not None else None
        if row.get("status")=="N":state="no_data"
        elif computed is None:state="gross_missing"
        elif n is None:state="net_missing"
        elif abs(residual)<=TOLERANCE:state="consistent"
        else:state="discrepancy"
        return {"withdrawal_gwh_d":_json_number(w),"injection_gwh_d":_json_number(i),
                "net_withdrawal_gwh_d":_json_number(n),
                "calculated_net_gwh_d":_json_number(computed),
                "residual_gwh_d":_json_number(residual),
                "absolute_residual_gwh_d":_json_number(abs(residual)) if residual is not None else None,
                "tolerance_gwh_d":float(TOLERANCE),
                "consistency":state,
                "opposite_sign_matches":bool(state=="discrepancy" and abs(reverse)<=TOLERANCE)}


def audit_window(result,expected,now):
    """One bounded row per expected date; never mix editions or aggregate scopes."""
    from .freshness import timestamp
    from collections import Counter
    expected=tuple(sorted(set(expected)))[-14:]
    result=result or {}
    frame=result.get("frame") if result.get("scope")=="IT" else None
    groups={}
    if frame is not None and "gas_day" in frame:
        groups={day:group.to_dict("records") for day,group in frame.loc[frame.gas_day.isin(expected)].groupby("gas_day")}
    rows=[]
    for day in expected:
        at=timestamp(result.get("acquired_by_day",{}).get(day,result.get("acquired")))
        items=groups.get(day,[])
        entry={"gas_day":day.isoformat(),"retrieved_at":None,"publication_status":None}
        if not items:
            entry["consistency"]="not_received"
        elif at is None or at>now:
            entry["consistency"]="invalid_vintage"
        else:
            entry["retrieved_at"]=at.isoformat()
            candidates=[]
            for item in items:
                status=item.get("status")
                status=status if isinstance(status,str) and status in ("C","E","N") else None
                candidates.append({"publication_status":status,**audit(item)})
            if any(item!=candidates[0] for item in candidates[1:]):
                entry["consistency"]="conflicting_records"
            else:
                entry.update(candidates[0])
        rows.append(entry)
    counts=Counter(row["consistency"] for row in rows)
    return {"scope":"IT","unit":"GWh/d","tolerance_gwh_d":float(TOLERANCE),
            "expected":len(expected),"checked":counts["consistent"]+counts["discrepancy"],
            "counts":dict(sorted(counts.items())),
            "opposite_sign_candidates":sum(row.get("opposite_sign_matches",False) for row in rows),
            "rows":rows}
