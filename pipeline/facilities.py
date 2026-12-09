"""Add the h2inframap facility points to a topology version.

    python -m pipeline facilities [--version 16] [--topo H2] [--radius 25]
                                  [--dry] [--as-new]

h2inframap.eu (ENTSOG public ArcGIS service, see sources/h2inframap/README.md)
publishes the individual hydrogen projects as points: underground storages,
production plants, industrial demand, distribution projects and terminals.
The network model has no such objects yet, so every facility is written as a
SIMONE point element - `storage` or `metering station` - between the nearest
network node and a new node at the real facility location. SIMONE models all
nine element types with a start and an end node (simone_nw_element_create_c),
so the two-node shape is exactly what the solver expects; the element carries
no length because point devices in this file carry none either.

Everything we know about the project (name, promoter, technology, capacity,
year, maturity, PCI status and the lead distance to the network) is kept in
the element alias as a pipe separated string, so nothing is invented and the
provenance survives an XML round trip.
"""
import csv
import json
import math
import re
import xml.etree.ElementTree as ET

from . import config as C
from . import editor as E

SRC = C.SOURCES / "h2inframap"
ALIAS_TAG = "H2IM"

# kind -> (name prefix, SIMONE element type, map colour, geojson layer)
KINDS = {
    "storage": ("H2STO", "storage", "#e8a020", "storage"),
    "production": ("H2PRD", "metering station", "#2f9e44",
                   "demand_and_production"),
    "demand": ("H2IND", "metering station", "#d6336c",
               "demand_and_production"),
    "distribution": ("H2DIS", "metering station", "#8e7cc3",
                     "distribution_projects"),
    "terminal": ("H2TER", "metering station", "#0b7285",
                 "terminals_and_ports"),
}
PREFIX_KIND = {v[0]: k for k, v in KINDS.items()}
RADIUS_KM = 25.0


def _clean(v):
    s = "" if v is None else str(v).strip()
    return "" if s.lower() in ("", "none", "no data available", "n/a", "-") else s


def _num(v, unit=""):
    s = _clean(v)
    try:
        f = float(s.replace(",", "."))
    except ValueError:
        return _clean(s)
    s = f"{f:g}"
    return f"{s} {unit}".strip()


def _norm(s):
    return re.sub(r"[^a-z0-9]+", "", _clean(s).lower())


# ------------------------------------------------------------- reading

def network_points(topo="H2", ver=None):
    """(grid, [(lon, lat), ...], [node id, ...]) of the version file."""
    path = E._xml_path(topo, ver)
    pts, ids = [], []
    for n in ET.parse(path).iter("NODE"):
        if n.get("x") and n.get("y"):
            pts.append(tuple(E._to_wgs.transform(float(n.get("x")),
                                                 float(n.get("y")))))
            ids.append(n.get("id"))
    grid = {}
    for i, (lo, la) in enumerate(pts):
        grid.setdefault((int(lo / 0.25), int(la / 0.25)), []).append(i)
    return grid, pts, ids


def _nearest(grid, pts, pt, radius=RADIUS_KM):
    """(km, index) of the closest network node, or (None, None)."""
    lo, la = pt
    span = int(radius / 27.76 / max(0.2, math.cos(math.radians(la)))) + 1
    best = None
    cl, ca = int(lo / 0.25), int(la / 0.25)
    for dl in range(-span, span + 1):
        for da in range(-span, span + 1):
            for j in grid.get((cl + dl, ca + da), ()):
                d = E._hav(pt, pts[j])
                if best is None or d < best[0]:
                    best = (d, j)
    return best or (None, None)


def existing(path):
    """{(kind, normalised project): element id} already in the file."""
    out = {}
    for e in ET.parse(path).iter("ELEMENT"):
        a = parse_alias(e.get("alias"))
        if a:
            out[(a.get("kind"),
                 _norm(a.get("proj") or e.get("name")))] = e.get("id")
    return out


