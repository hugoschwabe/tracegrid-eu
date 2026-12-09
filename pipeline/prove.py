import argparse
import json
import os
import re
import sqlite3
import sys
import xml.etree.ElementTree as ET

from . import config as C
from .util import jl_read, latest_run, sha256_bytes, sha256_file

REQUIRED = ["job_id", "run_id", "scope", "verdict", "confidence",
            "patch_eligible", "gates", "inputs"]
FILES = {"NEW_CH4_TOPO.XML": "CH4", "NEW_H2_TOPO.XML": "H2",
         "EU_BASE_11.XML": "CH4", "EU_H2_CS_2050.XML": "H2"}
_TARGET = re.compile(r"(ELEMENT|NODE)\[id=(\d+)\]")

_text_cache = {}


def _text(sha):
    if sha not in _text_cache:
        if len(_text_cache) > 16:
            _text_cache.clear()
        p = C.TEXT / (sha + ".md")
        _text_cache[sha] = p.read_text(encoding="utf-8", errors="replace") \
            if p.exists() else None
    return _text_cache[sha]


def _attrs_by_id(path):
    out = {}
    for ev, el in ET.iterparse(path):
        if ev == "end" and el.tag in ("ELEMENT", "NODE") and el.get("id"):
            out[(el.tag, el.get("id"))] = dict(el.attrib)
            el.clear()
    return out


def _parent_file(d, fname, phash):
    """File the version d was built from: any version file (or the original)
    whose hash equals the manifest's recorded parent hash - version numbers
    do not necessarily reflect chain order."""
    cands = []
    topo = FILES.get(fname)
    names = [fname] + ([f for f, t in FILES.items() if t == topo and f != fname]
                       if topo else [])
    for name in names:
        if (C.ORIGINALS / name).exists():
            cands.append(C.ORIGINALS / name)
        cands.append(C.ROOT / name)
        for x in os.listdir(C.TOPOLOGIES):
            if re.fullmatch(r"v\d{4}", x) and x != d:
                cands.append(C.TOPOLOGIES / x / name)
    for c in cands:
        if c.exists() and sha256_file(c) == phash:
            return c
    return None


