"""Bounded, credential-scoped RAM reuse of validated API observation windows."""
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


def _validated(item,first,last):
    from .terna_power import SOURCES,expected_slot_counts,quantity_usable
    try:
        if not 0<=(last-first).days<14 or str(item["first"])!=str(first) or str(item["last"])!=str(last):
            return None
        diagnostics=item.get("service_diagnostics",{})
        if any(diagnostics.get(s,{}).get("outcome") not in ("acquired","partial")
               or diagnostics[s].get("http_status")!=200
               for s in ("Actual Generation","Total Load")):
            return None
        expected={(first+timedelta(days=i),metric)
                  for i in range((last-first).days+1)
                  for metric in (*SOURCES,"load")}
        seen=set();valid=set()
        for row in item["rows"]:
            key=(date.fromisoformat(row["gas_day"]),row["metric"])
            if key not in expected and not (row["metric"]=="load_forecast" and first<=key[0]<=last):
                return None
            slots,expected_slots=row["valid_slots"],row["expected_slots"]
            if (key in seen or type(slots) is not int or type(expected_slots) is not int
                    or not 0<=slots<=expected_slots or expected_slots not in expected_slot_counts(*key)):
                return None
            seen.add(key)
            value=row["gwh"]
            if value is None:
                if slots==expected_slots:return None
                continue
            if (slots!=expected_slots or isinstance(value,bool) or not isfinite(value)
                    or value<0 or not quantity_usable(row)):
                return None
            valid.add(key)
        return valid,expected
    except (KeyError,TypeError,ValueError,AttributeError,ArithmeticError):
        return None


def reusable(item,first,last):
    """A partial edition retains explicit gaps and the original diagnostics."""
    checked=_validated(item,first,last)
    return checked is not None and bool(checked[0]&checked[1])


def complete(item,first,last):
    checked=_validated(item,first,last)
    return checked is not None and not item.get("warning") and checked[1]<=checked[0]


class ObservedCache:
    def __init__(self,clock=monotonic):
        self.clock=clock
        self.lock=RLock()
        self.entries=OrderedDict()
        # Independent lock: readers must not wait on a network call held by
        # acquire(). Validated gaps remain explicit in current-window editions.
        self.display_lock=RLock()
        self.display_entries=OrderedDict()

    def _trim_display(self,tick):
        for key,(at,_) in list(self.display_entries.items()):
            if tick-at>=DISPLAY_TTL_SECONDS:self.display_entries.pop(key,None)

    def remember_current(self,client,secret,item,first,last,*,now):
        from .terna_power import latest_day
        if not enabled() or not client or not secret or last!=latest_day(now) or first!=last-timedelta(days=13):
            return False
        if not reusable(item,first,last):return False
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
        """Read an existing edition; caller must enforce session access."""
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
            if reusable(item,first,last):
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