def _fields(kind, p):
    """(project, promoter, subtype, capacity, year, maturity, pci)."""
    g = lambda *keys: next((_clean(p.get(k)) for k in keys if _clean(p.get(k))),
                           "")
    if kind == "storage":
        cap = " / ".join(x for x in (
            _num(p.get("Storage_wo"), "GWh"),
            _num(p.get("Injection"), "GWh/d inj"),
            _num(p.get("Withdrawal"), "GWh/d wdr")) if x)
        return (g("Project_Na"), g("Promoter_N"), g("Storage_Ty"), cap,
                g("Commission"), g("Maturity_S"), g("PCI_PMI"))
    if kind in ("production", "demand"):
        cap = " / ".join(x for x in (
            _num(p.get("Capacity__MW"), "MW"),
            _num(p.get("Expected_carrier_yearly_volume_"), "GWh/a")) if x)
        sub = g("Production_category") if kind == "production" \
            else g("End_use_category")
        return (g("Project_Name"), g("Promoter_Name"), sub, cap,
                g("Commissioning_Year_First"), "", g("PCI_PMI"))
    if kind == "distribution":
        cap = " / ".join(x for x in (
            _num(p.get("Increment"), "GWh/d"),
            _num(p.get("Peak_Incre"), "GWh/d peak")) if x)
        return (g("Project_Na"), g("Promoter_N"),
                g("Share_of_t", "Project_Ty"), cap, g("Commission"),
                g("Project_Ty"), g("PCI_PMI"))
    cap = " / ".join(x for x in (
        _num(p.get("Daily_Send_out_capacity__GWh"), "GWh/d"),
        _num(p.get("Total_storage_capacity__GWh"), "GWh storage")) if x)
    return (g("Project_Name"), g("Promoter_Name"),
            g("Hydrogen_Derivate", "Carrier_Type"), cap,
            g("Commissioning_Year_First"), g("Maturity_Status"), g("PCI_PMI"))


def candidates(topo="H2", ver=None, radius=RADIUS_KM):
    """(to insert, skipped) - skipped entries carry a reason."""
    grid, pts, ids = network_points(topo, ver)
    have = existing(E._xml_path(topo, ver))
    seen_name, seen_spot = set(), set()
    todo, skip = [], []
    for kind, (pfx, etype, _col, layer) in KINDS.items():
        f = SRC / f"{layer}.geojson"
        if not f.exists():
            skip.append({"kind": kind, "reason": f"missing {f.name}"})
            continue
        for feat in json.loads(f.read_text(encoding="utf-8"))["features"]:
            geo = feat.get("geometry") or {}
            if geo.get("type") != "Point":
                continue
            p = feat["properties"] or {}
            if kind in ("production", "demand") and \
                    _clean(p.get("Project_Type")).lower() != kind:
                continue
            lon, lat = float(geo["coordinates"][0]), float(geo["coordinates"][1])
            pr, op, sub, cap, year, mat, pci = _fields(kind, p)
            key = (kind, _norm(pr))
            spot = (round(lon * 50), round(lat * 50), kind)   # ~2 km grid
            if key in have:
                skip.append({"kind": kind, "project": pr,
                             "reason": "already in topology"})
                continue
            if key in seen_name:
                skip.append({"kind": kind, "project": pr,
                             "reason": "same project name in this layer"})
                continue
            if spot in seen_spot:
                skip.append({"kind": kind, "project": pr,
                             "reason": "duplicate location"})
                continue
            d, j = _nearest(grid, pts, (lon, lat), radius)
            near = d is not None and d <= radius
            seen_name.add(key)
            seen_spot.add(spot)
            todo.append({"kind": kind, "project": pr, "promoter": op,
                         "subtype": sub, "capacity": cap, "year": year,
                         "maturity": mat, "pci": pci, "lon": lon, "lat": lat,
                         "lead_km": round(d, 1) if near else None,
                         "nearest_km": None if d is None else round(d, 1),
                         "node": ids[j] if near else None,
                         "detached": not near})
    todo.sort(key=lambda c: (c["kind"], -(c["lead_km"] or 0)))
    return todo, skip


def alias(c):
    lead = (f"{c['lead_km']} km from node {c['node']}" if c["node"]
            else f"not connected, nearest node {c['nearest_km']} km"
            if c["nearest_km"] else "not connected, no network nearby")
    kv = [("kind", c["kind"], 15), ("proj", c["project"], 70),
          ("operator", c["promoter"], 45), ("tech", c["subtype"], 45),
          ("cap", c["capacity"], 45), ("year", c["year"], 20),
          ("maturity", c["maturity"], 45), ("pci", c["pci"], 10),
          ("lead", lead, 45)]
    out = [ALIAS_TAG]
    for k, v, n in kv:
        v = _clean(v).replace("|", "/")[:n]
        if v:
            out.append(f"{k}={v}")
    return "|".join(out)


