"""Component quality diagnostics; never infer a national physical residual."""

def diagnostics(components, day):
    rows=[]
    for component in components:
        m=component.measure
        available=m.value is not None
        qualified=(available and m.gas_day==day and m.status in ("observed","historical")
                   and m.freshness=="fresh" and m.coverage.expected>0
                   and m.coverage.valid==m.coverage.expected)
        if not available:
            state="missing"
        elif qualified:
            state="qualified"
        else:
            state="review"
        rows.append({"id":component.id,"state":state,"source_id":m.source_id,
                     "scope":m.scope,"unit":m.unit,"warnings":list(m.warnings)})
    return {"available":sum(r["state"]!="missing" for r in rows),
            "qualified":sum(r["state"]=="qualified" for r in rows),
            "expected":len(rows),"components":rows,
            "limitation":"Qualità della singola componente nel perimetro dichiarato, non prova di riconciliabilità nazionale."}
