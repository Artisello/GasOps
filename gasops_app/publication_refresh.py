"""Bounded polling heuristics, separate from data freshness and confirmation.

Provider publication windows are not promises of a new usable observation.
Never modify an acquisition timestamp or replace the manual refresh path.
"""
from datetime import datetime, time, timedelta, timezone

from .gas_calendar import ROME

CET = timezone(timedelta(hours=1))
HOUR = timedelta(hours=1)


def gie_publication_check(day):
    """Daily 19:30 CET publication plus a conservative 30-minute buffer."""
    return datetime.combine(day + timedelta(days=1), time(20), CET)


def acer_publication_check(now):
    """Most recent weekday 18:00 CET deadline plus 30 minutes; no holiday guessing."""
    day = now.astimezone(CET).date()
    slot = datetime.combine(day, time(18, 30), CET)
    if slot > now:
        day -= timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return datetime.combine(day, time(18, 30), CET)


def monthly_cache_ttl(source,now,ttl,latest=None):
    """Same bounded monthly policy for loader, recovery and health display."""
    today=now.astimezone(ROME).date()
    if source=="eurostat":
        return ttl if today.day>=20 else 24*HOUR
    if source=="arera":
        prior=(today.replace(day=1)-timedelta(days=1)).replace(day=1)
        if latest==prior.isoformat():
            return 24*HOUR
    return ttl


def acer_cache_ttl(now,ttl,latest_eu=None):
    slot=acer_publication_check(now)
    if latest_eu==slot.date().isoformat():return 72*HOUR
    return min(ttl,2*HOUR) if now-slot<6*HOUR else ttl


def reusable(source, result, at, now, ttl):
    """Only valid parsed cache can be reused; all extensions are bounded."""
    age = now - at
    if age < timedelta(0):
        return False
    if source == "arera":
        prior = (now.astimezone(ROME).date().replace(day=1) - timedelta(days=1)).replace(day=1)
        # Once the preceding month is present, allow one daily revision check.
        return age < monthly_cache_ttl(source,now,ttl,prior.isoformat() if prior.isoformat() in result.rows else None)
    if source == "eurostat":
        # Monthly submissions are due within 55 days, not a publication SLA.
        # Poll more frequently near month end; retain a daily revision check.
        return age < monthly_cache_ttl(source,now,ttl)
    if source == "acer":
        slot = acer_publication_check(now)
        expected = slot.date().isoformat()
        latest=max((row["date"] for row in result.rows if row.get("eu") is not None),default=None)
        if latest==expected:
            return age < acer_cache_ttl(now,ttl,latest)
        if at < slot <= now:
            return False
        # Retry promptly only shortly after the expected release. A missing
        # Friday edition must not cause two-hour polling throughout the weekend.
        return age < acer_cache_ttl(now,ttl,latest)
    return age < ttl
