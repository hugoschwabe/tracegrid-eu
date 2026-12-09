"""Human curation layer over decisions.db (the source patch reads).

Edits verdict / patch_eligible / ops of an already-collected decision and
stamps an `override` block (who, when, why, original verdict) so the audit
trail separates human changes from what the model said. Transcripts stay
untouched and the ledger record is synced, so a later `collect` keeps the
override."""
import argparse
import getpass
import json
import os
import sqlite3
import sys

from . import config as C
from .util import jl_read, now_iso


def override(run_id, job_id, ops=None, verdict=None, pe=None, note="",
             repatch=False):
    db = C.RUNS / run_id / "decisions.db"
    if not db.exists():
        sys.exit(f"no {db} - run `collect {run_id}` first")
    con = sqlite3.connect(db)
    cols = [r[1] for r in con.execute("PRAGMA table_info(decisions)")]
    if "override" not in cols:
        con.execute("alter table decisions add column override text")
    if "applied" not in cols:
        con.execute("alter table decisions add column applied text")
    row = con.execute("select record, applied from decisions where job_id=?",
                      (job_id,)).fetchone()
    if row is None:
        sys.exit(f"job {job_id} not in run {run_id}")
    rec = json.loads(row[0])
    ov = rec.setdefault("override", {})
    if "model_verdict" not in ov:
        ov["model_verdict"] = rec.get("verdict")
        ov["model_patch_eligible"] = rec.get("patch_eligible", False)
    ov.update({"by": getpass.getuser(), "utc": now_iso(), "note": note})
    if verdict:
        rec["verdict"] = verdict
    if pe is not None:
        rec["patch_eligible"] = bool(pe)
    if ops is not None:
        rec["ops"] = ops
    con.execute(
        "update decisions set verdict=?, patch_eligible=?, n_ops=?, record=?,"
        " override=? where job_id=?",
        (rec.get("verdict"), 1 if rec.get("patch_eligible") else 0,
         len(rec.get("ops", [])), json.dumps(rec, ensure_ascii=False),
         json.dumps(rec["override"], ensure_ascii=False), job_id))
    if repatch:
        con.execute("update decisions set applied=null where job_id=?",
                    (job_id,))
    con.commit()
    con.close()
    print(f"overridden {job_id}: verdict={rec.get('verdict')} "
          f"patch_eligible={rec.get('patch_eligible')} "
          f"ops={len(rec.get('ops', []))}")
    sync_ledger(run_id, job_id, rec)
    if row[1] and not repatch:
        print(f"note: already applied in {row[1]}; use --repatch then "
              f"`patch {run_id}` to roll this into a new version")
    elif not row[1]:
        print(f"next: `patch {run_id}`")


def sync_ledger(run_id, job_id, rec):
    """Rewrite the job's record in the worker ledger so a later `collect`
    keeps the override instead of reverting to the model's original."""
    ldir = C.RUNS / run_id / "ledger"
    for fn in sorted(os.listdir(ldir)):
        if not fn.endswith(".jsonl"):
            continue
        path = ldir / fn
        lines = list(jl_read(path))
        if not any(r.get("job_id") == job_id for r in lines):
            continue
        lines = [rec if r.get("job_id") == job_id else r for r in lines]
        tmp = path.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            for r in lines:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        os.replace(tmp, path)
        print(f"ledger synced: {path.name}")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="pipeline override")
    ap.add_argument("run_id")
    ap.add_argument("job_id")
    ap.add_argument("--verdict", default=None)
    ap.add_argument("--pe", dest="pe", default=None,
                    choices=["yes", "no"])
    ap.add_argument("--ops", default=None,
                    help='JSON list, e.g. \'[{"topology":"CH4","kind":'
                         '"diameter","id":123,"value":600}]\'')
    ap.add_argument("--ops-file", default=None)
    ap.add_argument("--note", default="", required=True)
    ap.add_argument("--repatch", action="store_true",
                    help="reset applied so the next patch re-processes this")
    a = ap.parse_args(argv)
    ops = None
    if a.ops and a.ops_file:
        ap.error("--ops and --ops-file are mutually exclusive")
    if a.ops_file:
        ops = json.loads(open(a.ops_file, encoding="utf-8").read())
    elif a.ops:
        ops = json.loads(a.ops)
    override(a.run_id, a.job_id, ops=ops, verdict=a.verdict,
             pe=None if a.pe is None else a.pe == "yes", note=a.note,
             repatch=a.repatch)


if __name__ == "__main__":
    main()
