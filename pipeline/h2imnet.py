"""Pipes for corridors that only h2inframap.eu shows.

The ENTSOG hydrogen map carries real corridor geometry for projects our
network does not have yet.  Every part of those corridors that lies further
than COVER_KM from any pipe we already have is inserted as new pipes, using
the source geometry; parts that merely run next to an existing pipe are
dropped.  Chains are stitched to the nearest network node so they do not
float, and every inserted element is written to a Prueflog.
"""
import csv
import json
import math
import xml.etree.ElementTree as ET

from . import config as C
from . import editor as E
from .geo import Grid
from .joins import H2IM_LAYERS, H2IM_PSRC

SRC = C.SOURCES / "h2inframap"
ALIAS_TAG = "H2IMN"
COVER_KM = 10.0      # closer to an existing pipe -> already represented
STEP_KM = 2.0        # sampling distance along the source geometry
MIN_RUN_KM = 15.0    # shorter slivers are not worth a pipe
DEDUP_KM = 5.0       # two projects sharing a corridor become one pipe
SPLIT_KM = 25.0      # longest single pipe we emit
SMOOTH_KM = 1.0      # Douglas-Peucker tolerance
STITCH_KM = 25.0     # connector to the nearest network node
DN_ASSUMED = "1000.0"


def _clean(v):
    s = str(v or "").strip()
    return "" if s.lower() in ("", "none", "no data available", "n/a") else s


def _corridors():
    """Source corridors, longest first, as lists of lon/lat parts."""
    out = []
    for lay in H2IM_LAYERS:
        p = SRC / f"{lay}.geojson"
        if not p.exists():
            continue
        for f in json.loads(p.read_text(encoding="utf-8")).get("features", []):
            geom = f.get("geometry") or {}
            pr = f.get("properties") or {}
            parts = ([geom["coordinates"]] if geom.get("type") == "LineString"
                     else geom.get("coordinates") or [])
            parts = [q for q in parts if len(q) > 1]
            if not parts:
                continue
            ln = sum(E._hav(a, b) for q in parts for a, b in zip(q, q[1:]))
            out.append({"layer": lay, "project": _clean(pr.get("Project_Na")),
                        "operator": _clean(pr.get("Promoter_N")),
                        "pci": _clean(pr.get("PCI_PMI")),
                        "year": _clean(pr.get("Commission")),
                        "kind": _clean(pr.get("Project_Ty")),
                        "parts": parts, "len": round(ln)})
    out.sort(key=lambda c: -c["len"])
    return out


def _densify(part, step=STEP_KM):
    """points every ~step km along a coordinate list."""
    out = [part[0]]
    for a, b in zip(part, part[1:]):
        d = E._hav(a, b)
        k = max(1, int(d / step + 0.999))
        for i in range(1, k + 1):
            t = i / k
            out.append((a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])))
    return out


def _simplify(pts, tol=SMOOTH_KM):
    """Douglas-Peucker with distances measured on a local flat plane."""
    if len(pts) < 3:
        return list(pts)
    lat0 = math.cos(sum(p[1] for p in pts) / len(pts) * math.pi / 180)

    def xy(p):
        return (p[0] * 111.32 * lat0, p[1] * 110.57)

    def seg_d(p, a, b):
        (px, py), (ax, ay), (bx, by) = xy(p), xy(a), xy(b)
        dx, dy = bx - ax, by - ay
        if dx == dy == 0:
            return math.hypot(px - ax, py - ay)
        t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx +
                                                                    dy * dy)))
        return math.hypot(px - ax - t * dx, py - ay - t * dy)

    def rec(a, b):
        if b - a < 2:
            return [pts[a]]
        dm, bi = -1.0, -1
        for i in range(a + 1, b):
            d = seg_d(pts[i], pts[a], pts[b])
            if d > dm:
                dm, bi = d, i
        if dm > tol:
            return rec(a, bi) + rec(bi, b)
        return [pts[a]]

    out = rec(0, len(pts) - 1) + [pts[-1]]
    return out


def _despur(pts, max_ang=25.0):
    """Drop vertices where the line folds back on itself: the source has a
    few spurs, and a pipe that doubles back cannot be modelled."""
    def ang(a, b, c):
        lat0 = math.cos(b[1] * math.pi / 180)
        v1 = ((a[0] - b[0]) * 111.32 * lat0, (a[1] - b[1]) * 110.57)
        v2 = ((c[0] - b[0]) * 111.32 * lat0, (c[1] - b[1]) * 110.57)
        n = math.hypot(*v1) * math.hypot(*v2)
        if not n:
            return 0.0
        return math.degrees(math.acos(max(-1.0, min(1.0, (v1[0] * v2[0] +
                                                          v1[1] * v2[1]) / n))))

    out, changed = list(pts), True
    while changed and len(out) > 2:
        changed, keep = False, [out[0]]
        for i in range(1, len(out) - 1):
            if ang(keep[-1], out[i], out[i + 1]) < max_ang:
                changed = True
                continue
            keep.append(out[i])
        keep.append(out[-1])
        out = keep
    ded = [out[0]]
    for p in out[1:]:  # the source repeats vertices now and then
        if E._hav(ded[-1], p) >= 0.05:
            ded.append(p)
    return ded


