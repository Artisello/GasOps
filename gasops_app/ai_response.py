"""Bounded evidence projection and structured response validation."""
from decimal import Decimal, InvalidOperation
from datetime import date
import re
from .supervisor import ModelUnavailable
from .models import AGENT_LABELS, Agent

SECTION_TITLES={
    "summary":"In sintesi","market":"Mercato","supply":"Sicurezza delle forniture",
    "balancing":"Bilanciamento e previsioni","risk":"Esposizione e rischi",
    "priorities":"Priorità di verifica","answer":"Risposta","evidence":"Evidenze",
    "limits":"Limiti","next":"Verifiche successive",
}

# Remove redundant navigation/audit fields only; source labels, observation
# periods, units, status, limitations and measurements stay in the payload.
# The original full snapshot remains in Run.assumptions for traceability.
METADATA={"url","source_url","id","provenance","last_observed_values"}

def compact_context(context):
    def compact(value):
        if isinstance(value,dict):
            return {k:compact(v) for k,v in value.items() if k not in METADATA and v is not None}
        if isinstance(value,list):
            return [compact(v) for v in value]
        return value
    return {key:compact(value) for key,value in context.items() if isinstance(value,dict)}


_UNIT=r"(?:€|EUR)\s*/\s*MWh|GWh(?:\s+elettrici)?(?:\s*/\s*(?:giorno(?: gas)?|mese|[dg]))?|TWh|MWh|MW|bcm|Sm[3³]|°\s*C|%|€|EUR"
_CLAIM=re.compile(
    r"(?<![\w.,])(?P<number>[+−-]?(?:\d{1,3}(?:[. \u00a0]\d{3})+(?:,\d+)?|\d+(?:[,.]\d+)?))"
    r"\s*(?P<unit>"+_UNIT+r")(?![\w/])",re.I)
_LOWER_UPPER=re.compile(
    r"\b(?:da|tra|fra)\s+(?P<number>[+−-]?\d+(?:[.,]\d+)?)\s+"
    r"(?:e|a)\s+[+−-]?\d+(?:[.,]\d+)?\s*(?P<unit>"+_UNIT+r")(?![\w/])",re.I)
_SUFFIX_UNITS={"eur_mwh":"€/mwh","temperature_c":"°c","twh":"twh","gwh":"gwh","mwh":"mwh","pct":"%"}
_SEMANTIC_FIELDS={"load":"gwh","wind":"gwh","estimate":"gwh","lower_80":"gwh","upper_80":"gwh"}
_EURO_UNITS={"eur":"€","eur/mwh":"€/mwh"}


def _unit(raw):
    if isinstance(raw,str):
        # The source's period and scope remain independent of the energy unit.
        match=re.match(_UNIT,raw.strip(),re.I)
        if match:
            unit=re.sub(r"\s+","",match[0].lower())
            return "gwh_electric" if unit.startswith("gwhelettrici") else "gwh" if unit.startswith("gwh/") else "sm3" if unit=="sm³" else _EURO_UNITS.get(unit,unit)
    return None


def _decimal_forms(raw):
    text=re.sub(r"\s+","",raw.replace("−","-"))
    if "," in text:
        options=(text.replace(".","").replace(",","."),)
    elif "." in text and re.fullmatch(r"[+-]?\d{1,3}(?:\.\d{3})+",text):
        options=(text,text.replace(".","")) if text.count(".")==1 else (text.replace(".",""),)
    else:
        options=(text,)
    return tuple((Decimal(form),len(form.partition(".")[2])) for form in options)


def _claims(text):
    # Include both ends of the standard Italian range "da x a y UNITÀ".
    for pattern in (_CLAIM,_LOWER_UPPER):
        for match in pattern.finditer(text):
            try:
                yield _unit(match["unit"]),_decimal_forms(match["number"])
            except InvalidOperation:
                continue


def _grain(raw):
    """Normalize documented period labels and energy denominators only."""
    if not isinstance(raw,str):
        return None
    text=re.sub(r"\s+","",raw.casefold())
    if text in ("month","monthly","mese","mensile","gwh/mese","gwhelettrici/mese"):
        return "mese"
    if text in ("day","daily","gas_day","giorno","giornogas","giornaliero","giornaliera",
                "gwh/giorno","gwh/giornogas","gwh/g","gwh/d",
                "gwhelettrici/giorno","gwhelettrici/giornogas","gwhelettrici/g","gwhelettrici/d"):
        return "giorno gas"
    return None


