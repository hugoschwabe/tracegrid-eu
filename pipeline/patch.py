import json
import os
import re
import sqlite3
import subprocess
import sys
import xml.etree.ElementTree as ET

from . import config as C
from .util import latest_run, now_iso, sha256_file

FILES = {"CH4": C.CH4_XML, "H2": C.H2_XML}
OUT = {"CH4": C.TOPO_NAMES["CH4"][0], "H2": C.TOPO_NAMES["H2"][0]}
_TARGET = re.compile(r"(ELEMENT|NODE)\[id=(\d+)\]")

# manual review 2026-11-14: tpp entsoe_id proposals were Nodes_Info internal
# ids / NUTS codes, ic country_pair proposals were NUTS codes - not the real
# semantics; hold until re-sourced from ENTSO-E Unit Maps.
EXCLUDE_ATTRS = {"params.entsoe_id", "params.country_pair"}


def _excluded_ops(rec):
    bad = set()
    ev = rec.get("evidence", [])
    for f in rec.get("findings", []):
        if f.get("attr") in EXCLUDE_ATTRS:
            bad.add((str(f.get("object_id")), f["attr"]))
        elif f.get("attr") == "diameter":
            quotes = " ".join(ev[i].get("quote") or ""
                              for i in f.get("evidence_idx", [])
                              if i < len(ev))
            mops = [float(x) for x in re.findall(r"MOP[= ]([\d.]+)", quotes)]
            if mops and max(mops) < C.NUMERIC_MIN_MOP:
                bad.add((str(f.get("object_id")), f["attr"]))
    out = []
    for op in rec.get("ops", []):
        m = _TARGET.match(op["target"])
        if m and (m.group(2), op["attr"]) in bad:
            continue
        out.append(op)
    return out


def _next_version():
    C.TOPOLOGIES.mkdir(exist_ok=True)
    ns = [int(d[1:]) for d in os.listdir(C.TOPOLOGIES)
          if re.fullmatch(r"v\d{4}", d)]
    return max(ns, default=0) + 1


def _index(root):
    eidx, nidx = {}, {}
    for el in root.iter("ELEMENT"):
        eidx[el.get("id")] = el
    nodes = root.find("NODES")
    if nodes is not None:
        for el in nodes.findall("NODE"):
            nidx[el.get("id")] = el
    for el in root.iter("NODE"):
        nidx.setdefault(el.get("id"), el)
    return eidx, nidx


def _same(cur, old):
    if str(cur) == str(old):
        return True
    try:
        return float(cur) == float(old)
    except (TypeError, ValueError):
        return False


def _latest_file(topo):
    ns = sorted(int(d[1:]) for d in os.listdir(C.TOPOLOGIES)
                if re.fullmatch(r"v\d{4}", d)) if C.TOPOLOGIES.exists() else []
    for n in reversed(ns):
        for name in C.TOPO_NAMES[topo]:
            p = C.TOPOLOGIES / f"v{n:04d}" / name
            if p.exists():
                return p
    return FILES[topo]


def apply_ops(topo, ops, out_path):
    tree = ET.parse(_latest_file(topo))
    root = tree.getroot()
    eidx, nidx = _index(root)
    applied, skipped = [], []
    seen = {}
    for op in ops:
        m = _TARGET.match(op["target"])
        if not m:
            skipped.append((op, "bad target"))
            continue
        key = (op["target"], op["attr"])
        if key in seen and str(seen[key]) != str(op["new"]):
            skipped.append((op, "conflicts with another decision's op"))
            continue
        seen.setdefault(key, op["new"])
        kind, oid = m.group(1), m.group(2)
        el = (eidx if kind == "ELEMENT" else nidx).get(oid)
        if el is None:
            skipped.append((op, "target not found"))
            continue
        cur = el.get(op["attr"])
        if op.get("old") not in (None, "") and cur is not None \
                and not _same(cur, op["old"]):
            skipped.append((op, f"old mismatch (file has {cur})"))
            continue
        el.set(op["attr"], str(op["new"]))
        applied.append(op)
    tree.write(out_path, encoding="UTF-8", xml_declaration=True)
    return applied, skipped


