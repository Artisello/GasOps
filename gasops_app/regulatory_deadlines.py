"""Dated public-source calendar, not a compliance determination or live feed."""
from dataclasses import dataclass,asdict
from datetime import date,datetime,timedelta
from .data import ROME

SNAM_PDF="https://www.snam.it/content/dam/snam/news-commerciale-assets/it/2026/Tempistiche%20Sessione%20di%20Aggiustamento%20Annuale%202026.pdf"
SNAM_NEWS="https://www.snam.it/en/our-businesses/news.html"
ARERA_CONSULTATION="https://www.arera.it/atti-e-provvedimenti/dettaglio/25/306-25"
CHECKED=date(2026,11,29)
REVIEW_DAYS=14
LIMITATION=("Calendario informativo delle pubblicazioni esaminate, non elenco completo degli obblighi. "
            "Nessuna attestazione di vigenza, applicabilità, adempimento, ritardo o pagamento. "
            "Verificare eventuali proroghe e aggiornamenti sulla fonte ufficiale.")

@dataclass(frozen=True)
class Deadline:
    id:str
    due:date
    actor:str
    activity:str
    competence:str
    kind:str
    source_title:str
    source_url:str
    published:date
    checked:date
    location:str
    note:str=""

def _snam(id,day,actor,activity,location,note=""):
    return Deadline(id,date.fromisoformat(day),actor,activity,"2025","operator_calendar",
                    "Snam · Sessione di Aggiustamento Annuale 2026",SNAM_PDF,date(2026,10,6),
                    CHECKED,"PDF p. 2 · "+location,note)

CATALOG=(
    _snam("snam-2026-annual-physical-initial","2026-10-15","Snam","Esiti fisici iniziali","fase 1"),
    _snam("snam-2026-annual-points","2026-10-22","UdB","Segnalazione dei punti","fase 2 · cap. 9 §5 punto 2",
          "Il calendario indica che le segnalazioni oltre termine non sono accettate."),
    _snam("snam-2026-annual-corrections","2026-11-15","UdB","Richieste di rettifica","fase 3 · procedura 496/2022/R/gas",
          "Il calendario indica che le richieste oltre termine non sono accettate."),
    _snam("snam-2026-annual-physical-final","2026-12-15","Snam","Esiti fisici definitivi","fase 4",
          "Non è una scadenza di liquidazione economica."),
    Deadline("arera-306-2025-comments",date(2025,7,18),"Interessati","Termine osservazioni sul documento di consultazione",
             "2025","consultation","ARERA · 306/2025/R/gas",ARERA_CONSULTATION,date(2025,7,3),CHECKED,
             "Scheda provvedimento / elenco consultazioni",
             "Termine della consultazione, non scadenza di settlement. Le proposte non sono obblighi vigenti."),
)

def calendar(now,*,horizon_days=30,entries=CATALOG):
    if not isinstance(now,datetime) or now.utcoffset() is None:raise ValueError("Timestamp con fuso richiesto")
    if type(horizon_days) is not int or not 1<=horizon_days<=365:raise ValueError("Orizzonte non valido")
    today=now.astimezone(ROME).date()
    rows=[];seen=set()
    for e in entries:
        if e.id in seen:raise ValueError("Identificativo duplicato")
        seen.add(e.id)
        if e.kind not in ("operator_calendar","consultation"):raise ValueError("Classificazione non supportata")
        if e.published>e.checked or e.published>e.due:raise ValueError("Cronologia fonte non valida")
        # Never backdate a calendar that was first reviewed after the requested instant.
        if e.checked>today:continue
        days=(e.due-today).days
        age=(today-e.checked).days
        review=age>REVIEW_DAYS
        timing="past" if days<0 else "today" if days==0 else "within_7d" if days<=7 else "upcoming" if days<=horizon_days else "later"
        row={**asdict(e),"due":e.due.isoformat(),"published":e.published.isoformat(),"checked":e.checked.isoformat(),
             "days_remaining":days,"timing":timing,"review_required":review,"source_age_days":age,
             "next_review":(e.checked+timedelta(days=REVIEW_DAYS+1)).isoformat(),
             "completion":"unknown","legal_applicability":"not_certified"}
        rows.append(row)
    rows.sort(key=lambda r:(r["kind"]!="operator_calendar",r["due"],r["id"]))
    due=[r for r in rows if r["kind"]=="operator_calendar" and 0<=r["days_remaining"]<=horizon_days]
    return {"version":1,"as_of":now.isoformat(),"local_date":today.isoformat(),"horizon_days":horizon_days,
            "source_review_days":REVIEW_DAYS,"rows":rows,"upcoming_count":len(due),
            "upcoming_review_required":sum(r["review_required"] for r in due),
            "next_operator_date":min((r["due"] for r in rows if r["kind"]=="operator_calendar" and r["days_remaining"]>=0),default=None),
            "limitation":LIMITATION,"coverage_complete":False,"automatic_updates":False}
