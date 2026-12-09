import json
import os
import re
import xml.etree.ElementTree as ET

from pyproj import Transformer

from . import config as C

FILES = {"CH4": C.CH4_XML.name, "H2": C.H2_XML.name}
_to_wgs = Transformer.from_crs("EPSG:3035", "EPSG:4326", always_xy=True)
TRACKED = ("alias", "diameter")


def _attrs(el):
    return {k: el.get(k) for k in el.attrib}


def _parse(path):
    root = ET.parse(path).getroot()
    nodes = {n.get("id"): (float(n.get("x")), float(n.get("y")))
             for n in root.iter("NODE") if n.get("x") and n.get("y")}
    elems = {}
    for e in root.iter("ELEMENT"):
        refs = [c.get("id") for c in e.findall("NODE")]
        elems[e.get("id")] = (e.get("type"), refs[:2], _attrs(e))
    return nodes, elems


def _lonlat(x, y):
    lo, la = _to_wgs.transform(x, y)
    return [round(lo, 5), round(la, 5)]


def _thesis_doc(ref):
    """map a coordinate dataset path to the thesis/report doc beside it."""
    if ref not in _thesis_doc.cache:
        parts = ref.split("/")
        doc = None
        for depth in (2, 1):
            if len(parts) <= depth:
                break
            folder = C.SOURCES.joinpath(*parts[:depth])
            surname = parts[depth - 1].split()[-1].replace(" ", "_")
            cands = sorted(folder.glob("*.pdf")) if folder.is_dir() else []
            named = [c for c in cands if c.stem.startswith(surname)]
            pick = (named or [c for c in cands
                              if "themenausgabe" not in c.stem.lower()]
                    or cands)
            if pick:
                doc = pick[0].relative_to(C.SOURCES).as_posix()
                break
        _thesis_doc.cache[ref] = doc
    return _thesis_doc.cache[ref]


_thesis_doc.cache = {}


def _primary_sources(jc):
    """rel -> first-hand citation string (A/B confidence only)."""
    try:
        rows = jc.execute("select rel, publisher, title, url, version, "
                          "confidence from ref_source where confidence "
                          "in ('A','B')").fetchall()
    except Exception:
        return {}
    out = {}
    for rel, pub, title, url, ver, conf in rows:
        s = ", ".join(x for x in (pub, title) if x)
        if url:
            s += f" {url}"
        if ver:
            s += f" ({ver})"
        out[rel] = f"{s} [{conf}]"
    return out


