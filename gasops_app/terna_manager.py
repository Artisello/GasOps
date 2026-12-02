"""Bronze quota guard with host-local SQLite accounting and RAM tokens."""
from collections import deque
from contextlib import contextmanager
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from hashlib import sha256
from math import ceil, isfinite
import os
from threading import RLock
from time import monotonic, sleep

from .public_data import SourceUnavailable
from .terna_quota import QuotaLedger

DAILY_LIMIT = 270
WINDOW = 86400
MIN_SPACING = 1.1
MIN_COOLDOWN = 60


def enabled():
    from .access import profile, PRIVATE_DEMO, PRIVATE
    return profile() in (PRIVATE_DEMO, PRIVATE) or os.getenv("GASOPS_TERNA_MANAGER_ENABLED") == "1"


def credential_key(client, secret):
    # Internal cache/archive namespace only; never logged or exported.
    return sha256((str(len(client)) + ":" + client + secret).encode()).digest()


class TernaManager:
    def __init__(self, *, clock=monotonic, pause=sleep, limit=DAILY_LIMIT, ledger=None):
        if type(limit) is not int or not 1 <= limit <= DAILY_LIMIT:
            raise ValueError("Invalid Terna budget")
        self.lock = RLock()
        self.clock = clock
        self.pause = pause
        self.limit = limit
        self.ledger = ledger
        self._starts = deque()
        self._last = None
        self._blocked_until = 0
        self._token = None
        self._denial = None

    def _trim(self, now):
        while self._starts and now-self._starts[0] >= WINDOW:
            self._starts.popleft()

    @contextmanager
    def request(self):
        # Serialize HTTP exchanges, including the response body. Failures still
        # consume budget. No retries or alternate network routes.
        with self.lock:
            if self.ledger is not None:
                if self.clock() < self._blocked_until:
                    raise SourceUnavailable("Terna: cooldown quota attivo.",code="deferred",
                                            retry_after_seconds=ceil(self._blocked_until-self.clock()))
                with self.ledger.transport_lock():
                    self.ledger.reserve(self.limit,MIN_SPACING)
                    try:
                        yield
                    finally:
                        self.ledger.finish(MIN_SPACING)
                return
            now = self.clock()
            self._trim(now)
            if now < self._blocked_until:
                raise SourceUnavailable("Terna: cooldown quota attivo.",code="deferred",
                                        retry_after_seconds=ceil(self._blocked_until-now))
            if len(self._starts) >= self.limit:
                raise SourceUnavailable("Terna: budget locale 24h esaurito.",code="deferred",
                                        retry_after_seconds=ceil(WINDOW-now+self._starts[0]))
            if self._last is not None:
                delay = MIN_SPACING-(now-self._last)
                if delay > 0:
                    self.pause(delay)
            now = self.clock()
            self._starts.append(now)
            self._last = now
            yield

    def observe(self, status, authorization=None, retry_after=None):
        with self.lock:
            if status == 401 and self._token and authorization == "Bearer "+self._token[1]:
                self._token = None
            if status == 429:
                delay = MIN_COOLDOWN
                try:
                    raw = str(retry_after).strip()
                    if raw.isdigit():
                        seconds = int(raw)
                    else:
                        dt = parsedate_to_datetime(raw)
                        if dt.tzinfo is None:
                            dt = dt.replace(tzinfo=timezone.utc)
                        seconds = (dt-datetime.now(timezone.utc)).total_seconds()
                    if isfinite(seconds):
                        delay = max(delay, seconds)
                except (ValueError, TypeError, OverflowError, AttributeError):
                    pass
                self._blocked_until = max(self._blocked_until,self.clock()+delay)
                if self.ledger is not None:
                    self.ledger.block(delay)

    def token(self, key):
        with self.lock:
            if self._token and self._token[0] == key and self._token[2] > self.clock():
                return self._token[1]
            return None

    def save_token(self, key, token, lifetime, started):
        with self.lock:
            self._token = None
            self._denial = None
            if isinstance(lifetime,(int,float)) and not isinstance(lifetime,bool) and isfinite(lifetime) and lifetime>15:
                expiry = started+min(lifetime,300)-15
                if expiry>self.clock():
                    self._token = (key,token,expiry)

    def deny(self, key, status):
        with self.lock:
            if self._token and self._token[0]==key:
                self._token=None
            self._denial=(key,status,self.clock()+MIN_COOLDOWN)

    def denial(self, key):
        with self.lock:
            if self._denial and self._denial[0]==key and self._denial[2]>self.clock():
                return self._denial[1]
            return None

    def status(self):
        with self.lock:
            if self.ledger is not None:
                return self.ledger.status(self.limit,MIN_SPACING)
            now=self.clock()
            self._trim(now)
            used=len(self._starts)
            return {"scope":"process_local_rolling_24h","limit":self.limit,"used":used,
                    "remaining":self.limit-used,"cooldown_seconds":max(0,ceil(self._blocked_until-now)),
                    "minimum_spacing_seconds":MIN_SPACING}


MANAGER = TernaManager(ledger=QuotaLedger())
