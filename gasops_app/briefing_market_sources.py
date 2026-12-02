"""Bounded public evidence for the operational assistant and market briefing.

Only fixed public adapters are consulted. No uploads, participant records,
private PDFs, credential fields or raw API bodies enter this context.
"""
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from datetime import date, datetime, timedelta
from math import isfinite

from .data import ROME
from .models import Kind, utc_now
from .quality import inspect
from .market import market_facts
from .mensile import ARERA_URL, load_arera, load_monthly
from .entsog import load as load_daily, load_range as load_daily_range, combine as combine_daily, SOURCE as ENTSOG
from .acer_market import load_lng, TERMINAL
from .terna_power import load_power, latest_day, PORTAL, power_attempt
from .terna_forward import acquire as load_forward, outlook as power_outlook, STATE as FORWARD
from .advanced_kpis import benchmark_scores
from .public_data import SourceUnavailable, SourceSchemaError
from .assistant_sources import PRICE, MONTHLY, DAILY

CACHE="briefing_terna_api_v1"

SOURCES={
    MONTHLY:("Eurostat / ARERA","https://ec.europa.eu/eurostat/"),
    DAILY:("ENTSOG · aggregati SRG",ENTSOG),
    PRICE:(PRICE,ARERA_URL),
    "ACER · GNL":("ACER TERMINAL",TERMINAL),
    "Terna · elettricità":("Terna · consuntivi",PORTAL),
    "Terna · outlook":("Terna · MSD1",PORTAL),
    "Benchmark storici":("ACER / MASE / Terna · benchmark pubblicati",None),
}


def _finite(v):
    try:
        return v is not None and not isinstance(v,bool) and isfinite(float(v))
    except (TypeError,ValueError,OverflowError):
        return False


def _num(v):
    return round(float(v),3) if _finite(v) else None


def _missing(name,reason):
    label,url=SOURCES[name]
    return {"source":label,"source_url":url,"status":"unavailable","reason":reason}


def market_context(bundle,now,*,day=None):
    o=bundle.origin
    if o.archive or o.kind not in (Kind.LIVE,Kind.HISTORICAL):
        raise ValueError("Fonte non corrente")
    checked=inspect(bundle,now)
    daily=o.grain=="daily"
    expected=(day if daily else day.replace(day=1)) if day else None
    frame=checked.usable.loc[:expected.isoformat()] if expected is not None else checked.usable
    facts=market_facts(frame,o.grain)
    if not facts or (expected is not None and facts["period"]!=expected.isoformat()):
        raise ValueError("Assenza di prelievi utilizzabili per il periodo")
    observed=date.fromisoformat(facts["period"])
    today=now.astimezone(ROME).date()
    age=(today-observed).days
    stale=o.refresh_failed or age<0 or (day is None and age>(3 if daily else 93)) or o.retrieved_at>now
    fields=("demand_gwh","distribution_gwh","industry_gwh","power_gwh") if daily else (
        "demand_gwh","supply_gwh","production_gwh","net_imports_gwh","imports_gwh","exports_gwh","stock_change_gwh")
    values={key:_num(facts.get(key)) for key in fields if _finite(facts.get(key))}
    changes={key:_num(facts.get(key+"_change_pct")) for key in fields if _finite(facts.get(key+"_change_pct"))}
    out={"source":o.name,"source_url":o.url,"acquired":o.retrieved_at.isoformat(),
         "period":facts["period"],"scope":"Tre aggregati di uscita SRG" if daily else "Italia",
         "grain":"giorno gas" if daily else "mese","unit":"GWh/giorno gas" if daily else "GWh/mese",
         "status":"stale" if stale else "available","values":values,"changes_pct":changes,
         "comparison":"medie di finestre da 7 giorni, minimo 5 coppie" if daily else "mese precedente",
         "quality_review":any(f.severity in ("high","medium") for f in checked.findings),
         "kind":"observed","limitation":"Somma dei prelievi dei tre aggregati SRG, non domanda netta, totale nazionale o saldo fisico. Variazione: medie su finestre di sette giorni con almeno cinque coppie." if daily else "Bilancio nazionale mensile; IC_CAL_MG è consumo interno calcolato, non disponibilità fisica. Variazione delle scorte: positiva in accumulo."}
    if daily and "source_flag" in bundle.rows:
        flags=bundle.rows.loc[bundle.rows.period.astype(str).str[:10]==facts["period"],"source_flag"]
        from .entsog_publication import srg_class,summary
        classes=[srg_class(v) for v in flags]
        publication,_=summary(classes)
        out["publication_status"]=publication
        out["quality_review"]=out["quality_review"] or not classes or any(c!="confirmed" for c in classes) or bool(flags.astype(str).str.contains("discordante|conflitto").any())
        out["limitation"]+=" Stato di pubblicazione del giorno: "+publication+"; non equivale a certificazione del bilancio."
    if not daily:
        prices=frame["price_eur_mwh"].dropna()
        provider=next((p for p in o.companions if "price_eur_mwh" in p.fields),None)
        if provider and len(prices):
            pday=prices.index[-1].date()
            price=_num(prices.iloc[-1])
            price_stale=provider.refresh_failed or provider.retrieved_at>now or pday>today or (day is None and (today-pday).days>93)
            out["price"]={"source":provider.name,"source_url":provider.url,"period":pday.isoformat(),
                          "acquired":provider.retrieved_at.isoformat(),"status":"stale" if price_stale else "available",
                          "scope":"Italia · riferimento mensile all’ingrosso","grain":"mese",
                          "value":price,"change_pct":_num(facts.get("price_eur_mwh_change_pct")) if pday.isoformat()==facts["period"] else None,
                          "unit":"€/MWh","limitation":"ARERA CMEM,m medio mensile; non prezzo spot."}
    return out


