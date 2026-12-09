import json
import os
import sqlite3
import sys

from . import config as C
from .util import jl_read


def _latest_ledger_run():
    """Newest run holding a ledger dir (decisions.jsonl may not exist yet)."""
    cands = []
    if C.RUNS.exists():
        for d in os.listdir(C.RUNS):
            led = C.RUNS / d / "ledger"
            if led.is_dir():
                cands.append((led.stat().st_mtime, d))
    return max(cands)[1] if cands else None


def collect(run_id=None):
    if not run_id:
        run_id = _latest_ledger_run()
        if not run_id:
            sys.exit("no runs found")
        print(f"using latest run {run_id}")
    rdir = C.RUNS / run_id
    recs = {}
    for fn in sorted(os.listdir(rdir / "ledger")):
        if not fn.endswith(".jsonl"):
            continue
        for r in jl_read(rdir / "ledger" / fn):
            prev = recs.get(r["job_id"])
            if prev is None or (r.get("closed_utc") or "") >= \
                    (prev.get("closed_utc") or ""):
                recs[r["job_id"]] = r
    ordered = [recs[k] for k in sorted(recs)]
    out = rdir / "decisions.jsonl"
    with open(out, "w", encoding="utf-8") as f:
        for r in ordered:
            f.write(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n")
    db = rdir / "decisions.db"
    if db.exists():
        os.remove(db)
    con = sqlite3.connect(db)
    con.execute("""create table decisions(
        job_id text primary key, run_id text, priority int, topology text,
        country text, objtype text, bucket text, verdict text, confidence text,
        patch_eligible int, n_ops int, n_evidence int, record text)""")
    con.executemany(
        "insert or replace into decisions values(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [(r["job_id"], r.get("run_id"), r.get("priority"),
          r["scope"]["topology"], r["scope"]["country"],
          r["scope"]["object_type"], r["scope"]["attr_bucket"],
          r.get("verdict"), r.get("confidence"),
          1 if r.get("patch_eligible") else 0, len(r.get("ops", [])),
          len(r.get("evidence", [])), json.dumps(r, ensure_ascii=False))
         for r in ordered])
    con.commit()
    print(f"collected {len(ordered)} decisions -> {out}")
    for r in con.execute("select verdict, count(*) from decisions group by 1"):
        print(" ", r)
    print("patch_eligible:", con.execute(
        "select count(*) from decisions where patch_eligible=1").fetchone()[0])
    return ordered


if __name__ == "__main__":
    collect(sys.argv[1] if len(sys.argv) > 1 else None)
