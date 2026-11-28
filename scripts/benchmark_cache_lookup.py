"""Reproduce the isolated SQLite query microbenchmark; no real source data.

Run: python -m scripts.benchmark_cache_lookup
Timing is informational, never a CI wall-clock threshold.
"""
import json
import sqlite3
from statistics import median
from time import perf_counter

OLD=("SELECT name,fetched_at,length(CAST(payload AS BLOB)) FROM source_cache "
     "WHERE substr(name,1,?)=? ORDER BY fetched_at DESC,name LIMIT ?")
NEW=("SELECT name,fetched_at,length(CAST(payload AS BLOB)) FROM source_cache "
     "WHERE name>=? COLLATE BINARY AND name<? COLLATE BINARY ORDER BY fetched_at DESC,name LIMIT ?")


def main():
    with sqlite3.connect(":memory:") as db:
        db.execute("CREATE TABLE source_cache(name TEXT PRIMARY KEY,fetched_at TEXT NOT NULL,payload TEXT NOT NULL)")
        db.executemany("INSERT INTO source_cache VALUES(?,?,?)",
            ((f"{i%200:03d}:key:{i:06d}",f"2026-11-{1+i%28:02d}T12:00:00+00:00","x"*256)
             for i in range(40_000)))
        a,b=(4,"045:",24),("045:","045;",24)
        assert db.execute(OLD,a).fetchall()==db.execute(NEW,b).fetchall()
        def measure(sql,args):
            times=[]
            for _ in range(80):
                start=perf_counter()
                db.execute(sql,args).fetchall()
                times.append((perf_counter()-start)*1000)
            return {"median_ms":round(median(times),4),
                    "query_plan":db.execute("EXPLAIN QUERY PLAN "+sql,args).fetchall()}
        print(json.dumps({"sqlite_version":sqlite3.sqlite_version,"fixture_records":40000,
                          "iterations":80,"identical_results":True,
                          "before":measure(OLD,a),"after":measure(NEW,b)},indent=2))


if __name__=="__main__":
    main()
