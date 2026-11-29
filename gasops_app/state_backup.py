"""Operator-only local backup and restore. Never exposed by the web UI.

The state DB may contain private runs and shared provider data. Treat every
backup as private, subject to the same retention/access rules as the original.
"""
import argparse
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from time import monotonic

from .data import ROOT

REQUIRED={"source_cache","runs","reviews","llm_requests","llm_budget_resets"}
MAX_SECONDS=60


def state_path():
    return Path(os.getenv("GASOPS_STATE_DIR") or ROOT/".gasops")/"state.sqlite3"


def _open_read(path):
    if not path.is_file():
        raise ValueError("Database di origine assente.")
    db=sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=5)
    db.execute("PRAGMA query_only=ON")
    db.execute("PRAGMA trusted_schema=OFF")
    return db


def _check(db):
    if db.execute("PRAGMA integrity_check").fetchall()!=[("ok",)]:
        raise ValueError("Integrità SQLite non verificata.")
    if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise ValueError("Relazioni SQLite non integre.")
    tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not REQUIRED<=tables:
        raise ValueError("Schema del database di stato non riconosciuto.")
    optional={"forecast_ledger","forecast_actuals"} & tables
    return {name:db.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0] for name in sorted(REQUIRED|optional)}


def digest(path):
    h=sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda:stream.read(1024*1024),b""):
            h.update(chunk)
    return h.hexdigest()


def _absent(target):
    # Also refuse stale sidecar files: a restore must use a fresh name.
    if any(os.path.lexists(str(target)+suffix) for suffix in ("","-wal","-shm","-journal")):
        raise FileExistsError("Destinazione o file SQLite associato già presente.")


def copy_state(source,target,*,expected_sha=None,confirm_private=False):
    """Online SQLite backup, integrity check, exclusive atomic publication.

    Restore to a new path only; no live overwrite or automatic import.
    """
    if not confirm_private:
        raise PermissionError("Conferma la gestione privata dei dati.")
    source,target=Path(source),Path(target)
    _absent(target)
    if not target.parent.is_dir():
        raise ValueError("Crea prima una cartella di destinazione privata.")
    if expected_sha is not None:
        import re
        if not re.fullmatch(r"[a-f0-9]{64}",expected_sha) or digest(source)!=expected_sha:
            raise ValueError("SHA-256 del backup non corrispondente.")
    started=monotonic()
    def progress(status,remaining,total):
        if monotonic()-started>MAX_SECONDS:
            raise TimeoutError("Backup SQLite non concluso entro il limite.")
    # mkstemp creates a private file; link publishes only after all checks pass.
    fd,name=tempfile.mkstemp(prefix=".gasops-backup-",suffix=".sqlite3",dir=target.parent)
    os.close(fd)
    temporary=Path(name)
    try:
        with closing(_open_read(source)) as src,closing(sqlite3.connect(temporary,timeout=5)) as dst:
            dst.execute("PRAGMA trusted_schema=OFF")
            src.backup(dst,pages=128,progress=progress,sleep=.05)
            counts=_check(dst)
            # Deliver a self-contained DB, not a WAL-dependent file.
            mode=dst.execute("PRAGMA journal_mode=DELETE").fetchone()[0]
            if mode.lower()!="delete":raise ValueError("Backup non autonomo.")
        with temporary.open("rb") as stream:
            os.fsync(stream.fileno())
        sha=digest(temporary)
        size=temporary.stat().st_size
        _absent(target)
        os.link(temporary,target)  # Atomic no-clobber on the destination filesystem.
        return {"schema_version":1,"integrity":"ok","sha256":sha,"bytes":size,
                "table_counts":counts,"private":True,"network_requests":0}
    finally:
        for suffix in ("","-journal","-wal","-shm"):
            Path(str(temporary)+suffix).unlink(missing_ok=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest="command",required=True)
    backup=sub.add_parser("backup")
    backup.add_argument("--source",type=Path,default=state_path())
    backup.add_argument("--output",type=Path,required=True)
    restore=sub.add_parser("restore")
    restore.add_argument("--source",type=Path,required=True)
    restore.add_argument("--output",type=Path,required=True)
    restore.add_argument("--sha256",required=True)
    for p in (backup,restore):
        p.add_argument("--confirm-private",action="store_true",required=True)
    args=parser.parse_args()
    try:
        report=copy_state(args.source,args.output,expected_sha=getattr(args,"sha256",None),
                          confirm_private=args.confirm_private)
    except (ValueError,OSError,sqlite3.Error) as error:
        # Never print DB paths, row contents or raw SQLite exceptions.
        parser.exit(1,"Operazione non riuscita ("+type(error).__name__+"). Nessuna sostituzione del database attivo.\n")
    print(json.dumps(report,indent=2))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
