"""AGSI gross/net flow audit, separate from publication and freshness.

GIE v013 (2025-03-06) section 2.3.1 defines netWithdrawal = withdrawal - injection.
The documented 0.01 GWh/d resolution implies a 0.015 GWh/d bound
conditional on independently rounding the three final quantities to nearest.
GIE does not document that aggregation or rounding algorithm here.
No missing value is reconstructed and no sign convention is inferred.
"""
from decimal import Decimal, localcontext
import math
import json

RESOLUTION=Decimal("0.01")
TOLERANCE=3*RESOLUTION/2
LEGACY_TOLERANCE=Decimal("0.03")
MIXED_GROSS_STEP=Decimal("0.1")
MIXED_BOUND=(2*MIXED_GROSS_STEP+RESOLUTION)/2
FIELDS=("withdrawal_gwh_d","injection_gwh_d","net_withdrawal_gwh_d")
MANUAL_URL="https://www.gie.eu/transparency-platform/GIE_API_documentation_v013.pdf"
SOURCE_FIELDS=("withdrawal","injection","netWithdrawal")
MAX_CHILDREN=128


def _decimal(value):
    if value is None or isinstance(value,bool):return None
    try:
        text=str(value).strip()
        if "," in text and "." not in text and text.count(",")==1:
            text=text.replace(",",".")
        v=Decimal(text)
        if not v.is_finite() or not math.isfinite(float(v)):return None
        return v
    except (ValueError,TypeError,ArithmeticError):
        return None


def _json_number(value):
    if value is None:return None
    result=float(value)
    return result if math.isfinite(result) else None


def source_decimal(value):
    """Canonical source decimal, preserving precision without binary float conversion."""
    v=_decimal(value)
    return str(v) if v is not None else None


def audit(row):
    """Prefer original source decimals; legacy normalized rows remain auditable."""
    values=[];original=True;invalid=False
    for k in FIELDS:
        normalized=_decimal(row.get(k))
        raw=row.get(k+"_published_decimal")
        exact=_decimal(raw)
        if exact is None:
            original=False
            values.append(normalized)
        elif normalized is None or float(exact)!=float(normalized):
            invalid=True
            values.append(None)
        else:
            values.append(exact)
    w,i,n=values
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
        elif invalid:state="precision_conflict"
        elif computed is None:state="gross_missing"
        elif n is None:state="net_missing"
        elif abs(residual)<=TOLERANCE:state="consistent"
        else:state="discrepancy"
        # This is a conditional explanation, never a qualification rule.
        mixed="not_assessed"
        if original and not invalid and residual is not None:
            if w%MIXED_GROSS_STEP or n%MIXED_GROSS_STEP or i%RESOLUTION:
                mixed="off_hypothesized_grid"
            else:
                mixed="compatible" if abs(residual)<=MIXED_BOUND else "outside_bound"
        return {"withdrawal_gwh_d":_json_number(w),"injection_gwh_d":_json_number(i),
                "net_withdrawal_gwh_d":_json_number(n),
                "calculated_net_gwh_d":_json_number(computed),
                "residual_gwh_d":_json_number(residual),
                "residual_decimal_gwh_d":str(residual.normalize()) if residual is not None and not invalid else None,
                "mixed_grid_assessment":mixed,
                "mixed_grid_conditional_bound_gwh_d":float(MIXED_BOUND),
                "absolute_residual_gwh_d":_json_number(abs(residual)) if residual is not None else None,
                "tolerance_gwh_d":float(TOLERANCE),
                "documented_resolution_gwh_d":float(RESOLUTION),
                "legacy_tolerance_gwh_d":float(LEGACY_TOLERANCE),
                "within_legacy_tolerance":bool(abs(residual)<=LEGACY_TOLERANCE) if residual is not None and not invalid else None,
                "precision_basis":"source_decimal" if original and not invalid else "normalized_decimal" if not invalid else "conflict",
                "rounding_assessment":("not_assessed" if residual is None or invalid else
                    "exact" if residual==0 else "compatible_with_final_nearest_rounding" if abs(residual)<=TOLERANCE
                    else "outside_final_nearest_rounding_bound"),
                "consistency":state,
                "opposite_sign_matches":bool(state=="discrepancy" and abs(reverse)<=TOLERANCE)}