def _measurements(data, inherited=None, grain=None, *, metrics=None):
    """Keep the period denominator attached to each energy value.

    Observation dates do not turn inventories into daily flows. Explicit
    field/metric units override the source's observation frequency.
    """
    if isinstance(data,dict):
        if data.get("status") in ("stale","unavailable","failed"):
            return
        raw_unit=data.get("unit")
        unit=_unit(raw_unit) or inherited
        declared=_grain(data.get("grain"))
        denominator=_grain(raw_unit)
        if grain=="conflict" or declared and denominator and declared!=denominator:
            grain="conflict"
        else:
            grain=denominator or declared or grain
        for key,value in data.items():
            field_unit=next((u for tail,u in _SUFFIX_UNITS.items()
                             if key==tail or key.endswith("_"+tail) or "_"+tail+"_" in key),None)
            if inherited=="%" or key.endswith("_pct"):
                field_unit="%"
            metric=(metrics or {}).get(key)
            field_grain=grain
            if metric is not None:
                field_grain=_grain(metric.unit) if metric.quantity in ("flow","period_total") else None
                if grain and field_grain and grain!=field_grain:
                    field_grain="conflict"
            elif re.search(r"(?:^|_)gwh_[dg](?:_|$)",key):
                field_grain="giorno gas" if grain in (None,"giorno gas") else "conflict"
            elif re.search(r"(?:^|_)gwh_(?:month|mese)(?:_|$)",key):
                field_grain="mese" if grain in (None,"mese") else "conflict"
            elif re.search(r"(?:^|_)(?:inventory|stock|capacity|storage|giacenza|scorte)(?:_|$)",key):
                field_grain=None
            if isinstance(value,(dict,list)):
                yield from _measurements(value,field_unit or unit,field_grain,metrics=metrics)
            elif type(value) in (int,float):
                field_unit=field_unit or _SEMANTIC_FIELDS.get(key) or (unit if key=="value" else None)
                if field_unit=="gwh" and unit=="gwh_electric":field_unit="gwh_electric"
                if field_unit:
                    amount=Decimal(str(value))
                    if amount.is_finite():
                        yield field_unit,amount,field_grain if field_unit in ("gwh","gwh_electric") and field_grain in ("mese","giorno gas") else None
    elif isinstance(data,list):
        for item in data:
            yield from _measurements(item,inherited,grain,metrics=metrics)


def _values(data, inherited=None):
    for unit,amount,_ in _measurements(data,inherited):
        yield unit,amount


def _source_measurements(name,item):
    from .assistant_sources import METRIC_CATALOG, DAILY, MONTHLY, POWER
    family="AGSI+" if name.startswith("AGSI+ ·") or name=="AGSI+ Germania" else name
    # The canonical source IDs supply a denominator even for legacy
    # snapshots lacking a grain; a generic date is not sufficient.
    default="mese" if family==MONTHLY else "giorno gas" if family in (DAILY,*POWER) else None
    metrics={m.field:m for m in METRIC_CATALOG.get(family,())}
    return set(_measurements(item,inherited="gwh_electric" if family in POWER else None,grain=default,metrics=metrics))


def _statement_measurements(text,grain=None):
    for pattern in (_CLAIM,_LOWER_UPPER):
        for match in pattern.finditer(text):
            try:
                unit=_unit(match["unit"])
                explicit=_grain(match["unit"])
                for amount,_ in _decimal_forms(match["number"]):
                    yield unit,amount,(explicit or grain) if unit in ("gwh","gwh_electric") else None
            except InvalidOperation:
                continue


def model_context(context):
    """Expose usable tuples and keep source gaps as metadata only."""
    def usable(value):
        if isinstance(value,dict):
            if re.search(r"\bGME\b|Gestore dei Mercati Energetici",str(value.get("source","")),re.I):
                return None
            # A multi-series snapshot can be available overall while one
            # constituent quote is stale. Filter at the model boundary only.
            if value.get("status") in ("unavailable","stale","failed"):
                keep={"source","scope","status","period","gas_day","grain","unit",
                      "acquired","reason","kind","limitation","definition"}
                return {k:usable(v) for k,v in value.items() if k in keep}
            return {k:item for k,v in value.items() if not re.search(r"\bGME\b|Gestore dei Mercati Energetici",k,re.I) and (item:=usable(v)) is not None}
        if isinstance(value,list):
            return [item for v in value if (item:=usable(v)) is not None]
        return value

    safe={}
    for key,item in compact_context(context).items():
        # GME observations stay in the local view even if another analysis
        # attaches market prices to a Run in the future.
        if re.search(r"\bGME\b|Gestore dei Mercati Energetici",key+" "+str(item.get("source","")),re.I):
            continue
        cleaned=usable(item)
        if cleaned is not None:safe[key]=cleaned
    return safe