def arera_context(result,now,*,day=None):
    today=now.astimezone(ROME).date()
    months={date.fromisoformat(period):value for period,value in result.rows.items()
            if date.fromisoformat(period)<=today and _finite(value)}
    month=day.replace(day=1) if day is not None else max(months,default=None)
    if month not in months:
        return _missing(PRICE,"CMEM,m assente per il mese richiesto.")
    value=float(months[month])
    previous=months.get((month-timedelta(days=1)).replace(day=1))
    stale=result.source.refresh_failed or result.source.retrieved_at>now or (day is None and (today-month).days>93)
    return {"source":result.source.name,"source_url":result.source.url,"period":month.isoformat(),
            "scope":"Italia · riferimento mensile all’ingrosso","grain":"mese","unit":"€/MWh",
            "acquired":result.source.retrieved_at.isoformat(),"status":"stale" if stale else "available",
            "value":value,"change_pct":round(100*(value/float(previous)-1),3) if previous else None,
            "limitation":"CMEM,m medio mensile pubblicato da ARERA. Una quotazione PSV spot richiede la sua fonte."}


def acer_context(result,now,*,day=None):
    today=now.astimezone(ROME).date()
    values={}
    definitions={"eu":"Valutazione prezzo GNL UE","nwe":"Valutazione prezzo GNL Europa nord-occidentale",
                 "south":"Valutazione prezzo GNL Europa meridionale","benchmark":"Benchmark GNL ACER: differenziale GNL–TTF"}
    for key in ("eu","nwe","south","benchmark"):
        valid=[(r["date"],_num(r.get(key))) for r in result.rows if _finite(r.get(key))
               and date.fromisoformat(r["date"])<=today and (day is None or r["date"]==day.isoformat())]
        if valid:
            period,value=max(valid,key=lambda x:x[0])
            recent=day is not None or (today-date.fromisoformat(period)).days<=7
            values[key]={"period":period,"value":value,"definition":definitions[key],
                         "status":"available" if not result.failed and result.acquired<=now and recent else "stale"}
    if not values:
        raise ValueError("Nessuna quotazione")
    return {"source":"ACER TERMINAL","source_url":TERMINAL,"scope":"UE / regioni ACER",
            "acquired":result.acquired.isoformat(),"period":max(v["period"] for v in values.values()),
            "status":"available" if any(v["status"]=="available" for v in values.values()) else "stale",
            "unit":"€/MWh","kind":"observed","values":values,
            "limitation":"Valutazioni di prezzo GNL e differenziale GNL–TTF, in €/MWh; non riserve, scorte, capacità o PSV. Date per singola serie; nessuna variazione storica implicita."}