def prove(run_id=None):
    fails = []
    if not run_id:
        run_id = latest_run()
        if not run_id:
            print("no runs")
            return 1
    dj = C.RUNS / run_id / "decisions.jsonl"
    if not dj.exists():
        print("run has no decisions.jsonl - run `collect` first")
        return 1

    # 1. schema + uniqueness + ULID order
    lines = dj.read_text(encoding="utf-8").splitlines()
    recs, prev = {}, ""
    for i, line in enumerate(lines):
        try:
            r = json.loads(line)
        except ValueError:
            fails.append(f"line {i}: not JSON")
            continue
        for k in REQUIRED:
            if k not in r:
                fails.append(f"{r.get('job_id', i)}: missing {k}")
        if r["job_id"] in recs:
            fails.append(f"duplicate job_id {r['job_id']}")
        if prev and r["job_id"] < prev:
            fails.append(f"ULID order broken at {r['job_id']}")
        prev = r["job_id"]
        recs[r["job_id"]] = (r, line)
    print(f"1. records: {len(recs)} checked")

    # 2. evidence chain: file hash + quote offsets
    reg = sqlite3.connect(C.REGISTRY_DB)
    rel_by_sha = {s: p for p, s in reg.execute("select rel_path, sha256 from files")}
    n_ev = 0
    manifest_hashes = {r["sha256"] for r in
                       json.loads(C.MANIFEST.read_text(encoding="utf-8"))}
    for jid, (r, _) in recs.items():
        for e in r.get("evidence", []):
            n_ev += 1
            sha = e["doc_hash"]
            rel = e.get("source_id") or rel_by_sha.get(sha)
            src = C.SOURCES / rel if rel else None
            if not src or not src.exists():
                fails.append(f"{jid}: evidence source missing {rel}")
                continue
            if sha256_file(src) != sha:
                fails.append(f"{jid}: doc_hash mismatch {rel}")
            if sha not in manifest_hashes:
                fails.append(f"{jid}: doc not in manifest {rel}")
            t = _text(sha)
            a, b = e["char_offsets"]
            if t is None or t[a:b] != e["quote"]:
                fails.append(f"{jid}: quote not at offsets in {rel}@{e['locator']}")
    print(f"2. evidence entries: {n_ev} checked")

    # 3./4. tier rule + gate recompute for patch_eligible
    n_pe = 0
    for jid, (r, _) in recs.items():
        if not r.get("patch_eligible"):
            continue
        n_pe += 1
        tiers = [e["tier"] for e in r.get("evidence", []) if e.get("tier")]
        if not tiers:
            fails.append(f"{jid}: patch_eligible without evidence")
            continue
        best = min(tiers)
        if r["confidence"] == "A" and best > 2:
            fails.append(f"{jid}: A-confidence with tier {best}")
        if best > 4:
            fails.append(f"{jid}: tier {best} cannot patch")
        if r.get("critic", {}).get("verdict") != "agree":
            fails.append(f"{jid}: patch_eligible without critic agreement")
        if r.get("verdict") != "improve":
            fails.append(f"{jid}: patch_eligible with verdict {r['verdict']}")
        for op in r.get("ops", []):
            if op["attr"] == "diameter":
                v = float(op["new"])
                if not (C.DN_RANGE[0] <= v <= C.DN_RANGE[1]):
                    fails.append(f"{jid}: DN {v} out of whitelist")
                if best == 4:
                    fails.append(f"{jid}: numeric DN change from tier-4 evidence")
    print(f"3./4. patch-eligible: {n_pe} checked")

    # 5. XML <-> ledger consistency
    n_diff = 0
    _ledger_cache = {}
    if C.TOPOLOGIES.exists():
        for d in sorted(os.listdir(C.TOPOLOGIES)):
            mf = C.TOPOLOGIES / d / "manifest.json"
            if not mf.exists() or not re.fullmatch(r"v\d{4}", d):
                continue
            m = json.loads(mf.read_text(encoding="utf-8"))
            vrecs = recs
            vrun = m.get("run_id")
            if vrun and vrun != run_id:
                if vrun not in _ledger_cache:
                    vdj = C.RUNS / vrun / "decisions.jsonl"
                    _ledger_cache[vrun] = {}
                    if vdj.exists():
                        for line in vdj.read_text(encoding="utf-8").splitlines():
                            try:
                                rr = json.loads(line)
                            except ValueError:
                                continue
                            _ledger_cache[vrun][rr["job_id"]] = rr
                vrecs = {k: (v, "") for k, v in _ledger_cache[vrun].items()}
            ledger_ops = {}
            for jid in m["applied_decision_ids"]:
                r = vrecs.get(jid, (None,))[0]
                if not r:
                    fails.append(f"{d}: decision {jid} not in ledger")
                    continue
                tset = ledger_ops.setdefault(r["scope"]["topology"], set())
                for op in r.get("ops", []):
                    tset.add((op["target"], op["attr"], op["new"]))
            skipped = {}
            for s in m.get("skipped", []):
                op = s["op"]
                skipped.setdefault(s["topology"], set()).add(
                    (op["target"], op["attr"], op["new"]))
            for fname, info in m["outputs"].items():
                topo = FILES.get(fname)
                if not topo:
                    continue
                lops = ledger_ops.get(topo, set()) - skipped.get(topo, set())
                if info["sha256"] != sha256_file(C.TOPOLOGIES / d / fname):
                    fails.append(f"{d}/{fname}: output hash mismatch")
                pf = _parent_file(d, fname, m["parent"].get(fname))
                if pf is None:
                    fails.append(f"{d}/{fname}: no file matches recorded "
                                 f"parent hash (chain broken?)")
                    continue
                base = _attrs_by_id(pf)
                new = _attrs_by_id(C.TOPOLOGIES / d / fname)
                xml_ops = set()
                for key, na in new.items():
                    oa = base.get(key, {})
                    for a, v in na.items():
                        if oa.get(a) != v:
                            xml_ops.add((f"{key[0]}[id={key[1]}]", a, v))
                            n_diff += 1
                if xml_ops - lops:
                    for o in sorted(xml_ops - lops)[:10]:
                        fails.append(f"{d}/{fname}: unsourced mutation {o}")
                if lops - xml_ops:
                    for o in sorted(lops - xml_ops)[:10]:
                        fails.append(f"{d}/{fname}: ledger op not in XML {o}")
    print(f"5. xml diffs: {n_diff} checked")

    # 6. manifest pin
    msha = sha256_file(C.MANIFEST)
    bad = [j for j, (r, _) in recs.items()
           if r["inputs"].get("corpus_manifest_sha256") not in (msha, None, "")]
    if bad:
        fails.append(f"manifest hash drift in {len(bad)} decisions")
    print(f"6. manifest pin: {len(bad)} mismatches")

    # certs (hash chained)
    certs = C.PROVE / "certs"
    certs.mkdir(parents=True, exist_ok=True)
    by_obj = {}
    for jid, (r, line) in recs.items():
        rh = sha256_bytes(line.encode())
        for oid in r["scope"]["object_ids"]:
            by_obj.setdefault(oid, []).append((jid, rh))
    for oid, lst in by_obj.items():
        prev_h, entries = "", []
        for jid, rh in sorted(lst):
            prev_h = sha256_bytes((prev_h + rh).encode())
            entries.append({"decision_id": jid, "record_hash": rh,
                            "chain_hash": prev_h})
        (certs / f"{oid}.json").write_text(
            json.dumps({"object_id": oid, "entries": entries,
                        "cert_hash": prev_h}, indent=1), encoding="utf-8")
    print(f"certs: {len(by_obj)} objects")

    rep = C.REPORTS / run_id
    rep.mkdir(parents=True, exist_ok=True)
    with open(rep / "audit_report.md", "w", encoding="utf-8") as f:
        f.write(f"# Audit report run {run_id}\n\n")
        f.write(f"decisions: {len(recs)}  failures: {len(fails)}\n\n")
        for x in fails:
            f.write(f"- {x}\n")
    if fails:
        print(f"FAIL: {len(fails)} problems (see {rep/'audit_report.md'})")
        for x in fails[:15]:
            print("  -", x)
        return 1
    print("PROVABLE: exit 0")
    return 0


