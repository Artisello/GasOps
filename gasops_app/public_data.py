"""Download con validazione, cache SQLite e fallback all'ultima copia verificata."""

from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from math import ceil
import logging
from dataclasses import is_dataclass, fields, replace
import json
from typing import TypeVar

import requests

from .models import utc_now
from .store import Store

T = TypeVar("T")
LOG = logging.getLogger(__name__)
_NETWORK_ALLOWED = ContextVar("gasops_network_allowed", default=True)
VALIDATION_ERRORS = (ValueError, TypeError, KeyError, IndexError, OverflowError)


class SourceSchemaError(ValueError):
    """Controlled validation detail; messages must be static and contain no raw data."""
    def __init__(self, message="", *, code=None):
        super().__init__(message)
        self.diagnostic_code=code


class SourceUnavailable(RuntimeError):
    """La fonte non ha restituito dati validi e la cache non è utilizzabile."""
    def __init__(self, message="", *, code=None, http_status=None, retry_after_seconds=None):
        super().__init__(message)
        self.diagnostic_code=code
        self.http_status=http_status
        self.retry_after_seconds=retry_after_seconds


class NoObservation(SourceSchemaError):
    """Structurally valid response without a usable observation."""


class SourceNoObservation(SourceUnavailable):
    """The provider responded, but no usable observation was returned."""


DIAGNOSTIC_CODES=frozenset(("rate_limit","access_denied","timeout","connection","http_error",
                            "validation_or_unavailable","no_observation","deferred","unknown",
    "invalid_json","invalid_encoding","redirect_blocked","response_too_large","provider_error",
    "schema_missing_field","schema_invalid_shape","pagination_incomplete","pagination_invalid","pagination_metadata_missing",
    "record_count_mismatch","scope_mismatch","period_mismatch","invalid_date","invalid_status",
    "invalid_number","conflicting_records","credentials_missing","invalid_request"))


def acquisition_error_code(error):
    """Classify controlled errors; never return arbitrary message text."""
    if isinstance(error,SourceNoObservation):return "no_observation"
    code=getattr(error,"diagnostic_code",None)
    if isinstance(code,str) and code in DIAGNOSTIC_CODES:return code
    if isinstance(error,json.JSONDecodeError):return "invalid_json"
    if isinstance(error,UnicodeError):return "invalid_encoding"
    if isinstance(error,requests.Timeout):return "timeout"
    if isinstance(error,requests.ConnectionError):return "connection"
    status=getattr(error,"status",None)
    if isinstance(error,requests.HTTPError) and error.response is not None:
        status=error.response.status_code
    if status==429:return "rate_limit"
    if status in (401,403):return "access_denied"
    if type(status) is int:return "http_error"
    if isinstance(error,requests.RequestException):return "connection"
    # Only controlled adapter messages can supply textual error codes.
    if isinstance(error,(SourceUnavailable,SourceSchemaError,str)):
        reason=str(error).casefold()
        if "http 429" in reason or "limite richieste" in reason:return "rate_limit"
        if any(v in reason for v in ("http 401","http 403","accesso gie negato")):return "access_denied"
        if "tempo di risposta" in reason or "timeout" in reason:return "timeout"
        if "connessione" in reason:return "connection"
        if "http " in reason:return "http_error"
    return "validation_or_unavailable"


def safe_http_status(value):
    return value if type(value) is int and 100<=value<=599 else None


def _retry_seconds(value):
    return value if type(value) is int and 0 <= value <= 999_999_999 else None


def _retry_after(response):
    raw=getattr(response,"headers",{}).get("Retry-After","").strip()
    if raw.isascii() and raw.isdecimal() and len(raw)<=9:
        return int(raw)
    try:
        until=parsedate_to_datetime(raw)
        return _retry_seconds(max(0,ceil((until-utc_now()).total_seconds())))
    except (TypeError,ValueError,OverflowError):
        return None


def acquisition_diagnostic_fields(error):
    status=getattr(error,"http_status",None) or getattr(error,"status",None)
    delay=_retry_seconds(getattr(error,"retry_after_seconds",None))
    if isinstance(error,requests.HTTPError) and error.response is not None:
        status=error.response.status_code
        if status in (429,503):
            delay=_retry_after(error.response)
    result={"reason_code":acquisition_error_code(error),"http_status":safe_http_status(status)}
    if delay is not None:result["retry_after_seconds"]=delay
    return result


def refresh_diagnostic_fields(result):
    code=result.get("refresh_reason_code")
    detail={"reason_code":code if isinstance(code,str) and code in DIAGNOSTIC_CODES else acquisition_error_code(result.get("refresh_error","")),
            "http_status":safe_http_status(result.get("refresh_http_status"))}
    delay=_retry_seconds(result.get("refresh_retry_after_seconds"))
    if delay is not None:detail["retry_after_seconds"]=delay
    return detail


def network_allowed():
    return _NETWORK_ALLOWED.get()


@contextmanager
def cached_only(enabled=True):
    """Request-local read policy; never changes another visitor's acquisition."""
    token = _NETWORK_ALLOWED.set(_NETWORK_ALLOWED.get() and not enabled)
    try:
        yield
    finally:
        _NETWORK_ALLOWED.reset(token)