def power_context(result,now,*,day=None):
    acquired=datetime.fromisoformat(result["acquired"])
    limit=latest_day(now).isoformat()
    requested=day.isoformat() if day is not None else None
    from .terna_power import quantity_usable,GENERATION_BASIS_V1
    by={}
    pending=False
    corrected=False
    for row in result["rows"]:
        if not quantity_usable(row):
            pending=True
            continue
        corrected=corrected or row.get("quantity_basis")==GENERATION_BASIS_V1
        day=row["gas_day"]
        metric=row["metric"]
        if (metric not in ("Thermal","Wind","Photovoltaic","Hydro","Geothermal","load")
            or day>limit or (requested is not None and day!=requested) or not _finite(row.get("gwh"))
            or row.get("valid_slots")!=row.get("expected_slots") or not row.get("expected_slots")):
            continue
        by.setdefault(day,{}).setdefault(metric,set()).add(float(row["gwh"]))
    values={}
    for metric in ("Thermal","Wind","Photovoltaic","Hydro","Geothermal","load"):
        valid=[(d,next(iter(v[metric]))) for d,v in by.items() if len(v.get(metric,set()))==1]
        if valid:
            day,val=max(valid,key=lambda x:x[0])
            values[metric]={"period":day,"value":_num(val)}
    if not values:
        raise ValueError("Nessun giorno elettrico completo")
    period=max(v["period"] for v in values.values())
    stale=not timedelta(0)<=now-acquired<=timedelta(hours=24) or (requested is None and (date.fromisoformat(limit)-date.fromisoformat(period)).days>2)
    return {"source":"Terna · consuntivi","source_url":PORTAL,"scope":"Italia elettrica",
            "period":period,"acquired":acquired.isoformat(),"status":"stale" if stale else "available",
            "kind":"observed","unit":"GWh elettrici/giorno gas","values":values,
            "quality_review":bool(result.get("warning")) or pending,
            "limitation":"Giorni completi; timestamp assunto inizio intervallo; termoelettrico include tutti i combustibili, non consumo gas."+(" Generazione quartoraria esclusa: base quantitativa non verificata." if pending else "")+(" Generazione quartoraria normalizzata con fattore 0,25, metodo empirico v1; semantica non certificata dal provider." if corrected else "")}


def benchmarks():
    rows=[]
    for item in benchmark_scores():
        if _finite(item.value):
            rows.append({"label":item.label,"value":_num(item.value),"unit":item.unit,"period":item.period,
                         "scope":item.scope,"source":item.source,"source_url":item.source_url})
    return {"source":SOURCES["Benchmark storici"][0],"status":"available","kind":"historical benchmark",
            "period":"2024/2025 – 2025","values":rows,"limitation":"Riferimenti annuali storici, non situazione attuale."}


