"""Bounded RAM-only reuse of complete API-derived observed aggregates."""
from collections import OrderedDict
from copy import deepcopy
from datetime import date, datetime, timedelta
from math import isfinite
from threading import RLock
from time import monotonic

from .terna_manager import credential_key

TTL_SECONDS=600
MAX_ENTRIES=8
DISPLAY_TTL_SECONDS=12*3600
MAX_DISPLAY_ENTRIES=4


def enabled():
    from .access import profile,PRIVATE_DEMO,PRIVATE
    # Callers are internal acquisition paths already gated at the UI boundary.
    # No public or test profile shares any authenticated observations.
    return profile() in (PRIVATE_DEMO,PRIVATE)


def complete(item,first,last):
    from .terna_power import SOURCES,expected_slot_counts
    try:
        if item.get("warning") or str(item["first"])!=str(first) or str(item["last"])!=str(last):
            return False
        diagnostics=item.get("service_diagnostics",{})
        if any(diagnostics.get(s,{}).get("outcome")!="acquired"
               or diagnostics[s].get("http_status")!=200
               for s in ("Actual Generation","Total Load")):
            return False
        expected={(first+timedelta(days=i),metric)
                  for i in range((last-first).days+1)
                  for metric in (*SOURCES,"load")}
        seen=set()
        for row in item["rows"]:
            key=(date.fromisoformat(row["gas_day"]),row["metric"])
            if key not in expected and not (row["metric"]=="load_forecast" and first<=key[0]<=last):
                return False
            if key in seen or row["valid_slots"]!=row["expected_slots"] or row["expected_slots"] not in expected_slot_counts(*key):
                return False
            value=row["gwh"]
            if value is None or isinstance(value,bool) or not isfinite(value) or value<0:
                return False
            seen.add(key)
        return expected<=seen
    except (KeyError,TypeError,ValueError,AttributeError,ArithmeticError):
        return False


class ObservedCache:
    def __init__(self,clock=monotonic):
        self.clock=clock
        self.lock=RLock()
        self.entries=OrderedDict()
        # Independent lock: readers must not wait on a network call held by
        # acquire(). Only complete current-window aggregates are retained.
        self.display_lock=RLock()
        self.display_entries=OrderedDict()

    def _trim_display(self,tick):
        for key,(at,_) in list(self.display_entries.items()):
            if tick-at>=DISPLAY_TTL_SECONDS:self.display_entries.pop(key,None)

    def remember_current(self,client,secret,item,first,last,*,now):
        from .terna_power import latest_day
        if not enabled() or not client or not secret or last!=latest_day(now) or first!=last-timedelta(days=13):
            return False
        if not complete(item,first,last):return False
        try:
            acquired=datetime.fromisoformat(item["acquired"])
            if acquired.utcoffset() is None or not timedelta(0)<=now-acquired<=timedelta(seconds=DISPLAY_TTL_SECONDS):
                return False
        except (KeyError,ValueError,TypeError):return False
        key=(credential_key(client,secret),first,last)
        with self.display_lock:
            tick=self.clock()
            self._trim_display(tick)
            prior=self.display_entries.get(key)
            if prior and datetime.fromisoformat(prior[1]["acquired"])>=acquired:return False
            self.display_entries[key]=(tick,deepcopy(item))
            self.display_entries.move_to_end(key)
            while len(self.display_entries)>MAX_DISPLAY_ENTRIES:self.display_entries.popitem(last=False)
        return True

    def current(self,client,secret,*,now):
        """Read an existing complete edition; caller must enforce session access."""
        from .terna_power import latest_day
        if not enabled() or not client or not secret:return None
        last=latest_day(now);first=last-timedelta(days=13)
        key=(credential_key(client,secret),first,last)
        with self.display_lock:
            self._trim_display(self.clock())
            entry=self.display_entries.get(key)
            if entry is None:return None
            item=entry[1]
            at=datetime.fromisoformat(item["acquired"])
            if not timedelta(0)<=now-at<timedelta(seconds=DISPLAY_TTL_SECONDS):return None
            return deepcopy(item)

    def acquire(self,loader,client,secret,first,last,*,now,reuse=True):
        if not enabled() or not client or not secret:
            return loader(client,secret,first,last,now=now),True
        key=(credential_key(client,secret),first,last)
        with self.lock:
            tick=self.clock()
            for k,(at,_) in list(self.entries.items()):
                if tick-at>=TTL_SECONDS:
                    self.entries.pop(k,None)
            entry=self.entries.get(key)
            if reuse and entry:
                _,item=entry
                acquired=datetime.fromisoformat(item["acquired"])
                if timedelta(0)<=now-acquired<=timedelta(seconds=TTL_SECONDS):
                    self.entries.move_to_end(key)
                    return deepcopy(item),False
            item=loader(client,secret,first,last,now=now)
            if complete(item,first,last):
                try:
                    acquired=datetime.fromisoformat(item["acquired"])
                    eligible=acquired.tzinfo is not None and timedelta(0)<=now-acquired<=timedelta(seconds=TTL_SECONDS)
                except (KeyError,TypeError,ValueError):
                    eligible=False
                if eligible:
                    self.entries[key]=(self.clock(),deepcopy(item))
                    self.entries.move_to_end(key)
                    while len(self.entries)>MAX_ENTRIES:
                        self.entries.popitem(last=False)
                    self.remember_current(client,secret,item,first,last,now=now)
            return item,True


OBSERVED=ObservedCache()