def aggregation_evidence(item):
    """Compare only immediate children in the original country response.

    The API may omit children; neither their presence nor 100% coveredCapacity
    proves that these components are complete, nonoverlapping or synchronized.
    Never flatten virtual groups or replace the published national measures.
    """
    children=item.get("children")
    coverage=_decimal(item.get("coveredCapacity"))
    result={"state":"children_not_returned","children_received":0,"children_usable":0,
            "reported_covered_capacity_pct":_json_number(coverage) if coverage is not None and 0<=coverage<=100 else None,
            "provider_aggregation_verified":False,"qualification_changed":False}
    if children is None or children==[]:return result
    if not isinstance(children,list) or len(children)>MAX_CHILDREN:
        return {**result,"state":"children_invalid_or_over_limit"}
    result["children_received"]=len(children)
    def triplet(row):
        if row.get("status") not in ("C","E"):return None
        values=tuple(_decimal(row.get(k)) for k in SOURCE_FIELDS)
        if any(v is None for v in values) or values[0]<0 or values[1]<0:return None
        return values
    parent=triplet(item)
    seen=set();rows=[];statuses=[]
    for child in children:
        if not isinstance(child,dict):return {**result,"state":"children_invalid_or_over_limit"}
        code=child.get("code")
        if (not isinstance(code,str) or not code.strip() or code.upper()==str(item.get("code")).upper()
            or code.casefold() in seen or child.get("gasDayStart")!=item.get("gasDayStart")):
            return {**result,"state":"child_identity_or_day_unverified"}
        seen.add(code.casefold())
        values=triplet(child)
        if values is not None:
            rows.append(values)
            statuses.append(child["status"])
    result["children_usable"]=len(rows)
    if parent is None or len(rows)!=len(children):return {**result,"state":"quantities_incomplete"}
    with localcontext() as ctx:
        ctx.prec=700
        sums=tuple(sum(values,Decimal(0)) for values in zip(*rows,strict=True))
        gaps=tuple(p-s for p,s in zip(parent,sums,strict=True))
        residual=lambda values:values[0]-values[1]-values[2]
        child_residual=residual(sums)
        parent_residual=residual(parent)
        delta=residual(gaps)
        # One independently rounded country total versus n independently
        # rounded children, for each field separately, conditional only.
        bound=(len(rows)+1)*RESOLUTION/2
        result.update(state="documentary_comparison",children_confirmed=statuses.count("C"),
            children_estimated=statuses.count("E"),
            child_sums_gwh_d={k:str(v.normalize()) for k,v in zip(FIELDS,sums,strict=True)},
            country_minus_children_gwh_d={k:str(v.normalize()) for k,v in zip(FIELDS,gaps,strict=True)},
            parent_residual_gwh_d=str(parent_residual.normalize()),
            children_residual_gwh_d=str(child_residual.normalize()),
            aggregation_residual_gwh_d=str(delta.normalize()),
            conditional_field_bound_gwh_d=str(bound.normalize()),
            within_conditional_field_bounds=all(abs(v)<=bound for v in gaps))
    return result


def precision_profile(rows):
    """Describe the observed numeric lattice, never infer provider rounding.

    Trailing zeros do not demonstrate measurement precision. The alternative
    mixed-grid bound is a diagnostic hypothesis, not an acceptance threshold.
    """
    from collections import Counter
    profile={k:{"observed":0,"on_0_1_grid":0,"on_0_01_grid":0,"stored_decimal_places":Counter()} for k in FIELDS}
    checked=compatible=outside=discrepant_compatible=discrepant_outside=0
    for row in rows:
        if row.get("precision_basis")!="source_decimal" or row.get("consistency") not in ("consistent","discrepancy"):
            continue
        values=[_decimal(row.get(k+"_published_decimal")) for k in FIELDS]
        if any(v is None for v in values):continue
        with localcontext() as ctx:
            ctx.prec=700
            for key,v in zip(FIELDS,values,strict=True):
                p=profile[key]
                p["observed"]+=1
                p["on_0_1_grid"]+=int(v%Decimal(".1")==0)
                p["on_0_01_grid"]+=int(v%RESOLUTION==0)
                p["stored_decimal_places"][str(max(0,-v.as_tuple().exponent))]+=1
            w,i,n=values
            if w%MIXED_GROSS_STEP==0 and n%MIXED_GROSS_STEP==0 and i%RESOLUTION==0:
                checked+=1
                residual=abs(w-i-n)
                discrepant=row["consistency"]=="discrepancy"
                if residual<=MIXED_BOUND:
                    compatible+=1
                    discrepant_compatible+=int(discrepant)
                else:
                    outside+=1
                    discrepant_outside+=int(discrepant)
    return {"fields":{k:{**p,"stored_decimal_places":dict(p["stored_decimal_places"])} for k,p in profile.items()},
            "mixed_grid_hypothesis":{"withdrawal_step_gwh_d":.1,"injection_step_gwh_d":.01,
                "net_withdrawal_step_gwh_d":.1,"conditional_bound_gwh_d":float(MIXED_BOUND),
                "checked":checked,"compatible":compatible,"outside":outside,
                "discrepancies_compatible":discrepant_compatible,"discrepancies_outside":discrepant_outside},
            "provider_rounding_verified":False,"qualification_changed":False,
            "limitation":"Observed grid and stored decimal scale are not proof of actual source accuracy or aggregation. GIE v013 specifies two-digit accuracy for all three fields. Mixed-grid bound is illustrative only."}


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
    precision_rows=[]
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
                candidate={"publication_status":status,**audit(item)}
                raw=item.get("aggregation_evidence_json")
                if isinstance(raw,str) and len(raw)<=16_000:
                    try:
                        evidence=json.loads(raw)
                        if isinstance(evidence,dict) and evidence.get("provider_aggregation_verified") is False and evidence.get("qualification_changed") is False:
                            candidate["aggregation_evidence"]=evidence
                    except (ValueError,TypeError):pass
                candidates.append(candidate)
            if any(item!=candidates[0] for item in candidates[1:]):
                entry["consistency"]="conflicting_records"
            else:
                entry.update(candidates[0])
                if len(items)==1:
                    precision_rows.append({**items[0],**candidates[0]})
        rows.append(entry)
    counts=Counter(row["consistency"] for row in rows)
    return {"scope":"IT","unit":"GWh/d","tolerance_gwh_d":float(TOLERANCE),
            "documented_resolution_gwh_d":float(RESOLUTION),"legacy_tolerance_gwh_d":float(LEGACY_TOLERANCE),
            "rounding_model":"conditional_independent_final_nearest_rounding",
            "documentation":{"version":"v013","date":"2025-03-06","section":"2.3.1","url":MANUAL_URL,
                             "provider_rounding_verified":False},
            "legacy_pass_now_review":sum(row.get("consistency")=="discrepancy" and row.get("within_legacy_tolerance") is True for row in rows),
            "expected":len(expected),"checked":counts["consistent"]+counts["discrepancy"],
            "counts":dict(sorted(counts.items())),
            "opposite_sign_candidates":sum(row.get("opposite_sign_matches",False) for row in rows),
            "precision_profile":precision_profile(precision_rows),
            "rows":rows}