def collect_market_sources(store,selected,now,state,*,terna=(),clock=utc_now,only=None,day=None,operational_day=None):
    """Use bounded alternate market windows and current API snapshots only on launch."""
    if selected is not None and (selected.origin.archive or selected.origin.kind not in (Kind.LIVE,Kind.HISTORICAL)):
        if only is None:
            return {}
        selected=None
    # Read a validated current edition from the credential-scoped RAM cache.
    # Explicit historical lookups remain independent.
    if day is None and len(terna)==2 and all(terna):
        from .terna_recovery import restore_current
        restore_current(state,*terna,now)
    # Existing API-generated snapshots only, never arbitrary imported series.
    prior=state.get(CACHE,{})
    live_power=state.get("terna_power_v1",{}).get("power")
    power_key="power_day" if day is not None else "power"
    def fresh(value):
        try:return timedelta(0)<=now-datetime.fromisoformat(value["acquired"])<=timedelta(hours=12)
        except (TypeError,ValueError,KeyError):return False
    options={"day":day} if day is not None else {}
    def demand(grain):
        if grain=="daily" and day is not None:
            from .gas_calendar import closed_gas_day
            if day>closed_gas_day(now):
                raise ValueError("Giorno gas non concluso")
            # Fourteen days support the existing paired weekly trend
            # without a full recent-month download for a historical query.
            first=day-timedelta(days=13)
            window=load_daily_range(store,first,day,now=now)
            bundle=combine_daily([window],first,day)
        elif selected is not None and selected.origin.grain==grain:
            bundle=selected
        else:
            bundle=(load_monthly(store) if grain=="monthly" else load_daily(store,now=now,months=2))[0]
        target=day or (operational_day if grain=="daily" else None)
        # Preserve the undated call contract; only pass a date when selected.
        return market_context(bundle,clock(),**({"day":target} if target is not None else {}))
    tasks={
        MONTHLY:lambda:demand("monthly"),
        DAILY:lambda:demand("daily"),
        "ACER · GNL":lambda:acer_context(load_lng(store),clock(),**options),
        "Benchmark storici":benchmarks,
    }
    if only is not None and PRICE in only and MONTHLY not in only:
        tasks[PRICE]=lambda:arera_context(load_arera(store),clock(),day=day)
    if only is not None:
        tasks={name:fn for name,fn in tasks.items() if name in only}
    cache=dict(prior)
    attempted=dict(prior.get("attempted",{}))
    out={}
    can_call=len(terna)==2 and all(terna)
    def terna_actual():
        observed_day=day or operational_day
        end=observed_day or latest_day(now)
        if end>latest_day(now):
            raise ValueError("Giorno elettrico non concluso")
        # Prefer the assistant's full current window over a shorter manual
        # view; preserve partial evidence if no authenticated refresh is possible.
        for p in (prior.get(power_key),live_power,prior.get("power")):
            if p and fresh(p):
                try:
                    # Do not let yesterday's window suppress a new publication.
                    if day is None and can_call and (
                            str(p.get("last",""))!=end.isoformat()
                            or not p.get("first")
                            or str(p["first"])>(end-timedelta(days=13)).isoformat()):
                        continue
                    return power_context(p,clock(),day=observed_day),p,False
                except (ValueError,TypeError,KeyError):
                    pass
        if not can_call:raise ValueError("Terna non configurata")
        # Same two endpoints and the same bounded window used by source health.
        from .terna_cache import OBSERVED
        p,queried=OBSERVED.acquire(load_power,*terna,end if day else end-timedelta(days=13),end,now=now)
        return power_context(p,clock(),day=observed_day),p,queried
    def terna_forecast():
        b=prior.get("forward")
        if not b or not fresh(b):
            if not can_call:raise ValueError("Terna non configurata")
            day=now.astimezone(ROME).date()
            b,_=load_forward(*terna,day,day+timedelta(days=1),now,clock=clock)
        result=power_outlook({FORWARD:[b]},clock())
        if not result:raise ValueError("Previsione Terna non disponibile")
        return {**result,"source_url":result["url"],"scope":"Italia elettrica","kind":"forecast",
                "unit":"GWh elettrici/giorno","status":"available","period":result["to"]},b
    if can_call or live_power or prior.get(power_key) or prior.get("power"):tasks["Terna · elettricità"]=terna_actual
    else:out["Terna · elettricità"]=_missing("Terna · elettricità","Credenziali Terna non configurate.")
    if can_call or prior.get("forward"):tasks["Terna · outlook"]=terna_forecast
    else:out["Terna · outlook"]=_missing("Terna · outlook","Credenziali Terna non configurate.")
    if only is not None:
        tasks={name:fn for name,fn in tasks.items() if name in only}
        out={name:item for name,item in out.items() if name in only}
    for name in ("Terna · elettricità","Terna · outlook"):
        if name not in tasks:continue
        at=attempted.get(name)
        if at and timedelta(0)<=now-at<timedelta(minutes=1):
            snapshot=prior.get(power_key if name=="Terna · elettricità" else "forward")
            if not snapshot or not fresh(snapshot):
                tasks.pop(name)
                out[name]=_missing(name,"Aggiornamento appena tentato; riprovare dopo un minuto.")
        elif name in tasks:
            attempted[name]=now
    cache["attempted"]=attempted
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures={name:pool.submit(copy_context().run,fn) for name,fn in tasks.items()}
        for name,future in futures.items():
            try:
                value=future.result()
                if name=="Terna · elettricità":
                    value,snapshot,queried=value
                    cache[power_key]=snapshot
                    from .terna_history import remember_observation
                    remember_observation(state,snapshot,clock())
                    if queried and day is None:power_attempt(state,result=snapshot)
                elif name=="Terna · outlook":
                    value,snapshot=value
                    cache["forward"]=snapshot
                out[name]=value
            except (SourceUnavailable,SourceSchemaError) as error:
                # Record only current-window observations, not historical requests.
                if name=="Terna · elettricità" and day is None:power_attempt(state,error=error)
                # These adapters emit controlled static diagnostics, not raw responses.
                out[name]=_missing(name,str(error))
            except Exception:
                out[name]=_missing(name,"Fonte non disponibile o non validabile; nessuna stima sostitutiva.")
    if only is not None and PRICE in only and PRICE not in out:
        price=out.get(MONTHLY,{}).get("price")
        if price and (day is None or price["period"]==day.replace(day=1).isoformat()):
            out[PRICE]={**price,"grain":"mese","scope":"Italia · riferimento mensile all’ingrosso"}
        else:
            try:
                out[PRICE]=arera_context(load_arera(store),clock(),day=day)
            except (SourceUnavailable,ValueError):
                out[PRICE]=_missing(PRICE,"CMEM,m non disponibile per il periodo richiesto.")
    state[CACHE]=cache
    return {name:out[name] for name in SOURCES if name in out}