def _provenance():
    """(topo, elem_id) -> provenance dict from joins/osm_topo evidence."""
    import sqlite3
    out = {}
    try:
        jc = sqlite3.connect(C.JOINS_DB)
        oc = sqlite3.connect(C.WORK / "osm_topo.db")
    except Exception:
        return out
    psrc = _primary_sources(jc)
    for eid, nm, code, nr, yr, dn, rel, sc, dist in jc.execute(
            "select p.elem_id, m.name, m.code, m.new_rep, m.year, m.dn, "
            "m.src_rel, p.score, p.dist_km from h2_patch p "
            "join h2_corr_meta m using (pid) where p.score >= 0.6 "
            "order by p.score desc"):
        k = ("H2", str(eid))
        if k in out:
            prev = out[k].get("also") or ""
            if nm and nm != out[k].get("proj") and nm not in prev:
                names = [n for n in prev.split("; ") if n]
                if len(names) < 3:
                    names.append(nm)
                elif not names[-1].endswith("…"):
                    names[-1] += " …"
                out[k]["also"] = "; ".join(names)
            continue
        out[k] = {"proj": nm, "code": code, "nr": nr,
                  "year": yr, "dn": dn, "src": rel,
                  "psrc": psrc.get(rel),
                  "how": f"overlay match {sc:.2f}, {dist:.1f} km"}
    for obj, code, sec, proj, dn, bar, yr, nr, mat, meth, rel in jc.execute(
            "select obj, code, section, project, dn_mm, pressure_bar, "
            "year, new_rep, maturity, method, rel from ("
            "select *, row_number() over (partition by obj order by score "
            "desc) rn from h2_match) where rn = 1"):
        topo, _, eid = obj.partition(":")
        out.setdefault((topo, eid), {}).update({
            "proj": proj, "code": code, "section": sec, "nr": nr,
            "year": yr, "dn": dn, "bar": bar, "mat": mat, "src": rel,
            "psrc": psrc.get(rel), "how": f"TYNDP attribution ({meth})"})
    osm = {}
    for pid, nm, op, ctry, ln, cov, sc in oc.execute(
            "select m.pipe_id, l.name, l.operator, l.country, l.len_km, "
            "m.cov, m.score from pipe_match m join lines l using (line_id) "
            "where m.status = 'matched' or (m.status = 'loose' "
            "and m.cov >= 0.5)"):   # same evidence bar as the insert gate
        # "line", not "proj": an OSM way name is not an ENTSO project, so
        # it must not colour the pipe purple - OSM evidence is green.
        info = {"line": nm, "operator": op, "country": ctry,
                "osm_len": round(ln or 0), "src": "OSM extract 2026-11-12",
                "psrc": "OpenStreetMap contributors (ODbL) "
                        "https://www.openstreetmap.org [A]",
                "how": f"OSM fit cov {cov:.2f}, score {sc:.2f}"}
        osm[str(pid)] = info
        out.setdefault(("CH4", str(pid)), {}).update(info)
    # the fit split a matched pipe into pieces to route it along the OSM line;
    # every piece lies on that same line, so it carries the parent's match
    try:
        pieces = oc.execute("select pipe_id, new_elem_id from inserts "
                            "where new_elem_id is not null").fetchall()
    except sqlite3.OperationalError:
        pieces = []
    for pid, neid in pieces:
        info = osm.get(str(pid))
        if info:
            out.setdefault(("CH4", str(neid)), {}).update(
                dict(info, how=info["how"] + f", piece of pipe {pid}"))
    for obj, ref, dist in jc.execute(
            "select obj, ref_file, dist_km from route_match"):
        topo, _, eid = obj.partition(":")
        d = out.setdefault((topo, eid), {})
        doc = _thesis_doc(ref)
        d.setdefault("src2", (doc + " | dataset: " if doc else "")
                     + ref.rsplit("/", 1)[-1] + f" ({dist:.1f} km)")
        d.setdefault("psrc", psrc.get(ref))
    try:
        rows = jc.execute(
            "select obj, ref_file, dist_km from h2_gas_match").fetchall()
    except sqlite3.OperationalError:
        rows = []
    for obj, ref, dist in rows:
        topo, _, eid = obj.partition(":")
        d = out.setdefault((topo, eid), {})
        doc = _thesis_doc(ref)
        d.setdefault("src2", (doc + " | " if doc else "")
                     + "gas corridor corroboration: "
                     + ref.rsplit("/", 1)[-1] + f" ({dist:.1f} km)")
        d.setdefault("psrc", psrc.get(ref))
    try:
        rows = jc.execute("select obj, project, dist_km from "
                          "h2_im_match").fetchall()
    except sqlite3.OperationalError:
        rows = []
    from .joins import H2IM_PSRC
    for obj, proj, dist in rows:
        topo, _, eid = obj.partition(":")
        d = out.setdefault((topo, eid), {})
        d.setdefault("src2", f"h2inframap.eu corridor: {proj} ({dist:.1f} km)")
        d.setdefault("psrc", H2IM_PSRC)
    # tier B attribution: the ENTSOG map prints a project name on its corridor
    # lines, which names a pipe no tier-A source names - it never overrides a
    # corridor overlay or a TYNDP row; the tooltip marks it as tier B
    try:
        rows = jc.execute("select obj, project, dist_km from h2_im_proj") \
                 .fetchall()
    except sqlite3.OperationalError:
        rows = []
    for obj, proj, dist in rows:
        topo, _, eid = obj.partition(":")
        d = out.setdefault((topo, eid), {})
        if d.get("proj"):
            continue
        d["proj"] = proj
        d["tier_b"] = 1
        d["how"] = f"h2inframap.eu corridor, {dist:.1f} km"
        d.setdefault("psrc", H2IM_PSRC)
    # tier C: no source names this pipe, but the pipes on both of its ends
    # carry one, so the corridor runs straight through it.  That is an
    # inference from the junction, so it cites no dataset and the tooltip says
    # where the name comes from
    try:
        rows = jc.execute("select obj, project, also, note from h2_proj_cont") \
                 .fetchall()
    except sqlite3.OperationalError:
        rows = []
    for obj, proj, also, note in rows:
        topo, _, eid = obj.partition(":")
        d = out.setdefault((topo, eid), {})
        if d.get("proj"):
            continue
        d["proj"] = proj
        d["tier_c"] = 1
        d["how"] = note
        if also:
            d["also"] = also
    try:
        rows = jc.execute("select obj, ref_file, dist_km, method from "
                          "pipe_continuation").fetchall()
    except sqlite3.OperationalError:
        rows = []
    for obj, ref, dist, meth in rows:
        topo, _, eid = obj.partition(":")
        d = out.setdefault((topo, eid), {})
        doc = _thesis_doc(ref)
        nm = ("ENTSOG hydrogen map" if ref.startswith("h2inframap.eu")
              else ref.rsplit("/", 1)[-1])
        d.setdefault("src2", (doc + " | " if doc else "")
                     + f"corridor continuation ({meth}): {nm} "
                       f"({dist:.1f} km)")
        d.setdefault("psrc", psrc.get(ref) or (
            H2IM_PSRC if ref.startswith("h2inframap.eu") else None))
    for pid, nm, code, nr, yr, dn, rel in jc.execute(
            "select pid, name, code, new_rep, year, dn, src_rel "
            "from h2_corr_meta"):
        out["p" + str(pid)] = {"proj": nm, "code": code, "nr": nr,
                               "year": yr, "dn": dn, "src": rel,
                               "psrc": psrc.get(rel)}
    return out


