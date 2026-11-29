"""Deterministic triage of public snapshot evidence; no operational instructions."""
from collections import Counter
from .gas_calendar import closed_gas_day

LIMITATION=("Priorità di verifica I.G.O.R., non severità ufficiali o istruzioni di dispacciamento. "
            "Segnali raggruppati per oggetto di verifica, non per causa accertata. "
            "Copertura limitata alle evidenze disponibili; nessuna attestazione di assenza di problemi.")

def build(status,now):
    if now.utcoffset() is None:raise ValueError("Timestamp con fuso richiesto")
    day=status.gas_day.isoformat()
    groups={}
    def add(key,category,rank,title,detail,action,ref,**meta):
        g=groups.setdefault(key,{"id":key,"title":title,"rank":rank,"signals":[]})
        if any(s["ref"]==ref for s in g["signals"]):return
        g["rank"]=min(g["rank"],rank)
        if key.startswith("point:") and category in ("revision","screening"):
            g["title"]=title
        g["signals"].append({"category":category,"rank":rank,"detail":detail,"next_check":action,
                             "ref":ref,**meta})
    def point(infra,direction):
        return "point:"+str(infra)+":"+str(direction or "unspecified")
    def source(src):
        return "source:"+str(src or "unknown")
    structural={"authorized_daily_source_missing","physical_boundary_stocks_missing"}
    for r in getattr(status,"balance_diagnostics",{}).get("components",[]):
        if r["state"]=="qualified":continue
        reason=r.get("primary_reason")
        key="structural" if reason in structural else source(r["source_id"])
        title="Fonti strutturalmente mancanti" if key=="structural" else r["source_id"]
        add(key,"coverage",4 if key=="structural" else 2,title,
            r["label"]+": "+r["diagnosis"],r["next_check"],"balance:"+r["id"],period=day,source_id=r["source_id"])
    monitoring=getattr(status,"event_monitoring",{})
    for r in monitoring.get("entsog_points",[]):
        if r["state"]=="complete":continue
        # Event coverage remains separate from physical-flow coverage.
        add("event-coverage","coverage",2,"Copertura avvisi ENTSOG / IIP",
            r["label"]+" · "+r["direction"]+" · "+r["diagnosis"],
            "Verificare la copertura degli avvisi nel periodo; non inferire assenza di eventi.",
            "event-gap:"+str(r.get("point_direction") or (r["label"]+":"+r["direction"])),period=day,source_id="ENTSOG")
    if monitoring and monitoring.get("status")!="complete_mapped_scope":
        add("event-coverage","coverage",2,"Copertura avvisi ENTSOG / IIP",
            "IIP: "+str(monitoring.get("iip_status","unavailable")),
            "Verificare ENTSOG e IIP; non inferire assenza di eventi.","event-monitoring",period=day,source_id="GIE:IIP")
    for a in getattr(status,"attention",()):
        if a.rule=="missing_balance_components" and getattr(status,"balance_diagnostics",{}).get("components"):continue
        key=point(a.infrastructure_id,a.direction) if a.infrastructure_id else source(a.source_id)
        if a.source_id=="GIE:IIP":key="event-coverage"
        category={"event":"event","quality":"coverage","deviation":"screening","capacity":"screening"}.get(a.category,"coverage")
        rank=1 if category=="event" else 2 if category=="coverage" else 3
        # Legacy capacity readout is not independently qualified by this engine.
        title=(a.description.split(" · ")[0]+" · "+str(a.direction or "direzione N/D")
               if a.infrastructure_id and a.category!="event" else a.infrastructure_id or a.source_id)
        if key=="event-coverage":title="Copertura avvisi ENTSOG / IIP"
        add(key,category,rank,title,a.description,
            "Controllare la pubblicazione, il periodo e la qualità; non dedurre la causa.",
            "attention:"+a.id,period=day,source_id=a.source_id,evidence_ids=list(a.evidence_ids))
    for r in getattr(status,"early_warning",{}).get("rows",[]):
        if r["state"] not in ("high","watch"):continue
        src=r["current"].get("source_id")
        add(source(src),"screening",1 if r["state"]=="high" else 3,src or r["label"],
            r["label"]+" · "+r["score"]+" "+r["score_unit"],
            r["next_check"],"early-warning:"+r["id"],period=day,source_id=src)
    for r in getattr(status,"programmed_actual",{}).get("rows",[]):
        if r["state"] not in ("high","watch"):continue
        add(point(r["infrastructure_id"],r["direction"]),"screening",1 if r["state"]=="high" else 3,
            r["label"]+" · "+r["direction"],r["basis"]+" vs flusso · "+r["delta_pct"]+" %",
            "Verificare programma pubblicato e flusso confermato; non è settlement.",
            "program:"+r["point_direction"]+":"+r["basis"],period=day,source_id="ENTSOG")
    for r in getattr(status,"revision_reconciliation",{}).get("rows",[]):
        lineage=r.get("lineage") or {}
        if lineage.get("older_conflicts"):
            add(point(r["infrastructure_id"],r["direction"]),"revision",0,
                r["label"]+" · "+r["direction"],r["indicator"]+" · conflitto nelle edizioni precedenti conservate",
                "Verificare la sequenza originale; il confronto più recente non risolve il conflitto precedente.",
                "revision-lineage:"+r["point_direction"]+":"+r["indicator"],period=day,source_id="ENTSOG")
        if r["state"] not in ("conflict","missing","value_changed","status_changed"):continue
        add(point(r["infrastructure_id"],r["direction"]),"revision",0 if r["state"]=="conflict" else 3,
            r["label"]+" · "+r["direction"],r["indicator"]+" · "+r["reason"].replace("_"," "),
            "Confrontare le edizioni originali; assenza dalla copia non equivale a zero.",
            "revision:"+r["point_direction"]+":"+r["indicator"],period=day,source_id="ENTSOG")
    # Calendar belongs to capture time, not the historical gas day.
    if status.gas_day==closed_gas_day(now):
        from .regulatory_deadlines import calendar
        for r in calendar(now,horizon_days=30)["rows"]:
            if r["kind"]!="operator_calendar" or not 0<=r["days_remaining"]<=30:continue
            add("deadline:"+r["id"],"deadline",0 if r["days_remaining"]==0 else 1 if r["days_remaining"]<=7 else 3,
                r["activity"],r["due"]+" · "+r["actor"]+" · competenza "+r["competence"],
                "Ricontrollare la fonte ufficiale e l'applicabilità; nessun adempimento presunto.",
                "deadline:"+r["id"],period=r["due"],source_id=r["source_title"],source_url=r["source_url"],
                review_required=r["review_required"],days_remaining=r["days_remaining"])
    rows=list(groups.values())
    for g in rows:
        g["signals"].sort(key=lambda s:(s["rank"],s["ref"]))
        g["next_check"]=g["signals"][0]["next_check"]
        g["categories"]=sorted({s["category"] for s in g["signals"]})
        g["signal_count"]=len(g["signals"])
    rows.sort(key=lambda g:(g["rank"],g["id"]))
    from .missing_evidence import build as missing_evidence
    return {"version":1,"gas_day":day,"as_of":now.isoformat(),"rows":rows,
            "missing_evidence":missing_evidence(status),
            "counts":dict(sorted(Counter(str(g["rank"]) for g in rows).items())),
            "groups":len(rows),"signals":sum(g["signal_count"] for g in rows),
            "coverage_complete":False,"limitation":LIMITATION}