def deduplicate_synthesis_evidence(tools,public):
    """Remove only exact redundant evidence from the already safe projection.

    No fuzzy matching, numeric rounding, source merging or truncation. Source
    IDs and the same reduced evidence are used by the prompt and validator.
    Original Run evidence remains untouched.
    """
    from .assistant_sources import MONTHLY,PRICE
    import json
    selected=dict(public)
    monthly=selected.get(MONTHLY)
    price=selected.get(PRICE)
    # Keep both independently dated editions when they differ in any field.
    # Comparing canonical JSON also distinguishes booleans from numbers.
    def key(value):
        return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False)
    if (isinstance(monthly,dict) and isinstance(price,dict)
        and isinstance(monthly.get("price"),dict) and key(monthly["price"])==key(price)):
        # Preserve a missing/stale parent's semantics: a nested price under
        # such a parent is already excluded by model_context.
        selected[MONTHLY]={k:v for k,v in monthly.items() if k!="price"}
    agents={}
    for name,item in tools.items():
        seen=set();sources=[]
        for citation in item.get("sources",[]):
            identity=key(citation)
            if identity not in seen:
                seen.add(identity)
                sources.append(citation)
        agents[name]={**item,"sources":sources} if "sources" in item else dict(item)
    return agents,selected


def _price_family(sentence):
    """Recognize explicit price families; ambiguous combinations fail closed."""
    cmem=bool(re.search(r"\bcmem(?:\s*,\s*m)?\b|\barera\b",sentence,re.I))
    spread=bool(re.search(r"\b(?:differenziale|spread|benchmark)\s+(?:tra\s+)?(?:gnl|lng)\s*(?:[–—/-]|e|rispetto\s+al?)\s*ttf\b",sentence,re.I))
    lng=bool(re.search(r"\b(?:gnl|lng)\b",sentence,re.I))
    ttf=bool(re.search(r"\bttf\b",sentence,re.I))
    psv=bool(re.search(r"\bpsv\b",sentence,re.I))
    local=bool(re.search(r"\b(?:igi|ig\s*index|gme|mgp[- ]gas|mi[- ]gas|pun)\b|prezz\w*\s+(?:medio\s+)?(?:di\s+)?(?:remunerazione|sbilanciamento)",sentence,re.I))
    if local:return "local"
    if psv:
        # A colon after the benchmark name is not necessarily a hub quote.
        # Allow only an explicit CMEM-subject definition followed by one price.
        # The numeric claim still has to match the cited monthly ARERA value.
        definition=re.match(
            r"^\s*(?:il\s+)?cmem\s*,\s*m(?:\s+arera)?\s+"
            r"(?:è\s+(?:la\s+)?|è\s+calcolato\s+come\s+(?:la\s+)?|corrisponde\s+alla\s+)"
            r"media\s+mensile\s+(?:del|dei\s+prezzi\s+del|delle\s+quotazioni\s+del)\s+"
            r"psv\s+day[- ]ahead\s*:\s*",sentence,re.I)
        claims=list(_CLAIM.finditer(sentence))
        monthly_definition=bool(definition and len(claims)==1
            and claims[0].start()==definition.end()
            and re.fullmatch(r"\s*[.!?]?\s*",sentence[claims[0].end():])
            and len(re.findall(r"\bpsv\b",sentence,re.I))==1)
        if not monthly_definition:return "psv"
    if ttf and not spread:return "ttf"
    families=[]
    if cmem:families.append("cmem")
    if spread:families.append("spread")
    elif lng:families.append("lng")
    if len(families)>1:return "ambiguous"
    return families[0] if families else None


def _known_source(ref):
    from .assistant_sources import SOURCE_CATALOG
    if not isinstance(ref,str) or not ref.startswith("src:"):return None
    key=ref[4:]
    if key in SOURCE_CATALOG:return key
    if key.startswith("AGSI+ ·") or key=="AGSI+ Germania":return "AGSI+"
    return None


