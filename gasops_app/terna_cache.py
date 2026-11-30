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
            if key not in expected:
                if row["metric"]=="load_forecast":
                    continue
                return False
            if key in seen or row["valid_slots"]!=row["expected_slots"] or row["expected_slots"] not in expected_slot_counts(*key):
                return False
            value=row["gwh"]
            if value is None or isinstance(value,bool) or not isfinite(value) or value<0:
                return False
            seen.add(key)
        return seen==expected
    except (KeyError,TypeError,ValueError,AttributeError,ArithmeticError):
        return False


class ObservedCache:
    def __init__(self,clock=monotonic):
        self.clock=clock
        self.lock=RLock()
        self.entries=OrderedDict()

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
            return item,True


OBSERVED=ObservedCache()
