"""SQLite cache and local analysis history."""

from contextlib import closing, contextmanager
import os
from pathlib import Path
import sqlite3
from datetime import datetime, timedelta, timezone
from hashlib import sha256

from .data import ROOT
from .models import Run, utc_now

SCHEMA = """
CREATE TABLE IF NOT EXISTS source_cache (
    name TEXT PRIMARY KEY, fetched_at TEXT NOT NULL, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS entsog_revision_editions (
    point TEXT NOT NULL, first_day TEXT NOT NULL, last_day TEXT NOT NULL,
    acquired_at TEXT NOT NULL, digest TEXT NOT NULL, payload TEXT NOT NULL,
    PRIMARY KEY (point,first_day,last_day,acquired_at,digest)
);
CREATE INDEX IF NOT EXISTS entsog_revision_time ON entsog_revision_editions(acquired_at);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY, started_at TEXT NOT NULL, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS llm_requests (
    id INTEGER PRIMARY KEY, attempted_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS llm_requests_time ON llm_requests(attempted_at);
CREATE TABLE IF NOT EXISTS llm_budget_resets (
    reset_id TEXT PRIMARY KEY, applied_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS forecast_ledger (
    series TEXT NOT NULL, target TEXT NOT NULL, horizon INTEGER NOT NULL,
    issued_at TEXT NOT NULL, payload TEXT NOT NULL,
    PRIMARY KEY (series,target,horizon)
);
CREATE TABLE IF NOT EXISTS forecast_actuals (
    series TEXT NOT NULL, target TEXT NOT NULL, acquired_at TEXT NOT NULL,
    payload TEXT NOT NULL, PRIMARY KEY (series,target,acquired_at)
);
CREATE TABLE IF NOT EXISTS reviews (
    run_id TEXT NOT NULL REFERENCES runs(id), finding_id TEXT NOT NULL, reviewed_at TEXT NOT NULL,
    PRIMARY KEY (run_id, finding_id)
);
"""


LLM_RESET_ID = "operator-reset-2026-11-19"


def _prefix_end(prefix):
    """Exclusive upper bound for a literal prefix under SQLite BINARY order."""
    for i in range(len(prefix)-1,-1,-1):
        cp=ord(prefix[i])
        if cp<0x10ffff:
            nxt=cp+1
            if nxt==0xd800:nxt=0xe000
            return prefix[:i]+chr(nxt)
    return None


def _bounded(db,name,max_bytes,fetched_at):
    sql="SELECT fetched_at,payload FROM source_cache WHERE name=? AND length(CAST(payload AS BLOB))<=?"
    args=[name,max_bytes]
    if fetched_at is not None:
        sql+=" AND fetched_at=?"
        args.append(fetched_at)
    return db.execute(sql,args).fetchone()