def _network(path):
    """(sampled pipe grid, node grid with node ids, node lon/lat)."""
    root = ET.parse(path).getroot()
    nxy = {}
    for n in root.find("NODES"):
        try:
            lon, lat = E._to_wgs.transform(float(n.get("x")), float(n.get("y")))
        except (TypeError, ValueError):
            continue
        nxy[n.get("id")] = (lon, lat)
    samp = Grid(cell_km=COVER_KM)
    for e in root.find("ELEMENTS"):
        if (e.get("type") or "pipe") != "pipe":
            continue
        ref = [n.get("id") for n in e.findall("NODE")]
        a, b = (nxy.get(ref[0]), nxy.get(ref[-1])) if len(ref) > 1 else (None,
                                                                         None)
        if not a or not b:
            continue
        for pt in _densify([a, b]):
            samp.add(pt[0], pt[1], 1)
    nodes = Grid(cell_km=STITCH_KM)
    for nid, pt in nxy.items():
        nodes.add(pt[0], pt[1], nid)
    return samp, nodes, nxy


def _runs(pts, bad):
    """indices of maximal runs of points that are not bad."""
    out, s = [], None
    for i, b in enumerate(bad):
        if not b and s is None:
            s = i
        elif b and s is not None:
            out.append((s, i))
            s = None
    if s is not None:
        out.append((s, len(pts)))
    return out


def _alias(c, km):
    f = [("proj", c["project"], 70), ("operator", c["operator"], 45),
         ("pci", c["pci"], 10), ("year", c["year"], 8), ("type", c["kind"], 30)]
    parts = [ALIAS_TAG] + [f"{k}={v[:n]}" for k, v, n in f if v]
    parts.append(f"{km:.0f} km of h2inframap.eu corridor not covered by our "
                 f"network, dn={DN_ASSUMED} assumed")
    return "|".join(p.replace("|", "/") for p in parts)


def plan(ver=17, topo="H2"):
    """New chains to insert: (chains, stats)."""
    path = E._xml_path(topo, ver)
    samp, nodes, _ = _network(path)
    acc = Grid(cell_km=DEDUP_KM)
    chains, stats = [], {"source_km": 0, "new_km": 0, "parallel": 0,
                         "sliver": 0, "corridors": 0}
    for c in _corridors():
        stats["source_km"] += c["len"]
        for part in c["parts"]:
            pts = _densify(part)
            bad = [samp.near(p[0], p[1], COVER_KM)[0] is not None or
                   acc.near(p[0], p[1], DEDUP_KM)[0] is not None for p in pts]
            for i0, i1 in _runs(pts, bad):
                run = pts[i0:i1]
                ln = sum(E._hav(a, b) for a, b in zip(run, run[1:]))
                if ln < MIN_RUN_KM:
                    stats["sliver"] += 1
                    continue
                run = _despur(_simplify(run))
                # keep pipes short enough to be modelled, drop stubs
                out = [run[0]]
                for p in run[1:]:
                    prev = out[-1]
                    if E._hav(prev, p) < 0.1:
                        continue
                    k = max(1, int(E._hav(prev, p) / SPLIT_KM + 0.9999))
                    for i in range(1, k + 1):
                        t = i / k
                        out.append((prev[0] + t * (p[0] - prev[0]),
                                    prev[1] + t * (p[1] - prev[1])))
                while len(out) > 2 and E._hav(out[-2], out[-1]) < 0.1:
                    out.pop()
                if len(out) < 2:
                    stats["sliver"] += 1
                    continue
                for p in out:
                    acc.add(p[0], p[1], 1)
                stats["new_km"] += sum(E._hav(a, b) for a, b in zip(out,
                                                                    out[1:]))
                chains.append({"project": c["project"], "operator":
                               c["operator"], "pci": c["pci"], "year":
                               c["year"], "kind": c["kind"], "layer":
                               c["layer"], "pts": out, "km": round(sum(
                                   E._hav(a, b) for a, b in zip(out, out[1:])),
                                   1)})
        stats["corridors"] += 1
    return chains, stats


def _candidates(g, pt, max_km):
    """grid entries within max_km of pt, nearest first: [(value, km)]."""
    r = int(max_km / 111.0 / g.cell) + 1
    cx, cy = int(pt[0] / g.cell), int(pt[1] / g.cell)
    out = []
    for i in range(cx - r, cx + r + 1):
        for j in range(cy - r, cy + r + 1):
            for (x, y, v) in g.cells.get((i, j), ()):
                d = E._hav(pt, (x, y))
                if d <= max_km:
                    out.append((v, d))
    out.sort(key=lambda t: t[1])
    return out


