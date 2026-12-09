"""Network provenance atlas: proof class for every object x aspect.

CH4 is grounded observationally (route match against surveyed map layers),
H2 by plan documents (TYNDP project attribution) and by repurposing evidence
(an existing gas pipe at the same corridor). Objects with neither are
explicit gaps, so coverage claims stay honest.
"""
import json
import re
import sqlite3
import sys

from . import config as C
from .util import sha256_file

OBS_EXIST_KM = 2.0
OBS_ATTR_KM = 0.5

TARGET_RE = re.compile(r"(ELEMENT|NODE)\[id=(\d+)\]")


def _applied_proof():
    """obj -> {aspect: evidence} from every version manifest's applied ops."""
    proof = {}
    import os
    for d in sorted(os.listdir(C.TOPOLOGIES)) if C.TOPOLOGIES.exists() else []:
        mf = C.TOPOLOGIES / d / "manifest.json"
        if not mf.exists() or not re.fullmatch(r"v\d{4}", d):
            continue
        m = json.loads(mf.read_text(encoding="utf-8"))
        run = m.get("run_id")
        dj = C.RUNS / run / "decisions.jsonl" if run else None
        if not dj or not dj.exists():
            continue
        by_id = {}
        for line in dj.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            by_id[r["job_id"]] = r
        skips = {(s["topology"], s["op"]["target"], s["op"]["attr"],
                  s["op"]["new"]) for s in m.get("skipped", [])}
        for jid in m.get("applied_decision_ids", []):
            r = by_id.get(jid)
            if not r:
                continue
            topo = r["scope"]["topology"]
            for op in r.get("ops", []):
                if (topo, op["target"], op["attr"], op["new"]) in skips:
                    continue
                mt = TARGET_RE.match(op["target"])
                if not mt:
                    continue
                kind, oid = mt.group(1), mt.group(2)
                aspect = {"diameter": "dn", "alias": "alias",
                          "lon": "coords", "lat": "coords",
                          "x": "coords", "y": "coords"}.get(op["attr"])
                if not aspect:
                    continue
                key = f"{topo}:{oid}"
                if kind == "ELEMENT" and aspect == "coords":
                    continue
                proof.setdefault(key, {})[aspect] = {
                    "class": "decision", "decision": jid, "version": d,
                    "new": op["new"]}
    return proof


def _route_best():
    """obj -> best (min dist) route matches {dist, files, tiers}."""
    jc = sqlite3.connect(C.JOINS_DB)
    rc = sqlite3.connect(C.REGISTRY_DB)
    tiers = {p: t for p, t in rc.execute("select rel_path, tier from files")}
    best = {}
    for obj, ref, dist in jc.execute(
            "select obj, ref_file, dist_km from route_match"):
        b = best.setdefault(obj, {"dist": dist, "files": [ref]})
        if dist < b["dist"] - 1e-9:
            best[obj] = {"dist": dist, "files": [ref]}
        elif abs(dist - b["dist"]) <= 1e-9 and ref not in b["files"]:
            b["files"].append(ref)
    for obj, b in best.items():
        ts = [tiers.get(f) for f in b["files"]]
        b["tier"] = min((t for t in ts if t is not None), default=None)
    return best


def _h2_project():
    jc = sqlite3.connect(C.JOINS_DB)
    out = {}
    for obj, code, proj, year, dn, maturity, rel in jc.execute(
            "select obj, code, project, year, dn_mm, maturity, rel "
            "from h2_match where method <> 'spanish_map'"):
        cur = out.get(obj)
        if cur is None or (maturity or "") > (cur["maturity"] or ""):
            out[obj] = {"code": code, "project": proj, "year": year,
                        "dn_mm": dn, "maturity": maturity, "source": rel}
    return out


def _h2_repurposing():
    jc = sqlite3.connect(C.JOINS_DB)
    out = {}
    for hid, cid, dist in jc.execute(
            "select h2_id, ch4_id, dist_km from h2_corroborated"):
        key = f"H2:{hid}"
        if key not in out or dist < out[key]["dist"]:
            out[key] = {"ch4_id": cid, "dist": dist}
    return out