def _rejection_detail(reason,section,match,*,candidates=(),days=(),months=(),observations=()):
    """Bounded diagnostic derived from recognized fields, not free model prose."""
    from .assistant_sources import METRIC_CATALOG
    unit=_unit(match["unit"])
    grain=_grain(match["unit"])
    known=[{"source":source,"metric":metric.field,"label":metric.label,"unit":metric.unit}
           for source,metric in candidates if metric in METRIC_CATALOG.get(source,())]
    return {"reason":reason,
            "section":section.get("id") if section.get("id") in SECTION_TITLES else "unsectioned",
            "claim_unit":unit,"claim_grain":grain,
            "claim_days":[d.isoformat() for d in (days or ())[:3]],
            "claim_months":[d.isoformat()[:7] for d in (months or ())[:3]],
            "cited_sources":sorted({s for ref in section["references"] if (s:=_known_source(ref))})[:12],
            "candidate_metrics":known[:12],
            "observation_checks":list(observations)[:12]}


def _observation_check(source,metric,raw_period,status):
    # Dates only: do not copy any arbitrary upstream field or raw text.
    try:period=date.fromisoformat(raw_period).isoformat()
    except (ValueError,TypeError):period=None
    return {"source":source,"metric":metric.field,"period":period,"status":status}


def _price_clauses(sentence,matches):
    """Split only independently labelled quotes; leave ambiguous prose closed."""
    if len(matches)<2:return [(sentence,match) for match in matches]
    boundaries=[0]
    for previous,current in zip(matches,matches[1:]):
        between=sentence[previous.end():current.start()]
        for separator in re.finditer(r",\s+|\s+(?:e|mentre|invece|con)\s+",between,re.I):
            boundary=previous.end()+separator.end()
            if _price_family(sentence[boundary:current.start()]):
                boundaries.append(boundary)
                break
        else:return [(sentence,match) for match in matches]
    boundaries.append(len(sentence))
    clauses=[]
    for left,right in zip(boundaries,boundaries[1:]):
        clause=sentence[left:right]
        quotes=[match for match in _CLAIM.finditer(clause) if _unit(match["unit"])=="€/mwh"]
        if len(quotes)!=1 or not _price_family(clause[:quotes[0].start()]):
            return [(sentence,match) for match in matches]
        clauses.append((clause,quotes[0]))
    return clauses


def _verify_labeled_price(sentence,section,public,match,*,shared_days=(),shared_months=()):
    from .assistant_sources import PRICE,ACER,METRIC_CATALOG,metric_value,query_days,query_months
    family=_price_family(sentence)
    if family in ("local","psv","ttf","ambiguous"):
        raise InvalidSynthesis("Indicatore prezzo non verificabile: quotazione diretta PSV/TTF e prezzi GME non sono disponibili nelle evidenze AI; separa gli indicatori.",detail=_rejection_detail("unsupported_price_family_"+family,section,match,days=query_days(sentence),months=query_months(sentence)))
    if not family:return
    source=PRICE if family=="cmem" else ACER
    item=public.get(source,{})
    metrics=METRIC_CATALOG[source]
    if family=="spread":
        metrics=tuple(m for m in metrics if m.field=="benchmark")
    elif family=="lng":
        scope=("nwe" if re.search(r"nord[- ]ovest|\bnwe\b",sentence,re.I) else
               "south" if re.search(r"\bsud\b|\bsouth\b",sentence,re.I) else "eu")
        metrics=tuple(m for m in metrics if m.field==scope)
    candidates=[(source,m) for m in metrics]
    days=query_days(sentence)
    months=query_months(sentence)
    # One date shared by the sentence still constrains every quote. Distinct
    # explicitly dated clauses retain their own source observation periods.
    if not days and not months:days,months=shared_days,shared_months
    def reject(reason,message,checks=()):
        raise InvalidSynthesis(message,detail=_rejection_detail(reason,section,match,
                               candidates=candidates,days=days,months=months,observations=checks))
    if "src:"+source not in section["references"]:
        reject("source_not_cited","Valore non coerente con l’indicatore esplicitamente citato.")
    if family=="cmem" and re.search(r"\bcmem(?:\s*,\s*m)?\s+(?:spot|intraday|giornalier\w*|orar\w*)\b",sentence,re.I):
        reject("period_grain_mismatch","Indicatore prezzo: CMEM,m è mensile, non una quotazione spot o giornaliera.")
    forms=_decimal_forms(match["number"])
    checks=[]
    for metric in metrics:
        value=metric_value(source,item,metric)
        obs=item if source==PRICE else item.get("values",{}).get(metric.field,{})
        period=obs.get("period") or obs.get("gas_day")
        status="value_unavailable" if value is None else "value_mismatch"
        if value is not None and (days or months):
            try:actual=date.fromisoformat(period)
            except (TypeError,ValueError):status="period_mismatch"
            else:
                if days and (len(days)!=1 or actual!=days[0] or source==PRICE and days[0].day!=1):status="period_mismatch"
                if months and (len(months)!=1 or source!=PRICE or actual!=months[0]):status="period_mismatch"
        if status=="value_mismatch" and any(abs(amount-Decimal(str(value)))<=Decimal("0.5").scaleb(-places) for amount,places in forms):
            return
        checks.append(_observation_check(source,metric,period,status))
    reject("price_binding_mismatch","Valore non coerente con l’indicatore esplicitamente citato.",checks)