def insert(ver=17, topo="H2", as_new=True, dry=False, note=""):
    """Insert the uncovered h2inframap corridors as new pipes."""
    chains, stats = plan(ver, topo)
    if dry:
        return {"stats": stats, "chains": len(chains),
                "longest": [c["km"] for c in
                            sorted(chains, key=lambda c: -c["km"])[:12]]}
    path = E._xml_path(topo, ver)
    _, nodes, _ = _network(path)
    ops, log, k = [], [], 0
    for c in chains:
        k += 1
        pid = f"IM{k}"
        ids = []
        for i, pt in enumerate(c["pts"]):
            ops.append({"op": "add_node", "tmp": f"n{k}_{i}", "lon": pt[0],
                        "lat": pt[1], "name": f"H2IMP{pid}-n{i}",
                        "alias": c["project"][:60]})
            ids.append(f"n{k}_{i}")
            # later chains may join this one
            nodes.add(pt[0], pt[1], f"n{k}_{i}")
        for i in range(len(c["pts"]) - 1):
            ops.append({"op": "add_elem", "tmp": f"e{k}_{i}",
                        "from": ids[i], "to": ids[i + 1], "type": "pipe",
                        "attrs": {"name": f"H2IMP{pid}-{i}",
                                  "alias": _alias(c, c["km"]),
                                  "diameter": DN_ASSUMED}})
            log.append([None, pid, c["project"], DN_ASSUMED, None,
                        "h2inframap", "C"])
        # stitch both ends to the nearest network node
        for tag, pt in (("a", c["pts"][0]), ("b", c["pts"][-1])):
            d, nid = None, None
            for cid, cd in _candidates(nodes, pt, STITCH_KM):
                if not str(cid).startswith(f"n{k}_"):  # not this chain itself
                    d, nid = cd, cid
                    break
            if not nid:
                continue
            ops.append({"op": "add_elem", "tmp": f"l{k}_{tag}", "from": nid,
                        "to": ids[0] if tag == "a" else ids[-1],
                        "type": "pipe",
                        "attrs": {"name": f"H2IML{pid}-{tag}",
                                  "alias": f"{ALIAS_TAG}-link|proj="
                                           f"{c['project'][:60]}|nearest "
                                           f"network node {nid} at "
                                           f"{d:.1f} km",
                                  "diameter": DN_ASSUMED}})
            log.append([None, pid, c["project"], DN_ASSUMED, None,
                        "network-link", "C"])
    res = E.save(topo, ver, ops, note or f"h2inframap.eu corridors: "
                                        f"{stats['new_km']:.0f} km of new "
                                        f"pipes", as_new)
    if res.get("ok"):
        idmap = res.get("idmap") or {}
        for (tmp, row) in zip([o["tmp"] for o in ops if o["op"] == "add_elem"],
                              log):
            row[0] = idmap.get(tmp, tmp)
        with open(C.REPORTS / "h2_im_prueflog.csv", "w", newline="",
                  encoding="utf-8") as f:
            w = csv.writer(f, delimiter=";")
            w.writerow(["element_id", "korridor_pid", "korridor", "dn_mm",
                        "laenge_km", "geometrie", "confidence"])
            w.writerows(log)
        man_p = E._xml_path(topo, res["version"]).parent / "manifest.json"
        man = json.loads(man_p.read_text(encoding="utf-8"))
        man["h2inframap_pipes"] = {"source": H2IM_PSRC,
                                   "new_km": round(stats["new_km"]),
                                   "chains": len(chains),
                                   "cover_km": COVER_KM,
                                   "prueflog": "reports/h2_im_prueflog.csv"}
        man_p.write_text(json.dumps(man, indent=2), encoding="utf-8")
        res["stats"] = stats
    return res


def main(rest):
    """CLI: python -m pipeline h2imnet [--version N] [--dry]"""
    ver = int(rest[rest.index("--version") + 1]) if "--version" in rest else None
    topo = rest[rest.index("--topo") + 1] if "--topo" in rest else "H2"
    dry = "--dry" in rest
    if ver is None:
        ver = E._vnum(None)
    r = insert(ver, topo, dry=dry)
    if dry:
        print(json.dumps({"stats": {k: (round(v, 1) if isinstance(v, float)
                                        else v)
                                    for k, v in r["stats"].items()},
                          "chains": r["chains"],
                          "longest_km": r["longest"]},
                         indent=1, ensure_ascii=False))
    else:
        print(json.dumps({k: r.get(k) for k in ("ok", "version", "path", "sha",
                                                "problems", "stats")},
                         indent=1, ensure_ascii=False))


if __name__ == "__main__":
    import sys
    main(sys.argv[1:])
