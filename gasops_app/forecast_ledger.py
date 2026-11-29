"""Prospective public-series forecast ledger, explicit capture, no model promotion."""
from contextlib import closing
from datetime import date,datetime,timedelta,timezone
from hashlib import sha256
import json
from math import isfinite,sqrt
import os
import re
from statistics import mean

import pandas as pd

from .data import ROOT,ROME,utc_starts
from .models import Kind,utc_now
from .forecast import Forecast,MODELS,_baseline
from .quality import inspect

SERIES={"ENTSOG · aggregati di prelievo SRG":("SRG","daily","GWh/giorno gas"),
        "Eurostat · Italia":("IT","monthly","GWh/mese")}
HORIZONS={"daily":(1,3,7,14),"monthly":(1,2,3,6)}
MAX_ROWS=20000
MAX_ACTUALS=40000


def series_id(bundle):
    origin=bundle.origin
    spec=SERIES.get(origin.name)
    if (spec and origin.grain==spec[1] and origin.kind in (Kind.LIVE,Kind.HISTORICAL)
        and not origin.archive and "demand_gwh" in origin.fields):
        return spec
    return None


def _start(day,grain):
    return utc_starts(pd.DatetimeIndex([pd.Timestamp(day)]),grain)[0].to_pydatetime()


def _next(day,grain):
    return day+timedelta(days=1) if grain=="daily" else (pd.Timestamp(day)+pd.offsets.MonthBegin(1)).date()


def _origin(now,grain):
    local=now.astimezone(ROME)
    if grain=="daily":return local.date() if local.hour>=6 else local.date()-timedelta(days=1)
    return local.date().replace(day=1)


def _distance(a,b,grain):
    return (b-a).days if grain=="daily" else (b.year-a.year)*12+b.month-a.month


def _json(obj):
    return json.dumps(obj,sort_keys=True,ensure_ascii=False,allow_nan=False,separators=(",",":"))


def _version():
    # Deployment SHA is operator-provided; code digest is measured locally.
    sha=os.getenv("GASOPS_DEPLOYED_SHA","").strip()
    h=sha256()
    for name in ("forecast.py","bayesian.py","econometrics.py","predictive_validation.py","agents.py","quality.py","forecast_ledger.py"):
        h.update(name.encode()+b"\0"+(ROOT/"gasops_app"/name).read_bytes())
    return {"declared_commit":sha if re.fullmatch(r"[a-f0-9]{40}",sha) else None,"code_sha256":h.hexdigest()}


def _public(bundle,now):
    spec=series_id(bundle)
    at=bundle.origin.retrieved_at
    if not spec or at is None or at>now or bundle.origin.refresh_failed:
        raise ValueError("Serie pubblica autorizzata e acquisizione valida richieste.")
    return spec


def capture(store,context,*,clock=utc_now):
    """Fit once, stamp after computation, retain first forecast per target/horizon."""
    bundle=context.bundle
    scope,grain,unit=_public(bundle,clock())
    usable=context.inspection.usable["demand_gwh"]
    if usable.empty or usable.dropna().empty or any(f.id=="stale" for f in context.inspection.findings):
        raise ValueError("Serie insufficiente o non recente.")
    train_end=usable.index[-1].date()
    last_observed=usable.last_valid_index().date()
    fit=context.projection
    if fit.model not in MODELS or not fit.points:return 0
    # Same training calendar, same target and existing seasonal naive algorithm.
    future=pd.date_range(usable.index[-1],freq="D" if grain=="daily" else "MS",
                         periods=(15 if grain=="daily" else 7))[1:]
    baseline=dict(zip((d.date().isoformat() for d in future),
                      _baseline(usable,future,grain=="daily","Seasonal naive"),strict=True))
    version=_version()
    now=clock().astimezone(timezone.utc)
    _public(bundle,now)
    # All training periods must have ended before issue. Do not silently truncate
    # the fitted model or treat a nowcast as a prospective forecast.
    if context.as_of>now or _start(_next(train_end,grain),grain)>now:
        raise ValueError("Training non concluso prima dell’emissione.")
    origin=_origin(now,grain)
    records=[]
    for p in fit.points:
        target=date.fromisoformat(p.period)
        h=_distance(origin,target,grain)
        lead=_distance(train_end,target,grain)
        base=baseline.get(p.period)
        if (h not in HORIZONS[grain] or lead<=0 or _start(target,grain)<=now
            or base is None or not isfinite(base) or base<0 or not isfinite(p.estimate) or p.estimate<0):
            continue
        low,high=p.lower_80,p.upper_80
        if low is None or high is None or not all(isfinite(v) for v in (low,high)) or not 0<=low<=p.estimate<=high:
            low=high=None
        row={"series":scope,"grain":grain,"unit":unit,"source":bundle.origin.name,
             "issued_at":now.isoformat(),"issue_period":str(origin),"target":str(target),
             "target_start":_start(target,grain).isoformat(),"horizon":h,"training_lead":lead,
             "train_end":str(train_end),"last_observed":str(last_observed),
             "source_acquired":bundle.origin.retrieved_at.isoformat(),
             "source_sha256":bundle.fingerprint,"model":fit.model,"model_choice":context.model,
             "estimate":float(p.estimate),"baseline":float(base),"baseline_model":"Seasonal naive",
             "lower_80":low,"upper_80":high,"interval_kind":fit.interval_kind,
             "interval_samples":p.interval_samples,**version}
        records.append((scope,str(target),h,now.isoformat(),_json(row)))
    with closing(store._connect()) as db,db:
        db.execute("BEGIN IMMEDIATE")
        count=db.execute("SELECT COUNT(*) FROM forecast_ledger").fetchone()[0]
        if count+len(records)>MAX_ROWS:raise ValueError("Registro pieno: conserva il backup prima di una migrazione.")
        before=db.total_changes
        db.executemany("INSERT INTO forecast_ledger VALUES (?,?,?,?,?) ON CONFLICT DO NOTHING",records)
        return db.total_changes-before


