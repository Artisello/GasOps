# SQLite startup hotfix

Operator reported sqlite3.OperationalError on Streamlit Cloud at Store._apply_budget_reset -> BEGIN IMMEDIATE. The provider redacted the exception text, so the actual SQLite error code is not yet known. A competing background writer, read-only storage or an I/O problem remain possible.

Before: each Streamlit rerun created a fresh Store wrapper, executed schema DDL and unconditionally acquired a write lock for a one-time migration/reset. After: inspect existing schema/indexes, budget column and reset marker through reads only; if initialized, return without DDL or a writer lock. Otherwise initialize schema, migrate column and record/apply the existing reset ID in one explicit transaction. Concurrent initialization is serialized by SQLite; migration errors roll back. No changes to the quota values, reset ID, cache retention, permissions or SQLite file path.

App-level sqlite3.OperationalError handling reports a safe SQLite symbolic code in server logs and shows an explicit retry UI. No automatic deletion, replacement database, fallback with fresh AI quota, or unbounded retry. Other storage failures can still require operator action; this is not proof of recovery on the live deployment. If the warning persists, inspect Manage app logs for SQLITE_BUSY, SQLITE_LOCKED, SQLITE_READONLY, SQLITE_FULL, SQLITE_IOERR or other code, preserve the database and investigate that condition.

Tests: initialized database under a reserved writer lock with zero busy timeout, query-only connection, simultaneous migration, atomic rollback after injected failure, and Streamlit controlled failure. Existing budget tests remain. CI and live verification required. Risk bootstrap work deferred until startup recovery is verified.
