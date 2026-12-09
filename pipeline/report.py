import csv
import json
import os
import sqlite3
import sys

from . import config as C
from .util import latest_run

GOAL = {("CH4", "dn"): "A2", ("H2", "dn"): "B2",
        ("H2", "project_attribution"): "B1",
        ("H2", "new_vs_repurposed"): "B3",
        ("CH4", "cs"): "A3", ("CH4", "ugs"): "A5", ("CH4", "lng"): "A4",
        ("CH4", "tpp"): "A6", ("CH4", "ic"): "A4", ("CH4", "route"): "A1"}
HEADER = ["Object_ID", "Land", "Objekttyp", "Attribut", "Alter Wert",
          "Neuer Wert", "Pruefergebnis", "Quelle", "Stand/Datum", "Fundstelle",
          "Begruendung", "Confidence", "decision_id", "tier"]


def _rows(rdir, name):
    return open(rdir / name, "w", newline="", encoding="utf-8")


def report(run_id=None):
    if not run_id:
        run_id = latest_run()
        if not run_id:
            sys.exit("no runs")
        print(f"using latest run {run_id}")
    db = C.RUNS / run_id / "decisions.db"
    con = sqlite3.connect(db)
    out = C.REPORTS / run_id
    out.mkdir(parents=True, exist_ok=True)
    jc = sqlite3.connect(C.JOINS_DB)
    reg = sqlite3.connect(C.REGISTRY_DB)

    cited = set()
    with _rows(out, "change_log.csv") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(HEADER)
        for (rec,) in con.execute(
                "select record from decisions where verdict='improve'"):
            r = json.loads(rec)
            for fd in _findings(r):
                ev = fd.get("evidence") or [{}]
                src = ev[0].get("source_id", "")
                tier = ev[0].get("tier", "")
                cited.add(ev[0].get("doc_hash"))
                w.writerow([fd["object_id"], r["scope"]["country"],
                            r["scope"]["object_type"], fd.get("attr"),
                            fd.get("old", ""), fd.get("proposed", ""),
                            "verbessert", src, r.get("closed_utc", ""),
                            ev[0].get("locator", ""), fd.get("reasoning", "")[:300],
                            fd.get("eff_confidence") or r.get("confidence"),
                            r["job_id"], tier])
    with _rows(out, "confirmed_unchanged_log.csv") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(HEADER)
        for (rec,) in con.execute(
                "select record from decisions where verdict='keep'"):
            r = json.loads(rec)
            for oid in r["scope"]["object_ids"]:
                w.writerow([oid, r["scope"]["country"], r["scope"]["object_type"],
                            r["scope"]["attr_bucket"], "", "",
                            "bestaetigt (keine bessere Info)", "",
                            r.get("closed_utc", ""), "", "siehe decision",
                            r.get("confidence"), r["job_id"], ""])
    with _rows(out, "no_evidence_log.csv") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["decision_id", "topology", "Land", "Objekttyp", "bucket",
                    "objects", "gap_need", "seeds_id"])
        for (rec,) in con.execute(
                "select record from decisions where verdict in "
                "('no_evidence','flag','contradiction')"):
            r = json.loads(rec)
            for g in r.get("gaps", []) or [{}]:
                w.writerow([r["job_id"], r["scope"]["topology"],
                            r["scope"]["country"], r["scope"]["object_type"],
                            r["scope"]["attr_bucket"],
                            " ".join(r["scope"]["object_ids"][:20]),
                            g.get("need", ""), g.get("seeds_id", "")])

    # tracking matrix: country x goal
    status = {}
    for (rec,) in con.execute("select record from decisions"):
        r = json.loads(rec)
        goal = GOAL.get((r["scope"]["topology"], r["scope"]["attr_bucket"]))
        if not goal:
            continue
        key = (r["scope"]["country"], goal)
        v = r.get("verdict")
        cur = status.get(key)
        s = ("improved" if r.get("patch_eligible") else
             "confirmed-unchanged" if v == "keep" else
             "documented-gap" if v in ("no_evidence", "contradiction") else
             "flagged")
        rank = {"improved": 3, "confirmed-unchanged": 2, "flagged": 0,
                "documented-gap": 1}
        if cur is None or rank[s] > rank.get(cur, -1):
            status[key] = s
    cov = {}
    for cc, ot, t, _ in jc.execute(
            "select country, objtype, best_tier, n_sources from coverage"):
        if t is not None:
            cov[cc] = min(cov.get(cc, t), t)
    with _rows(out, "tracking_matrix.csv") as f:
        w = csv.writer(f)
        w.writerow(["country", "goal", "status", "best_tier_in_corpus"])
        countries = sorted({c for c, _ in status} | set(cov))
        goals = sorted({g for _, g in status})
        for cc in countries:
            for g in goals:
                s = status.get((cc, g), "not-processed")
                w.writerow([cc, g, s, cov.get(cc, "")])

    # bibliography of cited docs
    with _rows(out, "bibliography.csv") as f:
        w = csv.writer(f)
        w.writerow(["rel_path", "sha256", "tier", "ingest_date"])
        for sha, rel, tier, ing in reg.execute(
                "select sha256, rel_path, tier, ingest_date from files"):
            if sha in cited:
                w.writerow([rel, sha, tier, ing])

    n = con.execute("select count(*) from decisions").fetchone()[0]
    with open(out / "summary.md", "w", encoding="utf-8") as f:
        f.write(f"# Run {run_id} summary\n\nDecisions: {n}\n\n")
        f.write("| verdict | n |\n|---|---|\n")
        for v, c in con.execute("select verdict, count(*) from decisions "
                                "group by 1 order by 2 desc"):
            f.write(f"| {v} | {c} |\n")
        f.write("\n| confidence | n |\n|---|---|\n")
        for v, c in con.execute("select confidence, count(*) from decisions "
                                "where verdict='improve' group by 1"):
            f.write(f"| {v} | {c} |\n")
        f.write(f"\npatch_eligible: {con.execute('select count(*) from decisions where patch_eligible=1').fetchone()[0]}\n")
    print(f"reports -> {out}")


def _findings(r):
    fs = r.get("findings")
    if fs is None:
        try:
            fs = json.loads(r["raw_response"]["text"]).get("findings", [])
        except (ValueError, TypeError, KeyError):
            fs = []
    for fd in fs:
        fd.setdefault("evidence", r.get("evidence", [])[:1])
    return fs


if __name__ == "__main__":
    report(sys.argv[1] if len(sys.argv) > 1 else None)