def _link_ids():
    """element ids that only connect new corridors to the base network."""
    import csv
    out = set()
    for name in ("h2_insert_prueflog.csv", "h2_im_prueflog.csv"):
        p = C.ROOT / "reports" / name
        if not p.exists():
            continue
        out |= {r["element_id"] for r in csv.DictReader(open(p),
                                                        delimiter=";")
                if r.get("geometrie") == "network-link"}
    return out


# facilities from h2inframap: SIMONE point elements, drawn as markers and a
# faint lead to the network node they hang on
FAC_TYPES = ("storage", "metering station")
FAC_COL = {"storage": "#e8a020", "production": "#2f9e44", "demand": "#d6336c",
           "distribution": "#8e7cc3", "terminal": "#0b7285"}
FAC_LABEL = [("storage", "underground storage"), ("production", "H2 production"),
             ("demand", "industrial demand"), ("distribution", "distribution"),
             ("terminal", "terminal / port")]

# compressor stations: the SIMONE element, every pipe inside one (their nodes
# are named CS<nn>-NY-<n> in / -NX-<n> out of the machine) and every valve and
# control valve, wherever it sits. All of it is station equipment rather than
# corridor, so it gets its own colour instead of a provenance colour - the
# tooltip still shows whatever project a pipe has. Valves are drawn at pipe
# width too: at 0.8 px they were invisible next to a 2.4 px pipe.
CS_COL = "#ffd400"
CS_NAME = re.compile(r"(^|[^A-Za-z])CS\d")


def cs_pipe(name):
    """a pipe inside a compressor station.

    SIMONE names a pipe "<node a>^<node b>" and a station node is
    CS<nn>-NY-<n> (in) or CS<nn>-NX-<n> (out), so when a name has both halves
    they both have to carry the CS token - a pipe with CS on one end only runs
    from a station out into the network and is corridor, not station equipment.
    A name without the "^" (one node, as the inserted corridors have) can only
    be judged on that one part, so there one CS token is enough.
    """
    parts = str(name or "").split("^")
    if len(parts) == 1:
        return bool(CS_NAME.search(parts[0]))
    return all(CS_NAME.search(p) for p in parts)


def _facility(eid, ty, a, pts, changed, topo):
    """marker at the facility itself + the lead line to the network."""
    from .facilities import parse_alias
    info = parse_alias(a.get("alias"))
    kind = info.get("kind") or ("storage" if ty == "storage" else "offtake")
    p = {"t": ty, "n": a.get("name") or None, "a": a.get("alias") or None,
         "s": a.get("subsystem"), "k": topo, "fac": kind,
         "col": FAC_COL.get(kind, "#607d8b")}
    if info:
        p["i"] = {"proj": info.get("proj"), "operator": info.get("operator"),
                  "note": info.get("tech"), "year": info.get("year"),
                  "mat": info.get("maturity"), "cap": info.get("cap"),
                  "pci": info.get("pci"),
                  "how": "h2inframap.eu project point (2025Q4)",
                  "src": "h2inframap.eu - ENTSOG ArcGIS service"}
    ch = changed.get((topo, eid))
    if ch:
        p["ch"] = ch
    here = pts[1] or pts[0]
    feats = [{"type": "Feature", "id": eid, "geometry":
              {"type": "Point", "coordinates": _lonlat(*here)},
              "properties": p}]
    lead = dict(p)
    lead["lead"] = 1
    feats.append({"type": "Feature", "id": f"{eid}L", "geometry": {
        "type": "LineString", "coordinates": [_lonlat(*pts[0]),
                                              _lonlat(*pts[1])]},
        "properties": lead})
    return feats