def build():
    out = C.REPORTS / "atlas"
    out.mkdir(parents=True, exist_ok=True)
    dec = _applied_proof()
    routes = _route_best()
    h2proj = _h2_project()
    h2rep = _h2_repurposing()

    tc = sqlite3.connect(C.TOPOLOGY_DB)
    stats = {}
    n_rec = 0
    with open(out / "atlas.jsonl", "w", encoding="utf-8") as f:
        for kind, table in (("element", "elements"), ("node", "nodes")):
            cols = ("topology, id, type, country, length_km" if kind ==
                    "element" else "topology, id, 'node', country, NULL")
            for topo, oid, otype, country, km in tc.execute(
                    f"select {cols} from {table}"):
                key = f"{topo}:{oid}"
                country = country or "?"
                d = dec.get(key, {})
                rm = routes.get(key)
                ev, cls = {}, {}
                if topo == "CH4":
                    if kind == "element":
                        if rm and rm["dist"] <= OBS_EXIST_KM:
                            cls["existence"] = "observed"
                            ev["existence"] = {"dist_km": rm["dist"],
                                               "sources": rm["files"][:3],
                                               "tier": rm["tier"]}
                        else:
                            cls["existence"] = "gap"
                        if "dn" in d:
                            cls["dn"] = "decision"
                            ev["dn"] = d["dn"]
                        elif rm and rm["dist"] <= OBS_ATTR_KM:
                            cls["dn"] = "observed-attr"
                            ev["dn"] = {"dist_km": rm["dist"],
                                        "sources": rm["files"][:3],
                                        "tier": rm["tier"]}
                        else:
                            cls["dn"] = "gap"
                    else:
                        cls["existence"] = "decision" if "coords" in d \
                            else "gap"
                        if "coords" in d:
                            ev["existence"] = d["coords"]
                    cls["alias"] = "decision" if "alias" in d else "gap"
                    if "alias" in d:
                        ev["alias"] = d["alias"]
                else:
                    rep = h2rep.get(key)
                    if "dn" in d or "coords" in d or (rep and
                                                      rep["dist"] <= OBS_EXIST_KM):
                        cls["existence"] = "repurposed"
                        ev["existence"] = ({"via_ch4": rep["ch4_id"],
                                            "dist_km": rep["dist"]}
                                           if rep else d.get("dn", d.get("coords")))
                    elif rm and rm["dist"] <= OBS_EXIST_KM:
                        cls["existence"] = "observed"
                        ev["existence"] = {"dist_km": rm["dist"],
                                           "sources": rm["files"][:3],
                                           "tier": rm["tier"]}
                    else:
                        cls["existence"] = "gap"
                    if "dn" in d:
                        cls["dn"] = "decision"
                        ev["dn"] = d["dn"]
                    else:
                        cls["dn"] = "gap"
                    hp = h2proj.get(key)
                    if "alias" in d:
                        cls["project"] = "decision"
                        ev["project"] = d["alias"]
                    elif hp:
                        cls["project"] = "project"
                        ev["project"] = hp
                    else:
                        cls["project"] = "gap"
                rec = {"obj": key, "kind": kind, "type": otype,
                       "country": country, "length_km": km, "classes": cls,
                       "evidence": ev}
                f.write(json.dumps(rec, ensure_ascii=False,
                                   separators=(",", ":")) + "\n")
                for a, c in cls.items():
                    k = stats.setdefault((country, topo, kind, a), {})
                    k[c] = k.get(c, 0) + 1
                    if c != "gap":
                        k["_km_ground"] = k.get("_km_ground", 0) + (km or 0)
                n_rec += 1

    _html(out, stats)
    _manifest(out)
    print(f"atlas: {n_rec} objects -> {out/'atlas.jsonl'}")
    for tp in ("CH4", "H2"):
        for a in (("existence", "dn", "alias") if tp == "CH4"
                  else ("existence", "dn", "project")):
            tot = {c: 0 for c in ("decision", "observed", "observed-attr",
                                  "repurposed", "project", "gap")}
            for (tc_, t, kind, at), d in stats.items():
                if at == a and kind == "element" and t == tp:
                    for c in tot:
                        tot[c] += d.get(c, 0)
            g = sum(v for c, v in tot.items() if c != "gap")
            tt = g + tot["gap"]
            if tt:
                print(f"  {tp} {a}: grounded {g}/{tt} ({100*g/tt:.1f}%) "
                      f"{tot}")
    return stats