def verify_price_semantics(sections, public):
    """Reject gas-price figures relabelled as electrical wholesale prices.

    This is a conservative domain guard, not a general semantic proof.
    No electricity-price adapter is currently integrated; Terna's energy
    observations and gas prices cannot substantiate an electricity quote.
    """
    from .assistant_sources import electricity_price_question,query_days,query_months
    for section in sections:
        # Keep decimal points and CMEM,m intact; split only sentence boundaries.
        sentences=re.split(r"(?<=[!?;])\s+|(?<!\bes)(?<!\bad)\.\s+|\n+",section["text"],flags=re.I)
        for sentence in sentences:
            prices=[match for match in _CLAIM.finditer(sentence) if _unit(match["unit"])=="€/mwh"]
            days,months=query_days(sentence),query_months(sentence)
            shared_days=days if len(days)==1 and not months else ()
            shared_months=months if len(months)==1 and not days else ()
            for clause,match in _price_clauses(sentence,prices):
                # A gas quote and a missing electrical quote must be
                # stated separately, regardless of which comes first.
                if electricity_price_question(sentence):
                    raise InvalidSynthesis("Prezzo elettrico non verificabile: le fonti gas non sono quotazioni elettriche.",detail=_rejection_detail("electricity_price_unavailable",section,match))
                _verify_labeled_price(clause,section,public,match,shared_days=shared_days,shared_months=shared_months)
            # A recommendation to use PSV/TTF as an electricity spot
            # price is erroneous even without a numerical claim.
            if electricity_price_question(sentence) and re.search(r"\b(?:psv|ttf|cmem)\b",sentence,re.I):
                if re.search(r"\b(?:esempio|es\.|consulta\w*|utilizz\w*|accedere|occorre|serve|usare)\b",sentence,re.I) and not re.search(r"\b(?:non|invece|distint\w*|gas naturale)\b",sentence,re.I):
                    raise InvalidSynthesis("PSV, TTF e CMEM,m non sono fonti dei prezzi elettrici.")