def _features(topo, nodes, elems, changed, prov=None, linkids=frozenset()):
    out = []
    for eid, (ty, refs, a) in elems.items():
        pts = [nodes.get(r) for r in refs]
        if len(pts) != 2 or not all(pts):
            continue
        if ty in FAC_TYPES:
            out.extend(_facility(eid, ty, a, pts, changed, topo))
            continue
        p = {"t": ty, "n": a.get("name") or None, "a": a.get("alias") or None,
             "d": a.get("diameter"), "s": a.get("subsystem"),
             "l": round(float(a.get("length") or 0), 1) or None, "k": topo}
        nm = str(a.get("name") or "")
        st = sorted({f"CS{d}" for d in re.findall(r"CS(\d+)", nm)})
        if st:
            p["st"] = ", ".join(st)
        if a.get("POMax"):
            p["pmax"] = a.get("POMax")
        if a.get("PIMin"):
            p["pmin"] = a.get("PIMin")
        if prov:
            info = prov.get((topo, eid))
            if not info and nm.startswith("H2KOR"):
                pid = nm[5:].rsplit("-", 1)[0]
                meta = prov.get("p" + pid)
                if meta:
                    info = dict(meta)
                    info["how"] = "inserted corridor (confidence C)"
            if info:
                p["i"] = info
        ch = changed.get((topo, eid))
        if ch:
            p["ch"] = ch
        if ch and "new" in ch and "piece of pipe" not in \
                (p.get("i") or {}).get("how", ""):
            # a genuinely new element: red corridor, blue connector. An OSM
            # fit piece is NOT a new corridor - it is a segment of an
            # existing pipe re-routed along the matched OSM line - so it
            # keeps the evidence colour of its parent; the tooltip still
            # says "new element" and it stays on the CHANGED layer.
            p["col"] = "#3b82f6" if eid in linkids else "#d7191c"
        elif ty == "pipe" and nm.startswith(C.INSERTED_PREFIX):
            # something this pipeline inserted stays marked as inserted: the
            # colour follows the element's identity, not which version added it
            p["col"] = "#3b82f6" if eid in linkids or nm.startswith("H2IML") \
                else "#d7191c"
        elif ty == "pipe" and cs_pipe(nm):
            p["col"] = CS_COL
            p["cs"] = 1
        elif ty == "pipe" and any(p.get("i", {}).get(k)
                                  for k in ("src", "src2", "proj")):
            i = p["i"]
            if i.get("proj"):
                # tier A and tier B are the same colour - the tooltip says which
                p["col"] = "#a855f7"
            elif i.get("psrc"):
                p["col"] = "#009e73"
            else:
                p["col"] = "#a5d6a7"
        elif ty == "pipe":
            # unverified looks the same in both networks - there is no
            # gas-specific colour, white means "no evidence" everywhere
            p["col"] = "#ffffff"
        elif ty in ("compressor station", "valve", "control valve"):
            p["col"] = CS_COL
        else:
            p["col"] = "#9e9e9e"
        out.append({"type": "Feature", "id": eid, "geometry": {
            "type": "LineString", "coordinates": [_lonlat(*pts[0]),
                                                  _lonlat(*pts[1])]},
            "properties": p})
    return out


def _parse_nodes(path):
    root = ET.parse(path).getroot()
    out = {}
    for n in root.iter("NODE"):
        i = n.get("id")
        pos = ((float(n.get("x")), float(n.get("y")))
               if n.get("x") and n.get("y") else None)
        if i in out and out[i][0] is not None and pos is None:
            continue
        out[i] = (pos, _attrs(n))
    return out


def _changed(vdir, prev):
    out, nout = {}, {}
    for topo, name in FILES.items():
        p, q = prev / name, vdir / name
        if not p.exists() or not q.exists():
            continue
        _, ea = _parse(p)
        _, eb = _parse(q)
        for eid, (_, _, a) in eb.items():
            old = ea.get(eid)
            if not old:
                out[(topo, eid)] = {"new": [None, a.get("name") or ""]}
                continue
            diff = {k: [old[2].get(k), a.get(k)] for k in TRACKED
                    if old[2].get(k) != a.get(k)}
            if diff:
                out[(topo, eid)] = diff
        na, nb = _parse_nodes(p), _parse_nodes(q)
        for nid, (pos, a) in nb.items():
            old = na.get(nid)
            if not old or not pos:
                continue
            diff = {k: [old[1].get(k), a.get(k)] for k in TRACKED
                    if old[1].get(k) != a.get(k)}
            if diff:
                nout[(topo, nid)] = (pos, a, diff)
    return out, nout


def attribution_report(n=None):
    """Per-country attribution mix of the H2 base network -> reports/.
    Which pipe counts as "attributed" is a judgement made in _provenance();
    this writes the same split per country so it can be audited, tier A
    (corridor overlay / TYNDP) kept apart from tier B (ENTSOG map name)."""
    import csv
    import sqlite3
    vs = sorted(int(d[1:]) for d in os.listdir(C.TOPOLOGIES)
                if re.fullmatch(r"v\d{4}", d))
    n = n or max(vs)
    p = C.TOPOLOGIES / f"v{n:04d}" / FILES["H2"]
    if not p.exists():
        raise SystemExit(f"attribution_report: no {p}")
    prov = _provenance()
    tc = sqlite3.connect(C.TOPOLOGY_DB)
    ctry = {str(i): (c or "??") for i, c in
            tc.execute("select id, country from elements where topology='H2'")}
    stat = {}
    for e in ET.parse(p).getroot().iter("ELEMENT"):
        eid, ty = e.get("id"), e.get("type")
        if ty != "pipe" or (e.get("name") or "").startswith(C.INSERTED_PREFIX):
            continue          # inserted corridors are not base pipes
        i = prov.get(("H2", eid)) or {}
        s = stat.setdefault(ctry.get(str(eid), "??"),
                            dict(pipes=0, a=0, b=0, c=0, verified=0, none=0))
        s["pipes"] += 1
        if i.get("proj"):
            s["c" if i.get("tier_c") else
               "b" if i.get("tier_b") else "a"] += 1
        elif i.get("src") or i.get("src2"):
            s["verified"] += 1
        else:
            s["none"] += 1
    out = C.REPORTS / "attribution_by_country.csv"
    with open(out, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["country", "pipes", "project_tier_a", "project_tier_b",
                    "project_continued", "source_only", "no_evidence",
                    "project_pct"])
        for k in sorted(stat, key=lambda x: -stat[x]["pipes"]):
            s = stat[k]
            att = s["a"] + s["b"] + s["c"]
            w.writerow([k, s["pipes"], s["a"], s["b"], s["c"], s["verified"],
                        s["none"], round(100.0 * att / max(s["pipes"], 1), 1)])
    print(f"wrote {out} ({len(stat)} countries, v{n:04d})")