def _html(out, stats):
    aspects = ["existence", "dn", "project"]
    countries = sorted({k[0] for k in stats})
    rows = []
    for cc in countries:
        cells = [cc]
        for tp in ("CH4", "H2"):
            for a in aspects:
                d = stats.get((cc, tp, "element", a)) or {}
                g = sum(v for c, v in d.items() if not c.startswith("_")
                        and c != "gap")
                t = g + d.get("gap", 0)
                cells.append(f"{g}/{t}" if t else "-")
        rows.append(cells)

    def agg(tp, a):
        d = {}
        for (cc, t, kind, at), v in stats.items():
            if t == tp and at == a and kind == "element":
                for c, n in v.items():
                    d[c] = d.get(c, 0) + n
        g = sum(v for c, v in d.items() if not c.startswith("_")
                and c != "gap")
        t = g + d.get("gap", 0)
        return f"{100*g/t:.1f}%" if t else "-"

    head = ("<tr><th>country</th>" +
            "".join(f"<th>{tp} {a}</th>" for tp in ("CH4", "H2")
                    for a in aspects) + "</tr>")
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>"
                   for r in rows)
    html = f"""<!doctype html><meta charset=utf-8>
<title>Provenance atlas</title>
<style>body{{font-family:sans-serif}}td,th{{border:1px solid #999;
padding:2px 6px;font-size:12px}}table{{border-collapse:collapse}}</style>
<h1>Network provenance atlas</h1>
<p>CH4 grounded by observation (route match &le;{OBS_EXIST_KM} km,
attribute values &le;{OBS_ATTR_KM} km); H2 by TYNDP project attribution or
repurposing evidence (&le;{OBS_EXIST_KM} km to an existing gas pipe).
decision = attribute changed by a gated, proven decision.</p>
<p><b>Element grounding totals</b> &mdash;
CH4 existence {agg("CH4", "existence")}, CH4 dn {agg("CH4", "dn")},
H2 existence {agg("H2", "existence")}, H2 project {agg("H2", "project")}</p>
<table>{head}{body}</table>
"""
    (out / "atlas.html").write_text(html, encoding="utf-8")


def _manifest(out):
    inputs = [C.JOINS_DB, C.CLAIMS_DB, C.REGISTRY_DB, C.TOPOLOGY_DB,
              C.MANIFEST]
    import os
    for d in sorted(os.listdir(C.TOPOLOGIES)):
        if re.fullmatch(r"v\d{4}", d):
            inputs += sorted(C.TOPOLOGIES.glob(f"{d}/*.XML"))
    for run in sorted(os.listdir(C.RUNS)):
        dj = C.RUNS / run / "decisions.jsonl"
        if dj.exists():
            inputs.append(dj)
    man = {"inputs": {str(p.relative_to(C.ROOT)): sha256_file(p)
                      for p in inputs},
           "thresholds": {"existence_km": OBS_EXIST_KM,
                          "attribute_km": OBS_ATTR_KM}}
    man["atlas_sha256"] = sha256_file(out / "atlas.jsonl")
    (out / "manifest.json").write_text(
        json.dumps(man, indent=1, sort_keys=True), encoding="utf-8")


def check():
    mf = json.loads((C.REPORTS / "atlas" / "manifest.json").read_text(
        encoding="utf-8"))
    bad = [p for p, h in mf["inputs"].items()
           if sha256_file(C.ROOT / p) != h]
    if bad:
        print(f"STALE: {len(bad)} inputs changed since atlas build:")
        for p in bad[:10]:
            print(" ", p)
        return 1
    if sha256_file(C.REPORTS / "atlas" / "atlas.jsonl") != mf["atlas_sha256"]:
        print("STALE: atlas.jsonl hash mismatch")
        return 1
    print(f"ATLAS CURRENT: {len(mf['inputs'])} input hashes verified")
    return 0


if __name__ == "__main__":
    if "--check" in sys.argv:
        sys.exit(check())
    build()