def parse_alias(s):
    """inverse of alias(): {'kind': ..., 'proj': ...} ({} if not ours)."""
    parts = (s or "").split("|")
    if parts[:1] != [ALIAS_TAG]:
        return {}
    out = {}
    for p in parts[1:]:
        k, _, v = p.partition("=")
        if k:
            out[k] = v
    return out


# ------------------------------------------------------------- writing

def insert(topo="H2", ver=None, radius=RADIUS_KM, as_new=True, dry=False,
           note=None):
    """insert every facility as a point element; returns a summary dict."""
    ver = ver if ver is not None else max(E._versions())
    todo, skip = candidates(topo, ver, radius)
    ops, n = [], 0
    for c in todo:
        n += 1
        pfx, etype, _col, _layer = KINDS[c["kind"]]
        name = f"{pfx}{n}"
        c["name"] = name
        src = c["node"]
        if src is None:
            # device on its own: two nodes ~0.5 km apart, the way the file
            # writes every other point element - ready to be connected
            ops.append({"op": "add_node", "tmp": f"s{n}",
                        "lon": c["lon"], "lat": c["lat"] - 0.0045,
                        "name": name, "alias": ""})
            src = f"s{n}"
        ops.append({"op": "add_node", "tmp": f"n{n}", "lon": c["lon"],
                    "lat": c["lat"], "name": name,
                    "alias": c["project"] or c["promoter"]})
        ops.append({"op": "add_elem", "tmp": f"e{n}", "from": src,
                    "to": f"n{n}", "type": etype,
                    "attrs": {"name": name, "alias": alias(c)}})
    if dry:
        return {"ok": True, "dry": True, "inserted": len(todo),
                "attached": sum(1 for c in todo if c["node"]),
                "detached": sum(1 for c in todo if not c["node"]),
                "skipped": len(skip), "by_kind": _counts(todo),
                "skip_reasons": _counts(skip, "reason")}
    res = E.save(topo, ver, ops, note or
                 f"{len(todo)} facility points from h2inframap 2025Q4 "
                 f"(storage/production/demand/distribution/terminal, "
                 f"lead to network <= {radius:g} km)", as_new)
    if res.get("ok"):
        vdir = C.TOPOLOGIES / res["version"]
        _csv(vdir.name, todo, skip)
        man = json.loads((vdir / "manifest.json").read_text(encoding="utf-8"))
        man["facilities"] = {"source": "h2inframap.eu (ENTSOG ArcGIS, 2025Q4)",
                             "inserted": _counts(todo),
                             "skipped": _counts(skip, "reason"),
                             "max_lead_km": radius}
        (vdir / "manifest.json").write_text(json.dumps(man, indent=1),
                                            encoding="utf-8")
        res["by_kind"] = _counts(todo)
        res["skipped"] = _counts(skip, "reason")
    return res


def _counts(rows, key="kind"):
    out = {}
    for r in rows:
        k = r.get(key) or "?"
        out[k] = out.get(k, 0) + 1
    return out


def _csv(version, todo, skip):
    C.REPORTS.mkdir(exist_ok=True)
    out = C.REPORTS / f"facilities_{version}.csv"
    with open(out, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["action", "kind", "element", "project", "promoter",
                    "subtype", "capacity", "year", "maturity", "pci",
                    "lon", "lat", "lead_km", "network_node", "detached",
                    "reason"])
        for c in todo:
            w.writerow(["inserted", c["kind"], c["name"], c["project"],
                        c["promoter"], c["subtype"], c["capacity"], c["year"],
                        c["maturity"], c["pci"], f"{c['lon']:.5f}",
                        f"{c['lat']:.5f}", c["lead_km"] or "", c["node"] or "",
                        "yes" if c["detached"] else "", ""])
        for s in skip:
            w.writerow(["skipped", s.get("kind", ""), "", s.get("project", ""),
                        "", "", "", "", "", "", s.get("lon", ""),
                        s.get("lat", ""), "", "", "", s.get("reason", "")])
    return out


def main(argv):
    ver = None
    topo, radius, dry, as_new = "H2", RADIUS_KM, False, True
    it = iter(argv)
    for a in it:
        if a == "--version":
            ver = E._vnum(next(it))
        elif a == "--topo":
            topo = next(it)
        elif a == "--radius":
            radius = float(next(it))
        elif a == "--dry":
            dry = True
        elif a == "--in-place":
            as_new = False
    r = insert(topo, ver, radius, as_new, dry)
    print(json.dumps(r, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    import sys
    main(sys.argv[1:])