def verify_metric_bindings(sections, public):
    """Check explicit metric/value phrases, not just numbers sharing a unit.

    Deliberately narrow grammar: only direct labelled observations from public
    sources. Complex agent calculations and ambiguous prose still go through
    the existing numeric checks. No extra inference call.
    """
    from .assistant_sources import METRIC_CATALOG, metric_value, ACER, PRICE, query_days, query_months
    for section in sections:
        refs=[ref for ref in section["references"] if ref.startswith("src:")]
        if not refs or len(refs)!=len(section["references"]):
            continue
        text=section["text"]
        for match in _CLAIM.finditer(text):
            prefix=text[max(0,match.start()-150):match.start()]
            unit=_unit(match["unit"])
            candidates=[]
            for source,metrics in METRIC_CATALOG.items():
                for metric in metrics:
                    if not metric.aliases or _unit(metric.unit)!=unit:
                        continue
                    pattern=r"(?<!\w)(?:"+"|".join(re.escape(a) for a in metric.aliases)+r")\s*(?:(?:è|sono)\s*(?:pari\s+a\s*)?|[:=])?\s*$"
                    label=re.search(pattern,prefix,re.I)
                    if label:
                        # Changes and comparisons are not absolute observations.
                        if re.search(r"(?:variazione|aumento|incremento|calo|diminuzione|differenza)\s+(?:del(?:la|le|lo)?|di|dei)\s*$",prefix[:label.start()],re.I):
                            continue
                        candidates.append((source,metric))
            if not candidates:
                continue
            try:
                forms=_decimal_forms(match["number"])
            except InvalidOperation:
                continue
            # Bind a single explicit period to a single directly labelled
            # quantity in the same clause. Multi-claim comparisons are left
            # to the existing deterministic comparison path.
            bounds=[0]+[m.end() for m in re.finditer(r"(?<=[.!?;])\s+|\n+",text)]+[len(text)]
            left=max(b for b in bounds if b<=match.start())
            right=min(b for b in bounds if b>=match.end())
            clause=text[left:right]
            days=query_days(clause)
            months=query_months(clause)
            single=len(list(_CLAIM.finditer(clause)))==1
            period=days[0] if single and days and len(days)==1 and not months else None
            month=months[0] if single and not days and len(months)==1 else None
            values=[]
            checks=[]
            for source,metric in candidates:
                for ref in refs:
                    key=ref[4:]
                    if key==source or source=="AGSI+" and (key.startswith("AGSI+ ·") or key=="AGSI+ Germania"):
                        item=public.get(key,{})
                        # Bind the explicit Italian storage label to a known Italian scope.
                        if source=="AGSI+" and re.search(r"\briempimento degli stoccaggi italiani\s*(?:(?:è|sono)\s*(?:pari\s+a\s*)?|[:=])?\s*$",prefix,re.I):
                            if str(item.get("scope","")).casefold() not in ("it","italia","italy"):
                                checks.append(_observation_check(source,metric,None,"scope_mismatch"))
                                continue
                        observation=item.get("values",{}).get(metric.field,{}) if source==ACER else item
                        raw=observation.get("period") or observation.get("gas_day")
                        if period or month:
                            try:
                                actual=date.fromisoformat(raw)
                            except (ValueError,TypeError):
                                checks.append(_observation_check(source,metric,raw,"period_mismatch"))
                                continue
                            # CMEM,m and Eurostat monthly values are not daily quotes.
                            monthly=source==PRICE or _grain(metric.unit)=="mese" or _grain(item.get("grain"))=="mese"
                            if (period and actual!=period or period and monthly and period.day!=1 or month and (not monthly or actual!=month)):
                                checks.append(_observation_check(source,metric,raw,"period_mismatch"))
                                continue
                        value=metric_value(source,item,metric)
                        if value is not None:
                            values.append(Decimal(str(value)))
                        checks.append(_observation_check(source,metric,raw,"value_unavailable" if value is None else "value_mismatch"))
            if not any(abs(amount-value)<=Decimal("0.5").scaleb(-places)
                       for value in values for amount,places in forms):
                raise InvalidSynthesis("Valore non associabile all’indicatore esplicitamente citato.",detail=_rejection_detail("metric_binding_mismatch" if checks else "source_not_cited",section,match,candidates=candidates,days=days,months=months,observations=checks))


def verify_event_semantics(sections, public):
    """Reject explicit claims of zero actual events based on notice copies."""
    if not any(key in public for key in ("IIP","ENTSOG · rete italiana")):
        return
    for section in sections:
        # Keep this narrow: "nessun evento documentato" and explicit limits
        # are valid, unlike a categorical count of actual active outages.
        for sentence in re.split(r"(?<=[.!?;])\s+|\n+|\b(?:ma|però|tuttavia)\b",section["text"],flags=re.I):
            if re.search(r"\b(?:non\s+(?:è|sono|si\s+può|possiamo)|non\s+dimostra|non\s+significa|non\s+implica|non\s+prova|non\s+equivale)\b",sentence,re.I):
                # Do not exempt the specific categorical phrase "non ci sono".
                if not re.search(r"\bnon\s+ci\s+sono\b",sentence,re.I):
                    continue
            if re.search(r"\b(?:zero|0|nessun[oa]?|assenza\s+di|non\s+ci\s+sono)\s+(?:eventi?\s+attiv[io]|indisponibilit[aà]|interruzion[ei]|manutenzion[ei])\b",sentence,re.I):
                if not re.search(r"\b(?:eventi?\s+attiv[io]|indisponibilit[aà]|interruzion[ei]|manutenzion[ei])\s+(?:documentat\w*|rilevat\w*|restituit\w*|segnalat\w*|registrat\w*)\s+(?:nella|nelle|dal|dalla|dalle|nei|nel)\b",sentence,re.I):
                    raise InvalidSynthesis("La copertura degli avvisi non dimostra l’assenza di eventi o indisponibilità.")


NONOBSERVED_KINDS={"forecast","estimated","simulation","synthetic"}


def nonobserved_kind(ref,public):
    if ref.startswith("src:"):
        kind=str(public.get(ref[4:],{}).get("kind","")).casefold()
        return kind if kind in NONOBSERVED_KINDS else None
    if ref==Agent.FORECAST.value:return "forecast"
    if ref==Agent.SCENARIO.value:return "simulation"
    return None