def integrity(topo, out_path, applied):
    problems = []
    tree = ET.parse(out_path)
    root = tree.getroot()
    node_ids = set()
    elem_ids = []
    for el in root.iter("NODE"):
        node_ids.add(el.get("id"))
    for el in root.iter("ELEMENT"):
        i = el.get("id")
        elem_ids.append(i)
        for ch in el.findall("NODE"):
            if ch.get("id") not in node_ids:
                problems.append(f"element {i}: dangling NODE ref {ch.get('id')}")
    dup = len(elem_ids) - len(set(elem_ids))
    if dup:
        problems.append(f"{dup} duplicate element ids")
    for op in applied:
        if op["attr"] == "diameter":
            try:
                v = float(op["new"])
            except ValueError:
                problems.append(f"non-numeric DN {op}")
                continue
            if not (C.DN_RANGE[0] <= v <= C.DN_RANGE[1]):
                problems.append(f"DN out of range: {op}")
    return problems


def patch(run_id=None, simtools=False):
    if not run_id:
        run_id = latest_run()
        if not run_id:
            sys.exit("no runs")
        print(f"using latest run {run_id}")
    db = C.RUNS / run_id / "decisions.db"
    con = sqlite3.connect(db)
    cols = [r[1] for r in con.execute("PRAGMA table_info(decisions)")]
    if "applied" not in cols:
        con.execute("alter table decisions add column applied text")
    rows = con.execute("select job_id, record from decisions "
                       "where patch_eligible=1 and (applied is null)").fetchall()
    ops_by_topo, decision_ids = {}, []
    n_excl = 0
    for job_id, rec in rows:
        r = json.loads(rec)
        ops = _excluded_ops(r)
        n_excl += len(r.get("ops", [])) - len(ops)
        for op in ops:
            ops_by_topo.setdefault(r["scope"]["topology"], []).append(
                (job_id, op))
        decision_ids.append(job_id)
    if n_excl:
        print(f"review filter: excluded {n_excl} ops "
              f"(tpp entsoe_id, ic country_pair, dn with only MOP<30 evidence)")
    if not ops_by_topo:
        print("no patch-eligible ops")
        return
    v = f"v{_next_version():04d}"
    vdir = C.TOPOLOGIES / v
    vdir.mkdir()
    manifest = {"version": v, "run_id": run_id, "created_utc": now_iso(),
                "applied_decision_ids": [], "parent": {},
                "outputs": {}, "skipped": []}
    try:
        manifest["git_commit"] = subprocess.run(
            ["git", "rev-parse", "HEAD"], capture_output=True, text=True,
            cwd=C.ROOT).stdout.strip()
    except OSError:
        manifest["git_commit"] = ""
    ok_all = True
    applied_decision_ids = set()
    for topo, pairs in ops_by_topo.items():
        src = _latest_file(topo)
        out = vdir / OUT[topo]
        applied, skipped = apply_ops(topo, [op for _, op in pairs], out)
        applied_ids = {id(o) for o in applied}
        for job_id, op in pairs:
            if id(op) in applied_ids:
                applied_decision_ids.add(job_id)
        problems = integrity(topo, out, applied)
        manifest["parent"][src.name] = sha256_file(src)
        manifest["outputs"][src.name] = {
            "sha256": sha256_file(out), "ops_applied": len(applied),
            "integrity": "ok" if not problems else problems}
        manifest["skipped"] += [{"topology": topo, "op": o, "why": w}
                                for o, w in skipped]
        if problems:
            ok_all = False
            print(f"INTEGRITY FAIL {src.name}: {problems}")
        else:
            print(f"{src.name}: {len(applied)} ops applied, integrity ok "
                  f"({len(skipped)} skipped)")
    if not ok_all:
        for f in vdir.iterdir():
            os.remove(f)
        vdir.rmdir()
        sys.exit("integrity failed, version rolled back")
    manifest["applied_decision_ids"] = sorted(applied_decision_ids)
    (vdir / "manifest.json").write_text(
        json.dumps(manifest, indent=1, ensure_ascii=False), encoding="utf-8")
    con.executemany("update decisions set applied=? where job_id=?",
                    [(v, j) for j in applied_decision_ids])
    con.executemany("update decisions set applied='held' where job_id=? "
                    "and applied is null",
                    [(j,) for j in decision_ids])
    con.commit()
    print(f"wrote {vdir}")
    return v


if __name__ == "__main__":
    patch(sys.argv[1] if len(sys.argv) > 1 else None)