def map_version(n=None, only=None):
    vs = sorted(int(d[1:]) for d in os.listdir(C.TOPOLOGIES)
                if re.fullmatch(r"v\d{4}", d))
    if not vs:
        raise SystemExit("no versions")
    n = n or max(vs)
    vdir = C.TOPOLOGIES / f"v{n:04d}"
    prev = C.ROOT
    mf = vdir / "manifest.json"
    pv = json.loads(mf.read_text()).get("parent_version") if mf.exists() \
        else None
    if pv and (C.TOPOLOGIES / pv).exists():
        prev = C.TOPOLOGIES / pv
    elif n > 1:
        for m in range(n - 1, 0, -1):
            cand = C.TOPOLOGIES / f"v{m:04d}"
            if cand.exists():
                prev = cand
                break
    changed, _nodes_changed = _changed(vdir, prev if prev != C.ROOT else vdir)
    feats = []
    prov = _provenance()
    linkids = _link_ids()
    files = {k: v for k, v in FILES.items() if not only or k == only}
    for topo, name in files.items():
        p = vdir / name
        if not p.exists():
            continue
        nodes, elems = _parse(p)
        feats += _features(topo, nodes, elems, changed, prov, linkids)
    # nodes the previous version did not have yet, or whose tracked attrs the
    # OSM fit changed (103 gained a place-name alias), are NOT drawn as red
    # dots: they read as stray location markers. What changed between the
    # versions is still on the map - new and edited ELEMENTS get the
    # "CHANGED vs previous" layer and carry the diff in their tooltip.
    nch = sum(1 for f in feats if f["properties"].get("ch"))
    head = {"H2": "EU hydrogen network (H\u2082)",
            "CH4": "EU natural-gas network (CH\u2084)"}.get(only, "EU network")
    html = _TMPL.replace("__TITLE__", f"{head} - v{n:04d}") \
                .replace("__HEAD__", f"{head} &middot; v{n:04d}") \
                .replace("__BODYCLASS__", " ".join(c for c in (
                    "gas" if only == "CH4" else None,
                    None if any(f["properties"].get("col") in
                                ("#d7191c", "#3b82f6") for f in feats)
                    else "noinst",
                    None if any(f["properties"].get("col") == "#a5d6a7"
                                for f in feats) else "nocont") if c)) \
                .replace("__DATA__", json.dumps(feats, separators=(",", ":"))) \
                 .replace("__FACN__", json.dumps(dict(FAC_LABEL),
                                                 separators=(",", ":")))
    out = vdir / f"map_{only.lower() + '_' if only else ''}v{n:04d}.html"
    out.write_text(html, encoding="utf-8")
    print(f"wrote {out} ({out.stat().st_size / 1e6:.1f} MB, "
          f"{len(feats)} elements, {nch} changed highlighted)")
    if not only or only == "H2":
        attribution_report(n)