def retrieve(
    store: Store,
    *,
    key: str,
    name: str,
    url: str,
    parse: Callable[..., T],
    ttl: timedelta,
    params: dict | None = None,
    refresh: bool = False,
    attempts: int = 2,
    headers: dict | None = None,
    timeout: tuple[float, float] = (3, 5),
    diagnostics: bool = False,
    max_bytes: int = 1_000_000,
    publication: str | None = None,
    cache_result=None,
) -> T:
    now = utc_now()
    existing = store.cached(key)
    if existing and not refresh:
        try:
            cached_at = datetime.fromisoformat(existing[0])
            if publication and cached_at.utcoffset() is not None and cached_at <= now:
                from .publication_refresh import reusable
                parsed = parse(existing[1], cached_at, cached=True)
                if reusable(publication, parsed, cached_at, now, ttl):
                    return parsed
            elif not publication and timedelta(0) <= now - cached_at < ttl:
                return parse(existing[1], cached_at, cached=True)
        except VALIDATION_ERRORS:
            LOG.warning("Cache non valida per %s", name)

    if not _NETWORK_ALLOWED.get():
        if existing:
            try:
                at = datetime.fromisoformat(existing[0])
                if at.utcoffset() is not None and at <= now:
                    return parse(existing[1], at, cached=True)
            except VALIDATION_ERRORS:
                pass
        raise SourceUnavailable(name + ": nessuna copia valida. Usa Aggiorna dati per consultare la fonte.")

    reason = "nessun dato verificato"
    detail = {"reason_code":"validation_or_unavailable","http_status":None}
    for attempt in range(attempts):
        try:
            # Never forward API credentials to a redirect target.
            secure = {"headers": headers, "allow_redirects": False} if headers else {}
            with requests.get(url, params=params, timeout=timeout, stream=True, **secure) as response:
                if headers and 300 <= response.status_code < 400:
                    raise SourceSchemaError("Redirect autenticato non consentito",code="redirect_blocked")
                response.raise_for_status()
                body = bytearray()
                for part in response.iter_content(chunk_size=16_384):
                    body.extend(part)
                    if len(body) > max_bytes:
                        raise SourceSchemaError("Risposta superiore al limite di dimensione",code="response_too_large")
            text = body.decode("utf-8-sig")
            result = parse(text, now)
        except NoObservation:
            # A validated empty publication is not a transport failure, and
            # must never overwrite a previously usable raw response.
            if existing:
                try:
                    at=datetime.fromisoformat(existing[0])
                    if at.utcoffset() is not None and at<=now:
                        result=parse(existing[1],at,cached=True)
                        if diagnostics and isinstance(result,dict):
                            return {**result,"no_observation":True,"attempted_at":now.isoformat()}
                except VALIDATION_ERRORS:
                    pass
            raise SourceNoObservation(name+": nessuna osservazione utilizzabile restituita.") from None
        except (requests.RequestException, *VALIDATION_ERRORS) as error:
            detail=acquisition_diagnostic_fields(error)
            # Do not expose URLs, response bodies, credentials, or raw exceptions.
            if isinstance(error, requests.Timeout):
                reason = "tempo di risposta superato"
            elif isinstance(error, requests.HTTPError):
                status = error.response.status_code if error.response is not None else None
                reason = f"HTTP {status}" if status is not None else "errore HTTP"
            elif isinstance(error, requests.RequestException):
                reason = "errore di connessione"
            elif isinstance(error, json.JSONDecodeError):
                reason = "risposta non JSON"
            elif isinstance(error, SourceSchemaError):
                reason = str(error).rstrip(".")
            else:
                reason = "dati assenti o schema non valido"
            LOG.warning("%s: tentativo %s fallito (%s)", name, attempt + 1, reason)
            if "retry_after_seconds" in detail or detail["http_status"] in (400,401,403,404,405,410,422,429):
                # Repeating the same rejected request cannot repair credentials,
                # parameters or a quota. Keep the valid cache and allow recovery.
                break
            continue
        (cache_result or store.cache)(key, now.isoformat(), text)
        return result

    if existing:
        try:
            result = parse(existing[1], datetime.fromisoformat(existing[0]), cached=True, failed=True)
            # Diagnostics contain controlled messages only, never response bodies or credentials.
            if diagnostics and isinstance(result, dict):
                return {**result, "refresh_error": reason, "refresh_reason_code":detail["reason_code"],
                        "refresh_http_status":detail["http_status"],
                        "refresh_retry_after_seconds":detail.get("retry_after_seconds")}
            if diagnostics and is_dataclass(result) and {"refresh_reason_code","refresh_http_status"}<={f.name for f in fields(result)}:
                extra={"refresh_retry_after_seconds":detail.get("retry_after_seconds")} if hasattr(result,"refresh_retry_after_seconds") else {}
                return replace(result,refresh_reason_code=detail["reason_code"],refresh_http_status=detail["http_status"],**extra)
            return result
        except VALIDATION_ERRORS:
            LOG.warning("Nessuna cache verificata per %s", name)

    if diagnostics:
        raise SourceUnavailable(f"{name}: {reason}.",code=detail["reason_code"],http_status=detail["http_status"],
                                retry_after_seconds=detail.get("retry_after_seconds"))
    raise SourceUnavailable(f"{name} non disponibile. Puoi riprovare o aprire l’archivio JRC o i dati di esempio.")