def verify_observation_semantics(sections,tools,public,measurements):
    """Conservative guard for explicit observed claims, including mixed citations.

    A forecast citation cannot be made observational by adding an unrelated
    observed source. Numerical support alone is not general semantic proof.
    """
    for section in sections:
        refs=section["references"]
        blocked={ref:kind for ref in refs if (kind:=nonobserved_kind(ref,public))}
        if not blocked:continue
        observed=set().union(*(measurements.get(ref,set()) for ref in refs if ref not in blocked))
        for match in _CLAIM.finditer(section["text"]):
            prefix=section["text"][max(0,match.start()-120):match.start()]
            if not re.search(r"\b(?:consum[oi]|preliev[oi]|domanda|carico|produzione|valore)\s+(?:effettiv[oaie]|osservat[oaie]|consuntiv[oaie]|real[ei])\s*(?:(?:è|sono)\s*(?:pari\s+a\s*)?|[:=])?\s*$",prefix,re.I):
                continue
            unit,grain=_unit(match["unit"]),_grain(match["unit"])
            try:forms=_decimal_forms(match["number"])
            except InvalidOperation:continue
            if any(u==unit and (not grain or g==grain) and
                   any(abs(amount-value)<=Decimal("0.5").scaleb(-places) for amount,places in forms)
                   for u,value,g in observed):continue
            detail=_rejection_detail("nonobserved_claim",section,match)
            detail["nonobserved_kinds"]=sorted(set(blocked.values()))
            detail["cited_agents"]=sorted({ref for ref in refs if ref in {a.value for a in Agent}})[:12]
            detail["observational_numeric_support"]=False
            raise InvalidSynthesis("Una previsione o simulazione non è un’osservazione consuntiva.",detail=detail)


def verify_measurements(sections, tools, public):
    """Check unit-bearing figures against the sources cited in each section."""
    verify_price_semantics(sections,public)
    verify_event_semantics(sections,public)
    verify_metric_bindings(sections,public)
    measurements={"src:"+name:_source_measurements(name,item) for name,item in public.items()}
    for agent,item in tools.items():
        if item.get("status") not in ("completed","review"):
            continue
        grain=_grain(item.get("grain")) if agent in (Agent.MARKET.value,Agent.FORECAST.value) else None
        values=set(_statement_measurements(item["summary"],grain))
        # Supporting excerpts may contain quantities of different frequencies;
        # only an explicit denominator in the excerpt can qualify them.
        for ref in item.get("sources",[]):
            values.update(_statement_measurements(ref["support"]))
        values.update(_measurements(item.get("projection",{}),grain=grain))
        measurements[agent]=values
    verify_observation_semantics(sections,tools,public,measurements)
    for section in sections:
        allowed=set().union(*(measurements.get(ref,set()) for ref in section["references"]))
        for pattern in (_CLAIM,_LOWER_UPPER):
            for match in pattern.finditer(section["text"]):
                unit=_unit(match["unit"])
                grain=_grain(match["unit"])
                try:
                    forms=_decimal_forms(match["number"])
                except InvalidOperation:
                    continue
                matching={(u,value,g) for u,value,g in allowed if u==unit and
                          any(abs(amount-value)<=Decimal("0.5").scaleb(-places) for amount,places in forms)}
                if not matching:
                    raise InvalidSynthesis("La sintesi riporta un valore o un’unità non riscontrabili nelle fonti citate.",detail=_rejection_detail("value_or_unit_mismatch",section,match))
                if unit in ("gwh","gwh_electric") and grain and not any(g==grain for _,_,g in matching):
                    raise InvalidSynthesis("La sintesi confonde una quantità giornaliera e mensile.",detail=_rejection_detail("period_grain_mismatch",section,match))


class InvalidSynthesis(ModelUnavailable):
    """Recoverable format failure; never include raw model output."""
    def __init__(self,message,*,detail=None):
        super().__init__(message)
        self.detail=detail


def reference_index(agents, public):
    # Short identifiers reduce copying mistakes and output tokens. Canonical
    # identifiers remain stable in exports and stored runs.
    codes={f"A{i}":ref for i,ref in enumerate(agents,1)}
    codes.update({f"S{i}":"src:"+key for i,key in enumerate(public,1)})
    aliases={}
    def add(label,ref):
        if isinstance(label,str) and label.strip():
            aliases.setdefault(label.strip().casefold(),set()).add(ref)
    for code,ref in codes.items():
        add(code,ref);add(ref,ref)
    for key,value in public.items():
        ref="src:"+key
        add(key,ref)
        add(value.get("source"),ref)
    return codes,{key:next(iter(refs)) for key,refs in aliases.items() if len(refs)==1}