def observe(store,bundle,*,clock=utc_now):
    """Record post-target acquired vintages, not an observation backdated to target."""
    now=clock().astimezone(timezone.utc)
    scope,grain,unit=_public(bundle,now)
    acquired=bundle.origin.retrieved_at.astimezone(timezone.utc)
    usable=inspect(bundle,now).usable["demand_gwh"]
    raw=bundle.rows
    with closing(store._connect()) as db,db:
        db.execute("BEGIN IMMEDIATE")
        targets=db.execute("SELECT DISTINCT target FROM forecast_ledger WHERE series=?",(scope,)).fetchall()
        before=db.total_changes
        count=db.execute("SELECT COUNT(*) FROM forecast_actuals").fetchone()[0]
        for (target,) in targets:
            day=date.fromisoformat(target)
            if acquired<_start(_next(day,grain),grain):continue
            val=usable.get(pd.Timestamp(day))
            if val is None or not isfinite(val) or val<0:continue
            flags=sorted(set(str(x) for x in raw.loc[raw["period"]==target,"source_flag"]))
            # Source flags remain visible, including provisional SRG values.
            flag=" ".join(flags)[:240]
            if "aggregati_incompleti" in flag or "versioni_in_conflitto" in flag:continue
            old=db.execute("SELECT acquired_at,payload FROM forecast_actuals WHERE series=? AND target=? ORDER BY acquired_at DESC LIMIT 1",(scope,target)).fetchone()
            if old:
                previous=json.loads(old[1])
                if acquired.isoformat()<=old[0]:continue
                if previous["actual"]==float(val) and previous["source_flag"]==flag:continue
            if count>=MAX_ACTUALS:raise ValueError("Registro osservazioni pieno.")
            row={"series":scope,"target":target,"unit":unit,"actual":float(val),"source":bundle.origin.name,
                 "source_flag":flag,"acquired_at":acquired.isoformat(),"recorded_at":now.isoformat(),
                 "source_sha256":bundle.fingerprint}
            db.execute("INSERT INTO forecast_actuals VALUES (?,?,?,?)",(scope,target,acquired.isoformat(),_json(row)))
            count+=1
        return db.total_changes-before


def report(store,now=None):
    """First and latest acquired vintages remain separate; compare common targets."""
    now=now or utc_now()
    with closing(store._connect()) as db:
        db.execute("BEGIN")
        forecasts=[json.loads(r[0]) for r in db.execute("SELECT payload FROM forecast_ledger ORDER BY series,target,horizon")]
        vintages=[json.loads(r[0]) for r in db.execute("SELECT payload FROM forecast_actuals ORDER BY series,target,acquired_at")]
    # An explicitly requested earlier report must not include records
    # captured after its cutoff, even if they refer to earlier targets.
    forecasts=[r for r in forecasts if datetime.fromisoformat(r["issued_at"])<=now]
    vintages=[v for v in vintages if datetime.fromisoformat(v["recorded_at"])<=now]
    by_target={}
    for v in vintages:by_target.setdefault((v["series"],v["target"]),[]).append(v)
    scores=[]
    for scope,grain,unit in SERIES.values():
        for h in HORIZONS[grain]:
            rows=[r for r in forecasts if r["series"]==scope and r["horizon"]==h]
            closed=[r for r in rows if _start(_next(date.fromisoformat(r["target"]),grain),grain)<=now]
            pairs=[(r,by_target[(scope,r["target"])]) for r in closed if (scope,r["target"]) in by_target]
            for vintage in ("first","latest"):
                index=0 if vintage=="first" else -1
                errors=[r["estimate"]-v[index]["actual"] for r,v in pairs]
                base=[r["baseline"]-v[index]["actual"] for r,v in pairs]
                total=sum(v[index]["actual"] for r,v in pairs)
                coverage=[r["lower_80"]<=v[index]["actual"]<=r["upper_80"] for r,v in pairs if r["lower_80"] is not None]
                scores.append({"series":scope,"grain":grain,"unit":unit,"horizon":h,"vintage":vintage,
                    "issued":len(rows),"pending":len(rows)-len(closed),"missing":len(closed)-len(pairs),
                    "n":len(pairs),"mae":mean(map(abs,errors)) if errors else None,
                    "rmse":sqrt(mean(e*e for e in errors)) if errors else None,
                    "bias":mean(errors) if errors else None,
                    "wape_pct":100*sum(map(abs,errors))/total if errors and total>0 else None,
                    "baseline_mae":mean(map(abs,base)) if base else None,
                    "baseline_rmse":sqrt(mean(e*e for e in base)) if base else None,
                    "baseline_bias":mean(base) if base else None,
                    "baseline_wape_pct":100*sum(map(abs,base))/total if base and total>0 else None,
                    "coverage_80_pct":100*mean(coverage) if coverage else None,"coverage_n":len(coverage),
                    "diagnostic_minimum_met":len(pairs)>=30})
    return {"schema_version":1,"as_of":now.isoformat(),"forecasts":forecasts,"actual_vintages":vintages,
            "scores":scores,"operational_certification":False}