_TMPL = r"""<!DOCTYPE html>
<html><head><meta charset="utf-8">
<title>__TITLE__</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css">
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
<style>
 html,body,#map{height:100%;margin:0}
 .legend{background:#fff;padding:8px 10px;border-radius:6px;
   box-shadow:0 1px 4px rgba(0,0,0,.4);font:12px/1.5 monospace}
 .legend i{width:14px;height:4px;display:inline-block;margin-right:6px;
   vertical-align:middle}
  .leaflet-tooltip{font:11px/1.4 monospace;max-width:400px}
 .leaflet-tooltip td{padding:0 6px 0 0}
 .tt{position:absolute;z-index:900;display:none;pointer-events:none;
  background:#fff;border:1px solid #666;padding:4px 6px;max-width:420px;
  box-shadow:0 1px 5px rgba(0,0,0,.35);font:11px/1.4 monospace}
 .tt td{padding:0 6px 0 0}
 .info{position:absolute;top:10px;left:56px;z-index:1000;background:#fff;
   padding:6px 10px;border-radius:6px;box-shadow:0 1px 4px rgba(0,0,0,.4);
   font:12px monospace}
 .head{position:absolute;top:10px;left:50%;transform:translateX(-50%);
   z-index:1000;background:#fffc;padding:6px 16px;border-radius:6px;
   box-shadow:0 1px 4px rgba(0,0,0,.4);font:bold 17px/1.3 monospace;
   text-align:center;pointer-events:none}
 body.gas .h2o{display:none}  /* H2-only legend rows hidden in the gas map */
 body.noinst .inst{display:none}  /* no inserted corridors in this network */
 body.nocont .cont{display:none}  /* no continuation pipes in this network */
</style></head><body class="__BODYCLASS__"><div id="map"></div>
<div class="head">__HEAD__</div>
<div class="info" id="info"></div>
<script>
const D=__DATA__;
const FACN=__FACN__;   // h2inframap usage kind -> human label
const map=L.map('map',{preferCanvas:true}).setView([49.5,12],5);
L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png',
 {maxZoom:18,attribution:'&copy; OpenStreetMap'}).addTo(map);
const canvas=L.canvas({padding:0.4});

const hlR=L.canvas({padding:0.4}).addTo(map);  // own canvas, added first
const hl=L.geoJSON(null,{renderer:hlR,interactive:false,
 style:()=>({color:'#0b1026',weight:6,opacity:.45}),
 pointToLayer:(f,ll)=>L.circleMarker(ll,{radius:9,color:'#0b1026',weight:3,
  fill:false,opacity:.5})}).addTo(map);
function halo(f){hl.clearLayers();if(f)hl.addData(f);
 const c=hlR._container;      // getContainer() does not exist in Leaflet 1.9
 if(c){c.style.zIndex='-1';c.style.pointerEvents='none';}}  // outline, not cover
function row(k,v){return v==null||v===''?'':'<tr><td>'+k+
 '</td><td><b>'+v+'</b></td></tr>';}
function tip(f){const p=f.properties;let h='<table>'+row('id',f.id)+
 row(p.fac?'usage':'type',p.fac?(FACN[p.fac]||p.fac):p.t)+
 (p.fac?row('SIMONE type',p.t):'')+row('name',p.n)+row('alias',p.a)+
 row('DN mm',p.d)+row('subsystem',p.s)+row('length km',p.l)+
 row('topology',p.k)+(p.cs?row('at','compressor station'):'')+
 row('station',p.st)+row('P max barg',p.pmax)+row('P min barg',p.pmin);
 for(const k in (p.ch||{}))h+=k==='new'?row('this release','new element'):
  row('CHANGED '+k,(p.ch[k][0]||'(empty)')+' -> '+p.ch[k][1]);
 if(p.i){h+='<tr><td colspan=2 style="border-top:1px solid #999"></td></tr>'+
   row('project',p.i.proj)+
   (p.i.tier_b?row('attribution','ENTSOG map corridor (tier B)'):'')+
   (p.i.tier_c?row('attribution','name carried through from the pipes on both ends (inferred)'):'')+
   row('also',p.i.also)+
   row('operator',p.i.operator)+row('capacity',p.i.cap)+
  row('PCI/PMI',p.i.pci)+row('technology',p.i.note)+
  row('TYNDP code',p.i.code)+row('section',p.i.section)+
  row('status',p.i.nr)+row('maturity',p.i.mat)+row('year',p.i.year)+
  row('DN mm',p.i.dn)+row('pressure bar',p.i.bar)+
  row('country',p.i.country)+row('OSM line',p.i.line)+
  row('OSM line km',p.i.osm_len)+
  row('evidence',p.i.how)+row('source',p.i.src)+
   row('primary source',p.i.psrc)+row('via (thesis)',p.i.src2);}
 return h+'</table>';}
const layers={},SPEC=[];
function add(name,filter,w,o){const fs=D.filter(filter);
 if(!fs.length)return;  // nothing in this network: keep the selector clean
 const g=L.geoJSON(fs,
 {renderer:canvas,interactive:false,style:f=>({color:f.properties.col,
  weight:w,opacity:o})});
 g.addTo(map);layers[name]=g;SPEC.push([name,filter]);}
add('pipes',f=>!f.properties.ch&&f.properties.t==='pipe',2.4,1);
add('valves',f=>!f.properties.ch&&(f.properties.t==='valve'||
 f.properties.t==='control valve'),2.4,1);
add('compressor stations',f=>!f.properties.ch&&
 f.properties.t==='compressor station',2,0.8);
function addFac(kind,label,r){if(!D.some(f=>f.properties.fac===kind))
 return;
 const ld=L.geoJSON(D.filter(f=>
 f.properties.fac===kind&&f.properties.lead),{renderer:canvas,
 interactive:false,style:f=>({color:f.properties.col,weight:0.7,opacity:0.35})});
 const mk=L.geoJSON(D.filter(f=>f.properties.fac===kind&&!f.properties.lead),
 {renderer:canvas,interactive:false,
 pointToLayer:(f,ll)=>L.circleMarker(ll,{radius:r,color:'#111',weight:0.7,
  fillColor:f.properties.col,fillOpacity:0.95})});
 const grp=L.layerGroup([ld,mk]);grp.addTo(map);layers[label]=grp;
 SPEC.push([label,f=>f.properties.fac===kind]);}
addFac('storage','storages',6);
addFac('production','production',5);
addFac('demand','industrial demand',5);
addFac('distribution','distribution',4);
addFac('terminal','terminals / ports',5);
add('CHANGED vs previous',f=>!!f.properties.ch&&!f.properties.fac,2.4,1);
/* hover: pick the feature NEAREST to the cursor (Leaflet would pick the last
   drawn one, which at low zoom is usually not the pipe you are pointing at) */
const CELL=0.25,IDX=new Map();
function rings(g){
 if(!g)return[];
 if(g.type==='Point')return[[g.coordinates]];
 if(g.type==='LineString')return[g.coordinates];
 if(g.type==='MultiLineString')return g.coordinates;
 if(g.type==='Polygon')return g.coordinates;
 if(g.type==='MultiPolygon'){const o=[];for(const p of g.coordinates)
  for(const r of p)o.push(r);return o;}
 return[];}
for(const f of D){
 if(f.properties.lead)continue;
 const rs=rings(f.geometry);f.__r=rs;
 const cells=new Set();let x0=1e9,y0=1e9,x1=-1e9,y1=-1e9;
 for(const r of rs)for(const c of r){
  if(c[0]<x0)x0=c[0];if(c[0]>x1)x1=c[0];
  if(c[1]<y0)y0=c[1];if(c[1]>y1)y1=c[1];
  cells.add(Math.floor(c[0]/CELL)+'|'+Math.floor(c[1]/CELL));}
 f.__b=[x0,y0,x1,y1];
 for(const k of cells){let a=IDX.get(k);if(!a)IDX.set(k,a=[]);a.push(f);}}
/* which layer(s) each feature belongs to - a layer unticked in the controls
   must not be offered by the hover picker either */
let AMASK=(1<<SPEC.length)-1;
for(const f of D){let m=0;
 for(let i=0;i<SPEC.length;i++)if(SPEC[i][1](f))m|=1<<i;f.__m=m;}
function syncMask(){let m=0;
 for(let i=0;i<SPEC.length;i++)if(map.hasLayer(layers[SPEC[i][0]]))m|=1<<i;
 AMASK=m;}
map.on('layeradd layerremove',syncMask);syncMask();
const BONUS=[1.5,2,1,0,0]; // slight preference: facility, new, line, CS, other
function prio(f){const p=f.properties;
 if(p.fac)return 0;if(p.ch)return 1;
 if(p.t==='pipe'||p.t==='valve'||p.t==='control valve')return 2;
 if(p.t==='compressor station')return 3;return 4;}
function sqDist(rs,pt){let best=1e18;
 for(const r of rs){
  if(r.length===1){const q=map.latLngToContainerPoint([r[0][1],r[0][0]]);
   const d0=(q.x-pt.x)*(q.x-pt.x)+(q.y-pt.y)*(q.y-pt.y);
   if(d0<best)best=d0;continue;}
  let pa=map.latLngToContainerPoint([r[0][1],r[0][0]]);
  for(let i=1;i<r.length;i++){
   const pb=map.latLngToContainerPoint([r[i][1],r[i][0]]);
   const dx=pb.x-pa.x,dy=pb.y-pa.y,l2=dx*dx+dy*dy;
   let t=l2?((pt.x-pa.x)*dx+(pt.y-pa.y)*dy)/l2:0;
   if(t<0)t=0;if(t>1)t=1;
   const ex=pa.x+t*dx-pt.x,ey=pa.y+t*dy-pt.y,d=ex*ex+ey*ey;
   if(d<best)best=d;pa=pb;}}
 return best;}
const tt=document.createElement('div');tt.className='tt';
document.getElementById('map').appendChild(tt);
/* dark halo on its own canvas: shows WHICH line the tooltip is about */
let lastT=0,curF=null;
function hover(pt){
 const res=360/(256*Math.pow(2,map.getZoom())),rad=12*res;
 const org=map.containerPointToLatLng(pt);
 const cx=Math.floor(org.lng/CELL),cy=Math.floor(org.lat/CELL);
 const span=Math.ceil(rad/CELL)+1;
 /* nearest cells first - a plain row scan runs out of the candidate budget in
    dense areas before it ever reaches the cell under the cursor */
 const offs=[];
 for(let i=-span;i<=span;i++)for(let j=-span;j<=span;j++)offs.push([i,j,i*i+j*j]);
 offs.sort((p,q)=>p[2]-q[2]);
 const seen=new Set();let best=null,bs=1e18,bd=1e18,n=0;
 for(const o of offs){
  if(n>6000)break;
  const a=IDX.get((cx+o[0])+'|'+(cy+o[1]));if(!a)continue;
  for(const f of a){
   if(!(f.__m&AMASK)||seen.has(f))continue;seen.add(f);
   const b=f.__b;
   if(b[0]>org.lng+rad||b[2]<org.lng-rad||b[1]>org.lat+rad||
      b[3]<org.lat-rad)continue;
   n++;
   const d=Math.sqrt(sqDist(f.__r,pt));
   if(d>12)continue;
   const s=d-BONUS[prio(f)];
   if(s<bs){bs=s;bd=d;best=f;}}}
 return best&&bd<=12?best:null;}
map.on('mousemove',e=>{const now=performance.now();
 if(now-lastT<60)return;lastT=now;
 const f=hover(e.containerPoint),box=map.getContainer();
 if(!f){tt.style.display='none';curF=null;box.style.cursor='';halo(null);return;}
 box.style.cursor='pointer';
 if(f!==curF){tt.innerHTML=tip(f);curF=f;halo(f);}
 tt.style.display='block';
 let x=e.containerPoint.x+14,y=e.containerPoint.y+14;
 if(x+tt.offsetWidth>box.clientWidth-8)x=e.containerPoint.x-tt.offsetWidth-14;
 if(y+tt.offsetHeight>box.clientHeight-8)y=e.containerPoint.y-tt.offsetHeight-14;
 tt.style.left=x+'px';tt.style.top=y+'px';});
map.on('mouseout',()=>{tt.style.display='none';curF=null;halo(null);});
L.control.layers(null,layers,{collapsed:false}).addTo(map);
const sc=L.control({position:'topright'});
sc.onAdd=function(){const d=L.DomUtil.create('div','leaflet-bar');
 d.innerHTML='<input id="q" placeholder="search project…" '+
  'style="width:220px;padding:5px;border:0">';return d};
sc.addTo(map);
let shL=null;
function doSearch(){const q=document.getElementById('q').value.
 toLowerCase();
 if(shL){map.removeLayer(shL);shL=null;}
 if(q.length<3)return;
 const m=D.filter(f=>{const i=f.properties.i||{};
  return ((i.proj||'')+';'+(i.also||'')+';'+(f.properties.n||'')).
   toLowerCase().includes(q);});
 if(!m.length)return;
 shL=L.geoJSON(m,{renderer:canvas,interactive:false,pointToLayer:(f,ll)=>L.circleMarker(ll,
  {radius:7,color:'#00e5ff',weight:2,fillColor:'#00e5ff',fillOpacity:0.5}),
  style:{color:'#00e5ff',weight:5,
  opacity:0.9}}).addTo(map);
 map.fitBounds(shL.getBounds().pad(0.3));}
document.getElementById('q').addEventListener('input',doSearch);
const leg=L.control({position:'bottomleft'});
leg.onAdd=function(){const d=L.DomUtil.create('div','legend');
 d.innerHTML='<span class="inst"><i style="background:#d7191c"></i>inserted'+
 ' H₂ corridor pipe<br></span>'+
 '<i style="background:#a855f7"></i>project-attributed base pipe<br>'+
 '<i style="background:#009e73"></i>source-verified base pipe<br>'+
 '<span class="cont"><i style="background:#a5d6a7"></i>corridor '+
 'continuation (inferred)<br></span>'+
 '<i style="background:#fff;border:1px solid #999"></i>unverified base '+
 'pipe<br><i style="background:#ffd400"></i>compressor station, valve,<br>'+
 '<i style="background:#ffd400"></i>pipe inside a station<br>'+
 '<span class="h2o"><i style="background:#3b82f6"></i>network connector<br></span>'+
 '<i style="background:#e8a020;border-radius:50%;height:9px;width:9px"></i>'+
 'storage <i style="background:#2f9e44;border-radius:50%;height:9px;width:9px">'+'</i>'+
 'production <i style="background:#d6336c;border-radius:50%;height:9px;width:9px">'+'</i>'+
 'demand <i style="background:#8e7cc3;border-radius:50%;height:9px;width:9px">'+'</i>'+
 'distribution <i style="background:#0b7285;border-radius:50%;height:9px;width:9px">'+'</i>'+
 'terminal<br>hover: id, '+
 'alias, DN, changes';return d};
leg.addTo(map);
const nch=D.filter(f=>f.properties.ch).length;
const nf=D.filter(f=>f.properties.fac).length;
document.getElementById('info').innerHTML=
 D.filter(f=>!f.properties.lead).length+' elements | <b>'+nch+' changed</b>'+
 (nf?' | <b>'+nf+' facilities</b>':'');
</script></body></html>
"""