def briefing_schema(codes,ids,*,repair=False):
    """Constrain generation to the exact evidence and sections of this run."""
    references={"type":"array","items":{"type":"string","enum":list(codes)}}
    def obj(properties):
        return {"type":"object","properties":properties,"required":list(properties),
                "additionalProperties":False}
    if repair:
        schema=obj({"interpretation":{"type":"string"},"references":references})
    else:
        section=obj({"id":{"type":"string","enum":list(ids)},
                     "text":{"type":"string"},"references":references})
        schema=obj({"sections":{"type":"array","items":section}})
    return {"type":"json_schema","json_schema":{"name":"igor_grounded_briefing",
                                                "strict":True,"schema":schema}}


def normalize_references(raw, aliases):
    if isinstance(raw,str):
        raw=[raw]
    if not isinstance(raw,list) or not 1<=len(raw)<=64:
        raise InvalidSynthesis("Riferimenti della sintesi AI mancanti o non validi.")
    refs=[]
    for ref in raw:
        resolved=aliases.get(ref.strip().casefold()) if isinstance(ref,str) else None
        if resolved is None:
            raise InvalidSynthesis("La sintesi contiene riferimenti non verificabili.")
        if resolved not in refs:refs.append(resolved)
    return refs


def parse_sections(raw, ids, agents, sources, limit, *, aliases=None):
    if aliases is None:
        aliases={ref.casefold():ref for ref in (*agents,*sources)}
    if not isinstance(raw,list) or not 1<=len(raw)<=len(ids):
        raise InvalidSynthesis("Numero o formato delle sezioni AI non valido.")
    names={key.casefold():key for key in ids}
    names.update({SECTION_TITLES[key].casefold():key for key in ids})
    sections=[];seen=set();size=0
    for item in raw:
        if not isinstance(item,dict):
            raise InvalidSynthesis("Formato della sezione AI non valido.")
        label=item.get("id")
        key=names.get(label.strip().casefold()) if isinstance(label,str) else None
        content=item.get("text")
        if key is None or key in seen:
            raise InvalidSynthesis("Sezione AI sconosciuta o duplicata.")
        if not isinstance(content,str) or not content.strip():
            raise InvalidSynthesis("Testo della sezione AI mancante.")
        # Strip only redundant, exact section headings (not substantive text).
        prefix=[SECTION_TITLES[key],key]
        if key=="summary":prefix+=["Conclusioni","Executive summary"]
        if key=="supply":prefix+=["Offerta"]
        if key=="balancing":prefix+=["Bilanciamento"]
        if key=="risk":prefix+=["Rischio"]
        content=content.strip()
        clean=re.sub(r"^(?:"+"|".join(re.escape(x) for x in prefix)+r")\s*:\s*","",content,count=1,flags=re.I)
        if clean.strip():content=clean
        size+=len(content.strip())
        if size>limit:
            raise InvalidSynthesis("Sintesi AI troppo lunga.")
        refs=normalize_references(item.get("references"),aliases)
        seen.add(key)
        sections.append({"id":key,"text":content.strip(),"references":refs})
    # Accept formatting differences without altering the interpretation.
    # In particular, source-only sections and a missing optional introduction
    # do not justify discarding otherwise attributable content.
    sections.sort(key=lambda item:ids.index(item["id"]))
    refs=list(dict.fromkeys(ref for item in sections for ref in item["references"]))
    return sections,refs


def reference_labels(run,references):
    public=run.assumptions.get("public_operational_context") or {}
    labels=[]
    for ref in references:
        if ref.startswith("src:"):
            item=public.get(ref[4:],{})
            label=str(item.get("source",ref[4:]))
            period=item.get("gas_day") or item.get("period") or item.get("acquired")
            if period:label+=" · "+str(period)[:10] if not item.get("period") else " · "+str(period)
            if item.get("status") in ("stale","unavailable"):
                label+=" · "+("non recente" if item["status"]=="stale" else "non disponibile")
        else:
            try:
                agent=Agent(ref)
                label=AGENT_LABELS[agent]
            except (ValueError,KeyError):continue
            result=run.results.get(agent)
            if result and agent in (Agent.MARKET,Agent.FORECAST,Agent.QUALITY):
                docs=list(dict.fromkeys(cite.document for cite in result.evidence))
                if docs:label+=" ("+"; ".join(docs)+")"
        if label not in labels:labels.append(label)
    return labels
