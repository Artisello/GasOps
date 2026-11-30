"""SQLite request reservations and host-local transport lock; metadata only."""
from contextlib import closing, contextmanager
from math import ceil
import os
from pathlib import Path
import sqlite3
from time import time, monotonic, sleep

from .public_data import SourceUnavailable

WINDOW = 86400
SCHEMA = """
CREATE TABLE IF NOT EXISTS attempts (
    id INTEGER PRIMARY KEY, started_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS attempts_at ON attempts(started_at);
CREATE TABLE IF NOT EXISTS gate (
    id INTEGER PRIMARY KEY CHECK(id=1), blocked_until REAL NOT NULL,
    next_allowed REAL NOT NULL
);
INSERT OR IGNORE INTO gate VALUES (1,0,0);
"""


def default_path():
    from .data import ROOT
    return Path(os.getenv("GASOPS_STATE_DIR") or ROOT / ".gasops") / "terna-quota.sqlite3"


class QuotaLedger:
    def __init__(self, path=None, *, clock=time, pause=sleep):
        self.path = Path(path) if path is not None else None
        self.clock = clock
        self.pause = pause

    def _path(self):
        return self.path if self.path is not None else default_path()

    @contextmanager
    def _db(self):
        try:
            path=self._path()
            path.parent.mkdir(parents=True,exist_ok=True)
            with closing(sqlite3.connect(path,timeout=5)) as db:
                db.executescript(SCHEMA)
                with db:
                    yield db
        except (OSError,sqlite3.Error):
            raise SourceUnavailable("Terna: registro quota non disponibile; richieste sospese.",
                                    code="deferred") from None

    @contextmanager
    def transport_lock(self):
        # Linux/macOS deployments. A separate lock survives commits, is released
        # on process exit, and does not hold a SQLite writer across HTTP.
        try:
            import fcntl
        except ImportError:
            raise SourceUnavailable("Terna: lock quota persistente non supportato.",
                                    code="deferred") from None
        try:
            path=self._path().with_suffix(".lock")
            path.parent.mkdir(parents=True,exist_ok=True)
            lock=path.open("a+b")
        except OSError:
            raise SourceUnavailable("Terna: lock quota non disponibile.",code="deferred") from None
        with lock:
            deadline=monotonic()+5
            while True:
                try:
                    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if monotonic()>=deadline:
                        raise SourceUnavailable("Terna: altro processo in acquisizione.",
                                                code="deferred") from None
                    sleep(0.05)
                except OSError:
                    raise SourceUnavailable("Terna: lock quota non disponibile.",code="deferred") from None
            try:
                yield
            finally:
                fcntl.flock(lock,fcntl.LOCK_UN)

    def reserve(self, limit, spacing):
        """Called under transport_lock; commit the attempt BEFORE any HTTP."""
        while True:
            with self._db() as db:
                db.execute("BEGIN IMMEDIATE")
                now=self.clock()
                db.execute("DELETE FROM attempts WHERE started_at<=?",(now-WINDOW,))
                count,oldest,latest=db.execute(
                    "SELECT COUNT(*),MIN(started_at),MAX(started_at) FROM attempts").fetchone()
                blocked,next_allowed=db.execute("SELECT blocked_until,next_allowed FROM gate WHERE id=1").fetchone()
                if blocked>now:
                    raise SourceUnavailable("Terna: cooldown quota persistente attivo.",code="deferred",
                                            retry_after_seconds=ceil(blocked-now))
                if count>=limit:
                    raise SourceUnavailable("Terna: budget persistente 24h esaurito.",code="deferred",
                                            retry_after_seconds=ceil(max(1,oldest+WINDOW-now)))
                delay=max(next_allowed-now,0 if latest is None else latest+spacing-now)
                if delay<=1e-8:
                    db.execute("INSERT INTO attempts(started_at) VALUES (?)",(now,))
                    return
                if delay>spacing+1:
                    raise SourceUnavailable("Terna: orologio host incoerente con il registro quota.",
                                            code="deferred")
            self.pause(delay)

    def finish(self, spacing):
        # Even a fast response after delayed dispatch cannot compress spacing.
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE gate SET next_allowed=MAX(next_allowed,?) WHERE id=1",
                       (self.clock()+spacing,))

    def block(self, seconds):
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE gate SET blocked_until=MAX(blocked_until,?) WHERE id=1",
                       (self.clock()+seconds,))

    def status(self, limit, spacing):
        with self._db() as db:
            now=self.clock()
            used=db.execute("SELECT COUNT(*) FROM attempts WHERE started_at>?",(now-WINDOW,)).fetchone()[0]
            blocked=db.execute("SELECT blocked_until FROM gate WHERE id=1").fetchone()[0]
            return {"scope":"host_sqlite_rolling_24h","limit":limit,"used":used,
                    "remaining":max(0,limit-used),"cooldown_seconds":max(0,ceil(blocked-now)),
                    "minimum_spacing_seconds":spacing}