class Store:
    def __init__(self, path: Path | None = None):
        state = Path(os.environ.get("GASOPS_STATE_DIR") or ROOT / ".gasops")
        self.path = path if path is not None else state / "state.sqlite3"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Streamlit recreates this wrapper on reruns and background refreshes
        # can hold a write transaction. Healthy stores need no writer lock.
        with closing(self._connect()) as db:
            if self._initialized(db):
                return
            # executescript starts with an explicit transaction, so DDL, the
            # migration and the one-time reset are atomic on the same connection.
            with db:
                db.executescript("BEGIN IMMEDIATE;\n"+SCHEMA)
                self._apply_budget_reset(db)

    @staticmethod
    def _initialized(db):
        tables={name for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        indexes={name for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        if not {"source_cache","entsog_revision_editions","runs","llm_requests",
                "llm_budget_resets","forecast_ledger","forecast_actuals","reviews"}<=tables:
            return False
        if not {"entsog_revision_time","llm_requests_time"}<=indexes:
            return False
        columns={row[1] for row in db.execute("PRAGMA table_info(llm_requests)")}
        return ("daily_counted" in columns and db.execute(
            "SELECT 1 FROM llm_budget_resets WHERE reset_id=?",(LLM_RESET_ID,)).fetchone() is not None)

    @staticmethod
    def _apply_budget_reset(db):
        """One-time operator-requested daily reset inside initialization transaction."""
        columns={row[1] for row in db.execute("PRAGMA table_info(llm_requests)")}
        if "daily_counted" not in columns:
            db.execute("ALTER TABLE llm_requests ADD COLUMN daily_counted INTEGER NOT NULL DEFAULT 1")
        added=db.execute("INSERT INTO llm_budget_resets VALUES (?,?) ON CONFLICT DO NOTHING",
                         (LLM_RESET_ID,utc_now().isoformat())).rowcount
        if added:
            db.execute("UPDATE llm_requests SET daily_counted=0")

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=5)
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    @contextmanager
    def _read(self):
        with closing(self._connect()) as db:
            yield db

    @contextmanager
    def read_snapshot(self):
        """One SQLite read transaction; no writes or network calls through this view."""
        with closing(self._connect()) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            yield _ReadView(db)

    def cached(self, name: str) -> tuple[str, str] | None:
        with self._read() as db:
            return db.execute("SELECT fetched_at, payload FROM source_cache WHERE name=?", (name,)).fetchone()

    def cached_entries(self, prefix: str, *, limit: int = 24, window=None):
        """Bound metadata reads. Ranged keys end their prefix with first:last."""
        if not prefix or not 1 <= limit <= 100:
            raise ValueError("Limite della cache non valido")
        # BINARY primary-key range: preserve literal prefix semantics (no LIKE wildcards).
        upper=_prefix_end(prefix)
        where="name>=? COLLATE BINARY"
        args=[prefix]
        if upper is not None:
            where+=" AND name<? COLLATE BINARY"
            args.append(upper)
        if window is not None:
            first, last = window
            where += " AND substr(name,?,10)<=? AND substr(name,?,10)>=?"
            args += [len(prefix)+1, last.isoformat(), len(prefix)+12, first.isoformat()]
        with self._read() as db:
            return db.execute(f"""SELECT name, fetched_at, length(CAST(payload AS BLOB))
                FROM source_cache WHERE {where}
                ORDER BY fetched_at DESC, name LIMIT ?""", (*args, limit)).fetchall()

    def cached_bounded(self, name, *, max_bytes, fetched_at=None):
        """Read payload only if size and optional metadata edition still match."""
        if not 0<=max_bytes<=16_000_000:raise ValueError("Limite payload non valido")
        with self._read() as db:
            return _bounded(db,name,max_bytes,fetched_at)

    def cached_exact_batch(self, names, *, max_bytes=4_000_000, per_entry=2_000_000):
        """One short read transaction for a bounded set of exact public cache keys.
        Preserve caller order and never allocate over-budget payloads.
        """
        names=tuple(dict.fromkeys(names))
        if len(names)>100 or not 0<=max_bytes<=16_000_000 or not 0<=per_entry<=max_bytes:
            raise ValueError("Limite batch non valido")
        if not names:return {}
        result={}
        with self._read() as db:
            if not db.in_transaction:db.execute("BEGIN")
            marks=",".join("?" for _ in names)
            metadata={name:(at,size) for name,at,size in db.execute(
                f"SELECT name,fetched_at,length(CAST(payload AS BLOB)) FROM source_cache WHERE name IN ({marks})",names)}
            remaining=max_bytes
            for name in names:
                if name not in metadata:continue
                at,size=metadata[name]
                if size>min(remaining,per_entry):continue
                raw=_bounded(db,name,min(remaining,per_entry),at)
                if raw is not None:
                    result[name]=raw
                    remaining-=size
        return result

    def cache(self, name: str, fetched_at: str, payload: str) -> None:
        self.cache_batch(((name,fetched_at,payload),))

    def cache_batch(self, entries, *, superseded=(), edition_key=None, acquired=None):
        """Commit pages of one response edition together."""
        with closing(self._connect()) as db, db:
            if edition_key is not None:
                db.execute("BEGIN IMMEDIATE")
                existing=db.execute("SELECT fetched_at FROM source_cache WHERE name=?",(edition_key,)).fetchone()
                if existing and existing[0]>acquired:return
            db.executemany("""INSERT INTO source_cache VALUES (?, ?, ?)
                          ON CONFLICT(name) DO UPDATE SET fetched_at=excluded.fetched_at, payload=excluded.payload
                          WHERE excluded.fetched_at >= source_cache.fetched_at""", entries)
            if superseded:
                db.executemany("DELETE FROM source_cache WHERE name=? AND fetched_at<?",
                               ((name,acquired) for name in superseded))

    def retain_entsog_edition(self, point, first, last, acquired, payload):
        """Bounded public ENTSOG snapshot history; never used as source_cache."""
        if acquired.utcoffset() is None or not 0<=(last-first).days<92:
            raise ValueError("Invalid edition scope")
        at=acquired.astimezone(timezone.utc).isoformat()
        size=len(payload.encode("utf-8"))
        if size>2_000_000:return False
        digest=sha256(payload.encode("utf-8")).hexdigest()
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT OR IGNORE INTO entsog_revision_editions VALUES (?,?,?,?,?,?)",
                       (point,str(first),str(last),at,digest,payload))
            newest=db.execute("SELECT MAX(acquired_at) FROM entsog_revision_editions").fetchone()[0]
            cutoff=(datetime.fromisoformat(newest)-timedelta(days=90)).isoformat()
            db.execute("DELETE FROM entsog_revision_editions WHERE acquired_at<?",(cutoff,))
            db.execute("""DELETE FROM entsog_revision_editions WHERE point=? AND first_day=? AND last_day=?
                AND acquired_at NOT IN (SELECT DISTINCT acquired_at FROM entsog_revision_editions
                WHERE point=? AND first_day=? AND last_day=? ORDER BY acquired_at DESC LIMIT 4)""",
                       (point,str(first),str(last),point,str(first),str(last)))
            # Evict whole timestamp groups, not individual tied records.
            groups=db.execute("""SELECT acquired_at,COUNT(*),SUM(length(CAST(payload AS BLOB)))
                    FROM entsog_revision_editions GROUP BY acquired_at ORDER BY acquired_at DESC""").fetchall()
            count=total=0
            for stamp,n,bytes_ in groups:
                count+=n;total+=bytes_
                if count>256 or total>32_000_000:
                    db.execute("DELETE FROM entsog_revision_editions WHERE acquired_at<=?",(stamp,))
                    break
            return bool(db.execute("""SELECT 1 FROM entsog_revision_editions WHERE point=? AND first_day=?
                AND last_day=? AND acquired_at=? AND digest=?""",(point,str(first),str(last),at,digest)).fetchone())

    def retained_entsog_editions(self, point, day, before, *, max_bytes=2_000_000):
        """Read up to two prior distinct acquisition times; never split ties."""
        if before.utcoffset() is None or not 0<=max_bytes<=2_000_000:
            raise ValueError("Invalid revision read")
        at=before.astimezone(timezone.utc).isoformat()
        with self._read() as db:
            times=db.execute("""SELECT acquired_at,COUNT(*),SUM(length(CAST(payload AS BLOB)))
                FROM entsog_revision_editions WHERE point=? AND first_day<=? AND last_day>=?
                AND acquired_at<? GROUP BY acquired_at ORDER BY acquired_at DESC LIMIT 2""",
                (point,str(day),str(day),at)).fetchall()
            rows=[]
            for stamp,n,size in times:
                if size>max_bytes or n>16:break
                items=db.execute("""SELECT first_day,last_day,acquired_at,digest,payload FROM entsog_revision_editions
                    WHERE point=? AND first_day<=? AND last_day>=? AND acquired_at=?
                    ORDER BY first_day,last_day,digest""",(point,str(day),str(day),stamp)).fetchall()
                if len(items)!=n:break
                rows.extend(items);max_bytes-=size
            return rows

    def reserve_llm(self, *, now=None, daily=30, minute=4) -> bool:
        """Atomic rolling limit shared by sessions using this SQLite file."""
        now=now or utc_now()
        day=(now-timedelta(hours=24)).isoformat()
        recent=(now-timedelta(minutes=1)).isoformat()
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM llm_requests WHERE attempted_at<=?",(day,))
            count=db.execute("SELECT COUNT(*) FROM llm_requests WHERE daily_counted=1").fetchone()[0]
            short=db.execute("SELECT COUNT(*) FROM llm_requests WHERE attempted_at>?",(recent,)).fetchone()[0]
            if count>=daily or short>=minute:
                return False
            db.execute("INSERT INTO llm_requests(attempted_at) VALUES (?)",(now.isoformat(),))
            return True

    def llm_usage(self, *, now=None) -> int:
        cutoff=((now or utc_now())-timedelta(hours=24)).isoformat()
        with closing(self._connect()) as db:
            return db.execute("SELECT COUNT(*) FROM llm_requests WHERE attempted_at>? AND daily_counted=1",(cutoff,)).fetchone()[0]

    def save(self, run: Run) -> None:
        with closing(self._connect()) as db, db:
            db.execute("INSERT INTO runs VALUES (?, ?, ?) ON CONFLICT(id) DO NOTHING",
                       (run.id, run.started_at.isoformat(), run.model_dump_json()))

    def recent(self, limit: int = 20) -> list[Run]:
        with closing(self._connect()) as db:
            rows = db.execute("SELECT payload FROM runs ORDER BY started_at DESC LIMIT ?", (limit,)).fetchall()
        return [Run.model_validate_json(payload) for (payload,) in rows]

    def reviewed(self, run_id: str) -> dict[str, str]:
        with closing(self._connect()) as db:
            return dict(db.execute("SELECT finding_id, reviewed_at FROM reviews WHERE run_id=?", (run_id,)))

    def acknowledge(self, run_id: str, finding_id: str) -> None:
        with closing(self._connect()) as db, db:
            db.execute("INSERT INTO reviews VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
                       (run_id, finding_id, utc_now().isoformat()))


class _ReadView:
    """Expose only cache reads on the same connection and database revision."""
    def __init__(self,db):
        self._db=db

    @contextmanager
    def _read(self):
        yield self._db

    cached=Store.cached
    cached_entries=Store.cached_entries
    cached_bounded=Store.cached_bounded
    cached_exact_batch=Store.cached_exact_batch
    retained_entsog_editions=Store.retained_entsog_editions
