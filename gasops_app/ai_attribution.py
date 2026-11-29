"""Safe, per-run provider attribution; never store keys, URLs, prompts or raw responses."""
import re
from urllib.parse import urlsplit

KEY="ai_provider_trace_v1"
PROVIDERS=("Groq","Gemini","OpenRouter","Ollama locale","Provider remoto")
OUTCOMES=("response","http_error","cooldown","blocked","timeout","connection","invalid_response","cache","rejected")


def provider(config):
    if config.groq:return "Groq"
    if config.local:return "Ollama locale"
    host=urlsplit(config.base_url).hostname
    return {"generativelanguage.googleapis.com":"Gemini","openrouter.ai":"OpenRouter"}.get(host,"Provider remoto")


def safe_model(value):
    return value if isinstance(value,str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,159}",value) and "://" not in value else None


def entry(config,outcome,*,sent=False,http=None,actual=None):
    return {"provider":provider(config),"requested_model":safe_model(config.model),
            "reported_model":safe_model(actual),"outcome":outcome,"sent":bool(sent),
            "http_status":http if type(http) is int and 100<=http<=599 else None}


def record_run(run,reasoner):
    if not callable(getattr(reasoner,"provider_trace",None)):return
    trace=reasoner.provider_trace()
    accepted=run.mode=="LLM-assisted" and bool(run.interpretation)
    run.assumptions[KEY]={"attempts":trace["attempts"],
                          "accepted":trace["last_response"] if accepted else None}


def mode_label(run):
    trace=run.assumptions.get(KEY) or {}
    accepted=trace.get("accepted")
    if run.mode=="LLM-assisted" and run.interpretation:
        if accepted:
            name=accepted["provider"]
            model=accepted.get("reported_model") or accepted.get("requested_model")
            suffix=" · da cache" if accepted["outcome"]=="cache" else ""
            if accepted.get("reported_model") is None and name=="OpenRouter":
                suffix+=" · modello effettivo non dichiarato"
            return "AI · "+name+(" · "+model if model else "")+suffix
        return "AI · "+(run.model or "modello non indicato")+" · provider non registrato"
    if run.assumptions.get("assistant_fast_lookup"):
        return "Dati verificati · risposta diretta"
    return "Calcoli locali · AI non disponibile" if run.mode=="Deterministic fallback" else "Calcoli locali · senza risposta AI"


def attempts_label(run):
    attempts=(run.assumptions.get(KEY) or {}).get("attempts",[])
    labels={"response":"risposta ricevuta","http_error":"errore HTTP","cooldown":"in pausa, nessuna chiamata",
            "blocked":"richiesta bloccata","timeout":"timeout","connection":"connessione non riuscita",
            "invalid_response":"risposta non valida","cache":"cache","rejected":"sintesi respinta dai controlli"}
    if not attempts:return None
    return "Percorso AI: "+" → ".join(a["provider"]+" ("+labels.get(a["outcome"],"esito non indicato")+
        (" "+str(a["http_status"]) if a.get("http_status") and a["outcome"]=="http_error" else "")+")" for a in attempts)