def explain(fname, elem_id, attr, run_id=None):
    if not run_id:
        run_id = latest_run()
    if not run_id:
        print("no runs")
        return
    db = C.RUNS / run_id / "decisions.db"
    hit = False
    for (rec,) in sqlite3.connect(db).execute("select record from decisions"):
        r = json.loads(rec)
        relevant = [o for o in r.get("ops", [])
                    if str(elem_id) in o["target"] and o["attr"] == attr]
        findings = [f for f in r.get("findings", [])
                    if str(f.get("object_id")) == str(elem_id)]
        if not relevant and not findings:
            continue
        hit = True
        print(f"decision {r['job_id']}  verdict={r.get('verdict')} "
              f"confidence={r.get('confidence')} "
              f"patch_eligible={r.get('patch_eligible')}")
        print(f"  scope: {r['scope']['topology']}/{r['scope']['country']}/"
              f"{r['scope']['object_type']}/{r['scope']['attr_bucket']}")
        for cl in r["inputs"]["claims"]:
            print(f"  S0: {cl['s0_join']}: {cl['s0_result'][:160]}")
        print(f"  LLM saw {len(r['inputs']['retrieval']['snippets'])} snippets, "
              f"prompt sha {r['inputs']['prompt']['sha256'][:8]}, "
              f"model {r['inputs']['prompt']['model_id']}")
        for f in findings:
            print(f"  finding: {f.get('attr')} {f.get('old')} -> "
                  f"{f.get('proposed')} conf={f.get('eff_confidence', f.get('confidence'))}")
            for e in f.get("evidence", []):
                print(f"    evidence: {e['source_id']}@{e['locator']} "
                      f"tier {e['tier']}: {e['quote'][:120]}")
        for o in relevant:
            print(f"  op: {o['target']} {o['attr']}: {o['old']} -> {o['new']}")
        print(f"  gates: {json.dumps(r.get('gates', {}))[:300]}")
        print(f"  critic: {r.get('critic', {}).get('verdict')} "
              f"{r.get('critic', {}).get('notes', '')[:120]}")
        for g in r.get("gaps", []):
            print(f"  gap: {g}")
    if not hit:
        print("no decision found for", fname, elem_id, attr)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", nargs="?", default="prove")
    ap.add_argument("args", nargs="*")
    a = ap.parse_args()
    if a.mode == "explain":
        explain(*a.args)
        sys.exit(0)
    sys.exit(prove(a.args[0] if a.args else None))
