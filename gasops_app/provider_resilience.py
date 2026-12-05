"""Bounded in-process Groq cooldown and session-local validated synthesis cache."""
from collections import OrderedDict
from hashlib import sha256
import math
import re
from threading import Lock
from time import monotonic

_MAX_KEYS=128
_MAX_WAIT=86400
_DEFAULT_WAIT=60
_lock=Lock()
_state=OrderedDict()


def identity(config):
    # Never expose credentials, even in diagnostics; state is process-local.
    return sha256((config.base_url+"\0"+(config.api_key or "")+"\0"+config.model).encode()).hexdigest()


def duration(value):
    """Groq reset durations, e.g. 2m59.56s; Retry-After is seconds."""
    if not isinstance(value,str) or len(value)>64:return None
    value=value.strip()
    if re.fullmatch(r"\d+(?:\.\d+)?",value):
        seconds=float(value)
    else:
        match=re.fullmatch(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+(?:\.\d+)?)s)?",value)
        if not match or not any(match.groups()):return None
        h,m,s=match.groups()
        seconds=int(h or 0)*3600+int(m or 0)*60+float(s or 0)
    return min(_MAX_WAIT,math.ceil(seconds)) if math.isfinite(seconds) else None


def _count(value):
    if not isinstance(value,str) or not re.fullmatch(r"\d{1,12}",value.strip()):return None
    return int(value)


def snapshot(config,now=None):
    now=monotonic() if now is None else now
    with _lock:
        item=_state.get(identity(config))
        if not item:return {}
        if now>=item["expires"]:
            _state.pop(identity(config),None)
            return {}
        token_reset=item.get("tokens_until")
        return {"cooldown_seconds":max(0,math.ceil(item["until"]-now)),
                "remaining_requests":item["requests"],"remaining_tokens":item["tokens"] if token_reset is None or now<token_reset else None,
                "token_reset_seconds":max(0,math.ceil(token_reset-now)) if token_reset is not None else None,
                "header_age_seconds":max(0,math.floor(now-item["at"]))}


def observe(config,status,headers,now=None):
    if not config.groq and status!=429:return
    now=monotonic() if now is None else now
    headers={str(k).lower():v for k,v in (headers or {}).items()}
    requests=_count(headers.get("x-ratelimit-remaining-requests")) if config.groq else None
    tokens=_count(headers.get("x-ratelimit-remaining-tokens")) if config.groq else None
    token_reset=duration(headers.get("x-ratelimit-reset-tokens")) if config.groq else None
    retry=duration(headers.get("retry-after"))
    resets=[]
    for remaining,key in ((requests,"requests"),(tokens,"tokens")):
        if remaining==0:
            reset=duration(headers.get("x-ratelimit-reset-"+key))
            if reset is not None:resets.append(reset)
    if status==429:
        wait=max([retry if retry is not None else _DEFAULT_WAIT,*resets,1])
    elif status==200 and resets:
        wait=max(resets)
    else:
        wait=0
    if status not in (200,429) or (status==200 and requests is None and tokens is None):return
    key=identity(config)
    with _lock:
        old=_state.get(key,{})
        # A concurrent success must not erase a known provider cooldown.
        until=max(now+wait,old.get("until",now))
        _state[key]={"until":until,"expires":max(until,now+300),"at":now,
                     "requests":requests,"tokens":tokens,"tokens_until":now+token_reset if token_reset is not None else None}
        _state.move_to_end(key)
        while len(_state)>_MAX_KEYS:_state.popitem(last=False)


class SynthesisCache:
    """Only accepted textual synthesis responses; never shared across sessions."""
    def __init__(self):
        self.items=OrderedDict()

    def get(self,key,now=None):
        now=monotonic() if now is None else now
        item=self.items.get(key)
        if item is None:return None
        at,content=item
        if not 0<=now-at<300:
            self.items.pop(key,None)
            return None
        self.items.move_to_end(key)
        return content

    def put(self,key,content,now=None):
        if not isinstance(content,str) or len(content)>24000:return
        now=monotonic() if now is None else now
        self.items[key]=(now,content)
        self.items.move_to_end(key)
        while len(self.items)>8:self.items.popitem(last=False)
