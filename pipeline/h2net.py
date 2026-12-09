"""h2net: H2 corridor geometry from document evidence (Arbeitspaket B).

Places named in project/section titles are geocoded against the CH4/H2
node gazetteer + feats; >=2 ordered hits give a corridor polyline.
Repurposed corridors are densified along the existing CH4 network.
"""
import json
import math
import re
import sqlite3
import unicodedata
from collections import deque

from . import config as C

GENERIC = {
    "project", "pipeline", "hydrogen", "section", "north", "south", "east",
    "west", "central", "corridor", "connection", "interconnection",
    "network", "system", "link", "line", "terminal", "storage", "border",
    "national", "green", "backbone", "collector", "branch", "stage",
    "phase", "part", "region", "cluster", "infrastructure", "repurposing",
    "compressor", "station", "valve", "pipeline", "h2t", "h2s", "h2m",
    "h2l", "h2e", "prj", "the", "and", "for", "with", "from", "towards",
    "between", "via", "extension", "expansion", "new", "construction",
    "baltic", "mediterranean", "adriatic", "north", "south", "east",
    "west", "northern", "southern", "eastern", "western", "cast", "system",
    "germany", "german", "deutsch", "deutsche", "france", "french",
    "francouzsko", "poland", "polish", "polnisch", "czech", "ceska",
    "ceske", "tschechisch", "slovakia", "slovak", "slowakei", "hungary",
    "hungarian", "austria", "austrian", "croatia", "croatian", "kroatien",
    "bosnia", "herzegovina", "serbia", "slovenia", "romania", "bulgaria",
    "greece", "greek", "turkey", "turkish", "italy", "italian", "spain",
    "spanish", "portugal", "sweden", "swedish", "finland", "finnish",
    "denmark", "danish", "norway", "norwegian", "estonia", "latvia",
    "lithuania", "netherlands", "dutch", "belgium", "belgian",
    "switzerland", "swiss", "ukraine", "ukrainian", "moldova", "albania",
    "north", "border", "sea", "island", "offshore", "onshore", "tie",
    "taking", "off", "takers", "energy", "doing", "industrial", "enablers",
    "infrastructure", "coast", "shore", "bank", "hill", "mountain",
    "forest", "valley", "karst", "apulia", "saar", "mosel", "bohemia",
    "moravia", "galicia", "transylvania", "catalonia", "basque",
    "wallonia", "flanders", "bavaria", "hessen", "westphalia", "sardinia",
    "sicily", "peloponnese", "thrace", "dakota",
}


def _norm(s):
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9 ]", " ", s.lower())


def gazetteer():
    """place name -> list of (lon, lat) candidate points."""
    g = {}

    def add(name, lon, lat):
        n = _norm(name).strip()
        if len(n) < 4 or n in GENERIC or lon is None or lat is None:
            return
        for w in [n] + ([x for x in n.split() if len(x) >= 5
                         and x not in GENERIC] if " " in n else []):
            g.setdefault(w, []).append((lon, lat))

    tc = sqlite3.connect(C.WORK / "topology.db")
    for nm, al, lo, la in tc.execute(
            "select name, alias, lon, lat from nodes where lon is not null"):
        add(nm, lo, la)
        if al and not re.search(r"\d{4}", al):
            add(al.split("^")[0], lo, la)
    jc = sqlite3.connect(C.JOINS_DB)
    for nm, lo, la in jc.execute(
            "select name, lon, lat from feats where name is not null "
            "and kind in ('cs','ugs','lng','ic')"):
        add(nm, lo, la)
    for nm, lo, la in jc.execute(
            "select name, lon, lat from geo_city where pop >= 2000 "
            "order by pop desc"):
        n = _norm(nm).strip()
        if len(n) < 4 or n in GENERIC:
            continue
        g.setdefault(n, [])
        if len(g[n]) < 4:
            g[n].append((lo, la))
    return g


def _scan(text, gaz):
    """ordered distinct gazetteer hits in text (word/bigram set lookup)."""
    words = _norm(text).split()
    hits, seen = [], set()
    for i in range(len(words) - 1):
        bg = words[i] + " " + words[i + 1]
        if bg in gaz and bg not in seen:
            hits.append((i, bg))
            seen.add(bg)
    for i, w in enumerate(words):
        if len(w) < 4 or w not in gaz or w in seen:
            continue
        if any(w in s or s in w for s in seen):
            continue
        hits.append((i, w))
        seen.add(w)
    hits.sort()
    return [(w, gaz[w]) for _, w in hits]


def _pick(places):
    """one point per place: nearest-neighbour chain; reject if any single
    jump > 400 km (ambiguous gazetteer hit dragged the chain away)."""
    pts = []
    prev = None
    for w, cand in places:
        if prev is None:
            c = cand[0]
        else:
            c = min(cand, key=lambda p: (p[0]-prev[0])**2 + (p[1]-prev[1])**2)
            if (c[0]-prev[0])**2 + (c[1]-prev[1])**2 > 3.6**2:
                return None
        pts.append(c)
        prev = c
    return pts


def build(force=False):
    jc = sqlite3.connect(C.JOINS_DB)
    if force:
        jc.execute("drop table if exists h2_corr")
        jc.execute("drop table if exists h2_corr_meta")
    jc.execute("create table if not exists h2_corr "
               "(pid text, seq int, lon real, lat real, name text)")
    jc.execute("create table if not exists h2_corr_meta "
               "(pid text primary key, name, code, new_rep, year, dn, bar, "
               "n_places, src_rel, locator, quote)")
    if jc.execute("select count(*) from h2_corr_meta").fetchone()[0] and \
            not force:
        raise SystemExit("h2_corr exists, use force")
    gaz = gazetteer()
    n_ok = 0
    for pid, name, rdesc, nr, yr, dn, bar, rel, loc, quote in jc.execute(
            "select pid, name, route_desc, new_rep, year, dn_mm, "
            "pressure_bar, src_rel, locator, quote from projects_dedup "
            "where kind='h2_pipe'"):
        code = (re.search(r"H2[A-Z]-[A-Z]?-?\d+[a-z]?", name or "")
                or [None])[0]
        text = (name or "") + " -- " + (rdesc or "")
        places = _scan(text, gaz)
        if len(places) < 2:
            continue
        pts = _pick(places)
        if pts is None:
            continue
        span = max(abs(p[0] - q[0]) + abs(p[1] - q[1])
                   for p in pts for q in pts)
        if span * 111 < 10 or span * 111 > 1600:
            continue
        n_ok += 1
        for i, (w, pt) in enumerate(zip([w for w, _ in places], pts)):
            jc.execute("insert into h2_corr values (?,?,?,?,?)",
                       (pid, i, pt[0], pt[1], w))
        jc.execute("insert into h2_corr_meta values (?,?,?,?,?,?,?,?,?,?,?)",
                   (pid, name, code, nr, yr, dn, bar, len(places),
                    rel, loc, quote[:600]))
    jc.commit()
    tot = jc.execute("select count(*) from projects_dedup "
                     "where kind='h2_pipe'").fetchone()[0]
    print(f"corridors: {n_ok}/{tot} h2_pipe projects with >=2 geocoded "
          f"places (gazetteer {len(gaz)} names)")


def _densify(pts, step_km=15.0):
    out = []
    for a, b in zip(pts, pts[1:]):
        dy = abs(b[1] - a[1]) * 111.0
        dx = abs(b[0] - a[0]) * 111.0 * math.cos(math.radians((a[1]+b[1])/2))
        n = max(2, int(math.hypot(dx, dy) / step_km))
        for i in range(n):
            t = i / n
            out.append((a[0] + (b[0]-a[0]) * t, a[1] + (b[1]-a[1]) * t))
    out.append(pts[-1])
    return out


def _grid(pts, cell=0.25):
    g = {}
    for i, (lo, la) in enumerate(pts):
        g.setdefault((int(lo / cell), int(la / cell)), []).append(i)
    return g


def _near(g, pts, lo, la, cell=0.25):
    """Nearest point index and distance in km (latitude-corrected)."""
    best, bi = 1e18, -1
    kx = math.cos(math.radians(la)) * 111.19
    x, y = int(lo / cell), int(la / cell)
    for dx in (-2, -1, 0, 1, 2):
        for dy in (-2, -1, 0, 1, 2):
            for i in g.get((x+dx, y+dy), ()):
                p = pts[i]
                d = ((p[0]-lo) * kx)**2 + ((p[1]-la) * 111.19)**2
                if d < best:
                    best, bi = d, i
    return bi, math.sqrt(best)


def apply_geojson(jc):
    """Swap gazetteer corridor polylines for real route geometry from the
    ENTSOG H2 map layers where project names match (token containment +
    spatial plausibility, mutual-best pairing)."""
    src = C.SOURCES / "h2inframap" / "ec_h2_map_layers.geojson"
    if not src.exists():
        print("apply_geojson: source missing")
        return 0
    feats = {}
    for f in json.loads(src.read_text(encoding="utf-8"))["features"]:
        g = f.get("geometry") or {}
        if g.get("type") not in ("LineString", "MultiLineString"):
            continue
        nm = (f.get("properties") or {}).get("Project_Na") or ""
        toks = set(_norm(nm).split()) - GENERIC
        if len(toks) < 2:
            continue
        parts = g["coordinates"] if g["type"] == "MultiLineString" \
            else [g["coordinates"]]
        e = feats.setdefault(_norm(nm).strip(), [toks, nm, []])
        for part in parts:
            e[2].append([(round(c[0], 6), round(c[1], 6)) for c in part])

    def bbox(pts):
        lo = [p[0] for p in pts]
        la = [p[1] for p in pts]
        return (min(lo), max(lo), min(la), max(la))

    def bgap(a, b):
        dx = max(b[0] - a[1], a[0] - b[1], 0) * 70.0
        dy = max(b[2] - a[3], a[2] - b[3], 0) * 111.0
        return math.hypot(dx, dy)

    fpoly = {k: (t, nm, pts, bbox([p for q in pts for p in q]))
             for k, (t, nm, pts) in feats.items()}
    # an EC corridor knows exactly which feature it was cut from (its locator
    # carries layer + feature index).  Use that pointer: the name matching
    # below would pair every corridor again as soon as one more corridor is
    # registered, and a corridor that loses its pair silently changes shape.
    by_idx = {}
    for f in json.loads(src.read_text(encoding="utf-8"))["features"]:
        p = f.get("properties") or {}
        g = f.get("geometry") or {}
        if "_layer" not in p or "_idx" not in p or \
                g.get("type") not in ("LineString", "MultiLineString"):
            continue
        parts = g["coordinates"] if g["type"] == "MultiLineString" \
            else [g["coordinates"]]
        by_idx[(p.get("map_layer"), p["_idx"])] = [
            [(round(c[0], 6), round(c[1], 6)) for c in pt] for pt in parts]

    def write_poly(pid, parts):
        jc.execute("delete from h2_poly where pid=?", (pid,))
        seq = 0
        for part in parts:
            for lo, la in _densify(part):
                jc.execute("insert or replace into h2_poly values(?,?,?,?,?)",
                           (pid, seq, lo, la, "geojson"))
                seq += 1

    best_f, best_c = {}, {}
    npid = 0
    pinned = []
    for pid, nm, loc in jc.execute(
            "select pid, name, locator from h2_corr_meta"):
        pts = [(lo, la) for lo, la in jc.execute(
            "select lon, lat from h2_poly where pid=? order by seq",
            (pid,))]
        ct = set(_norm(nm or "").split()) - GENERIC
        if len(pts) < 2 or len(ct) < 2:
            continue
        npid += 1
        if pid.startswith("EC-"):
            mt = re.search(r"layer=(.*?) idx=(\d+)$", loc or "")
            parts = by_idx.get((mt.group(1), int(mt.group(2)))) if mt else None
            if parts:
                pinned.append((pid, parts))
                continue
        cb = bbox(pts)
        for fk, (ft, _n, _p, fb) in fpoly.items():
            cont = len(ct & ft) / min(len(ct), len(ft))
            gap = bgap(cb, fb)
            if cont < 0.8 or gap > 250:
                continue
            key = (cont, -gap)
            if key > best_f.get(pid, ((0, 0),))[0]:
                best_f[pid] = (key, fk)
            if key > best_c.get(fk, ((0, 0),))[0]:
                best_c[fk] = (key, pid)
    n = 0
    for pid, parts in pinned:
        write_poly(pid, parts)
        n += 1
    for pid, (_k, fk) in best_f.items():
        if best_c.get(fk, (None, None))[1] != pid:
            continue
        write_poly(pid, fpoly[fk][2])
        n += 1
    jc.commit()
    print(f"apply_geojson: {n}/{npid} corridors given real map geometry "
          f"({len(pinned)} pinned to their source feature, "
          f"{len(fpoly)} features to match by name)")
    return n


def overlay(force=False):
    """Densify corridor polylines (straight lines through gazetteer
    waypoints; real geometry via apply_geojson), then reverse-overlay
    onto H2 elements -> h2_patch."""
    jc = sqlite3.connect(C.JOINS_DB)
    tc = sqlite3.connect(C.TOPOLOGY_DB)
    if force:
        jc.execute("drop table if exists h2_poly")
        jc.execute("drop table if exists h2_patch")
    jc.execute("create table if not exists h2_poly(pid TEXT, seq INTEGER, "
               "lon REAL, lat REAL, src TEXT, primary key(pid, seq))")
    jc.execute("create table if not exists h2_patch(elem_id TEXT, pid TEXT, "
               "dist_km REAL, score REAL, primary key(elem_id, pid))")

    chains = {}
    for pid, seq, lo, la in jc.execute(
            "select pid, seq, lon, lat from h2_corr order by pid, seq"):
        chains.setdefault(pid, []).append((lo, la))
    meta = {r[0]: r for r in jc.execute(
        "select pid, name, code, new_rep, dn from h2_corr_meta")}

    for pid, verts in chains.items():
        poly, src = _densify(verts), "direct"
        for i, (lo, la) in enumerate(poly):
            jc.execute("insert or replace into h2_poly values (?,?,?,?,?)",
                       (pid, i, lo, la, src))
    jc.commit()
    apply_geojson(jc)

    gj = {r[0] for r in jc.execute(
        "select distinct pid from h2_poly where src='geojson'")}
    grids = {}
    for kind in ("gj_old", "gj_EC", "gz_old", "gz_EC"):
        pts, ids = [], []
        gjs = kind.startswith("gj")
        for pid, lo, la in jc.execute(
                "select pid, lon, lat from h2_poly order by pid, seq"):
            if (pid in gj) != gjs or \
                    pid.startswith("EC-") != kind.endswith("EC"):
                continue
            pts.append((lo, la))
            ids.append(pid)
        grids[kind] = (pts, ids, _grid(pts) if pts else {})
    kept = 0
    for eid, name, alias, lo, la in tc.execute(
            "select id, name, alias, mid_lon, mid_lat from elements "
            "where topology='H2' and mid_lon is not null"):
        pid = d = None
        rad = None
        for kind in ("gj_old", "gj_EC", "gz_old", "gz_EC"):
            pts, ids, g = grids[kind]
            r = 20 if kind.startswith("gj") else 5
            bi, dd = _near(g, pts, lo, la) if pts else (-1, 99)
            if bi >= 0 and dd <= r and (rad is None or dd < rad):
                pid, d, rad = ids[bi], dd, r
        if pid is None:
            continue
        m = meta.get(pid, (None, "", "", "", None))
        code = m[2] or ""
        et = set(_norm(f"{name} {alias or ''}").split())
        ct = set(_norm(f"{m[1]} {code}").split()) - GENERIC
        ov = len(et & ct) / max(len(ct), 1)
        s = 0.7 * (1 - d / float(rad)) + 0.3 * ov
        if code and code.lower() in f"{name} {alias or ''}".lower():
            s += 0.5
        if s >= 0.45:
            jc.execute("insert or replace into h2_patch values (?,?,?,?)",
                       (eid, pid, round(d, 2), round(s, 3)))
            kept += 1
    jc.commit()
    print(f"overlay: {len(chains)} corridors, {kept} H2 elements matched")


def emit(min_score=0.6):
    """Gated patch pass: corridor attributes onto H2 elements -> v0009.
    Every proposal runs a G1-style verbatim check against the source block;
    full Prüflog to reports/h2_overlay_prueflog.csv."""
    from . import patch as P
    from .retrieve import _block_text
    jc = sqlite3.connect(C.JOINS_DB)
    idx = sqlite3.connect(C.TEXT_IDX_DB)
    src = P._latest_file("H2")
    out_dir = C.TOPOLOGIES
    vdir = None
    for v in range(1, 99):
        cand = out_dir / f"v{v:04d}"
        if not cand.exists():
            vdir, ver = cand, f"v{v:04d}"
            break
    vdir.mkdir()
    out_xml = vdir / src.name
    ops, log = [], []
    block_cache = {}
    for eid, pid, d, s in jc.execute(
            "select elem_id, pid, dist_km, score from h2_patch "
            "where score >= ? order by score", (min_score,)):
        m = jc.execute("select name, code, dn, src_rel, locator, quote "
                       "from h2_corr_meta where pid=?", (pid,)).fetchone()
        if not m:
            continue
        name, code, dn, rel, loc, quote = m
        key = (rel, loc)
        if key not in block_cache:
            blk = _block_text(idx, rel, loc)
            block_cache[key] = blk[2] if blk else ""
        txt = block_cache[key]
        if not code:
            mt = re.search(r"H2[A-Z]-[A-Z]?-?\d+[a-z]?", txt)
            code = mt.group(0) if mt else None
        for attr, val in (("alias", code), ("diameter", dn)):
            if val is None or val == "":
                continue
            sval = str(val)
            if attr == "diameter":
                pat = r"(?<![\d.])" + re.escape(sval.split(".")[0]) + \
                      r"(?:\.0+)?(?![\d.])"
                ok = re.search(pat, txt) is not None
            else:
                ok = sval.lower() in txt.lower()
            log.append([eid, attr, val, pid, name, d, s, rel, loc,
                        "PASS" if ok else "FAIL verbatim"])
            if ok:
                ops.append({"op": "set_attr", "target": f"ELEMENT[id={eid}]",
                            "attr": attr, "old": None, "new": str(val)})
    applied, skipped = P.apply_ops("H2", ops, out_xml)
    problems = P.integrity("H2", out_xml, applied)
    import csv as _csv
    with open(C.REPORTS / "h2_overlay_prueflog.csv", "w", newline="",
              encoding="utf-8") as f:
        w = _csv.writer(f, delimiter=";")
        w.writerow(["element", "attr", "wert", "korridor_pid", "korridor",
                    "distanz_km", "score", "quelle", "fundstelle", "pruefung"])
        w.writerows(log)
    man = {"version": ver, "parent": {"file": src.name,
                                      "sha256": P.sha256_file(src)},
           "outputs": {src.name: {"sha256": P.sha256_file(out_xml),
                                  "ops_applied": len(applied),
                                  "integrity": "ok" if not problems
                                  else problems}},
           "note": f"H2 overlay: corridor attrs via G1 verbatim gate; "
                   f"{len(ops)} proposed, {len(applied)} applied, "
                   f"{len(skipped)} skipped; "
                   f"Prueflog reports/h2_overlay_prueflog.csv"}
    (vdir / "manifest.json").write_text(json.dumps(man, indent=1),
                                        encoding="utf-8")
    print(f"{ver}: proposed {len(ops)}, applied {len(applied)}, "
          f"skipped {len(skipped)}, integrity "
          f"{'ok' if not problems else problems} -> {vdir}")



def _hav(a, b):
    r = 6371.0
    p1, p2 = math.radians(a[1]), math.radians(b[1])
    dp, dl = p2 - p1, math.radians(b[0] - a[0])
    h = (math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2)
         * math.sin(dl / 2) ** 2)
    return 2 * r * math.asin(math.sqrt(h))


UPSERT_PATCH = (
    "insert into h2_patch values(?,?,?,?) on conflict(elem_id,pid) do "
    "update set dist_km=min(dist_km,excluded.dist_km), "
    "score=max(score,excluded.score)")


def _pt_seg(p, a, b):
    ax, ay = a
    dx, dy = (b[0] - ax) * 70.0, (b[1] - ay) * 111.0
    px, py = (p[0] - ax) * 70.0, (p[1] - ay) * 111.0
    if dx == dy == 0:
        return math.hypot(px, py)
    t = max(0.0, min(1.0, (px * dx + py * dy) / (dx * dx + dy * dy)))
    return math.hypot(px - t * dx, py - t * dy)


def _proj_poly(p, pts):
    """Nearest point on polyline pts (lon/lat) to p -> ((lon, lat), km)."""
    best, bd = None, 1e18
    for a, b in zip(pts, pts[1:]):
        if _hav(a, b) > 50:
            continue
        ax, ay = a[0] * 70.0, a[1] * 111.0
        dx, dy = (b[0] * 70.0 - ax), (b[1] * 111.0 - ay)
        px, py = (p[0] * 70.0 - ax), (p[1] * 111.0 - ay)
        if dx == dy == 0:
            continue
        t = max(0.0, min(1.0, (px * dx + py * dy) / (dx * dx + dy * dy)))
        dd = math.hypot(px - t * dx, py - t * dy)
        if dd < bd:
            bd, best = dd, ((ax + t * dx) / 70.0, (ay + t * dy) / 111.0)
    return best, bd


def _dp(pts, tol):
    if len(pts) < 3:
        return list(pts)
    a, b = pts[0], pts[-1]
    if _hav(a, b) < 1e-9:
        return [a, b]
    dm, bi = -1.0, -1
    for i in range(1, len(pts) - 1):
        d = _pt_seg(pts[i], a, b) * 111.19
        if d > dm:
            dm, bi = d, i
    if dm > tol:
        left = _dp(pts[:bi + 1], tol)
        right = _dp(pts[bi:], tol)
        return left[:-1] + right
    return [a, b]


def _graph_from_xml(path):
    import xml.etree.ElementTree as ET
    import networkx as nx
    g = nx.Graph()
    for ev, el in ET.iterparse(path):
        if ev != "end":
            continue
        if el.tag == "ELEMENT" and el.get("id") and el.get("type") == "pipe":
            ends = [int(n.get("id")) for n in el.findall("NODE")
                    if n.get("id")]
            if len(ends) == 2:
                g.add_edge(ends[0], ends[1], eid=int(el.get("id")),
                           len=float(el.get("length") or 1.0))
            el.clear()
    return g, {ed["eid"]: (u, v) for u, v, ed in g.edges(data=True)}


def _bridge_pass(G, eend, owner, jc, tc, log, polys, nm_cache, attr):
    """Attribute unattributed pipes that lie between two clusters of the
    same corridor. Multi-label BFS: sources are grouped into connected
    components (union-find); every node keeps up to 8 component labels,
    so meeting detection is independent of source iteration order. When a
    label from component A reaches a node already labeled by component B,
    the two chains plus the meeting edge form the gap chain."""
    nbridge = 0
    for _round in range(4):
        before = nbridge
        for pid in sorted({p for s in owner.values() for p in s}):
            srcs = [e for e, s in owner.items() if pid in s]
            if len(srcs) < 2:
                continue
            uf = {}

            def find(x):
                uf.setdefault(x, x)
                while uf[x] != x:
                    uf[x] = uf[uf[x]]
                    x = uf[x]
                return x

            n2c = {}
            for e in srcs:
                for nd in eend[e]:
                    if nd in n2c:
                        ra, rb = find(n2c[nd]), find(e)
                        if ra != rb:
                            uf[ra] = rb
                    else:
                        n2c[nd] = e
            lab = {}
            dq = deque()
            for e in srcs:
                c0 = find(e)
                for nd in eend[e]:
                    lv = lab.setdefault(nd, {})
                    if c0 not in lv:
                        lv[c0] = (0, None, None)
                        dq.append((nd, c0))

            def walk(nd, c):
                ch = []
                d, pv, pe = lab[nd][c]
                while d > 0:
                    ch.append(pe)
                    nd = pv
                    d, pv, pe = lab[nd][c]
                return ch

            while dq:
                u, cu = dq.popleft()
                if lab[u][cu][0] > 12:
                    continue
                for v, ed in G[u].items():
                    e2 = ed["eid"]
                    if pid in owner.get(e2, ()):
                        continue
                    lv = lab.setdefault(v, {})
                    if cu in lv:
                        continue
                    for cv in list(lv):
                        if find(cu) == find(cv):
                            continue
                        seen_c = {c for c in walk(u, cu) + [e2] + walk(v, cv)
                                  if pid not in owner.get(c, ())}
                        if not seen_c or len(seen_c) > 10 or sum(
                                G[eend[c][0]][eend[c][1]]["len"] or 1.0
                                for c in seen_c) > 100:
                            continue
                        chain = list(seen_c)
                        meta = nm_cache.get(pid)
                        if meta is None:
                            meta = nm_cache[pid] = jc.execute(
                                "select name, code, dn from h2_corr_meta "
                                "where pid=?", (pid,)).fetchone() or ("",
                                                                      "",
                                                                      None)
                        pts = polys.get(pid)
                        if pts is None:
                            pts = polys[pid] = [(r[0], r[1]) for r in
                                                jc.execute(
                                "select lon, lat from h2_poly "
                                "where pid=? order by seq", (pid,))]
                        for c in chain:
                            r = tc.execute(
                                "select mid_lon, mid_lat from elements "
                                "where topology='H2' and id=?",
                                (c,)).fetchone()
                            dd = _proj_poly(r, pts)[1] \
                                if r and r[0] and len(pts) > 1 else 0.0
                            jc.execute(UPSERT_PATCH,
                                       (c, pid, round(dd, 2), 0.6))
                            owner.setdefault(c, set()).add(pid)
                            if attr is not None and (
                                    c not in attr or dd < attr[c][0]):
                                attr[c] = (round(dd, 2), pid)
                            log.append((c, pid, (meta[0] or "")[:80],
                                        meta[1] or "", meta[2] or 1000.0,
                                        round(dd, 2), "bridge", "B"))
                            nbridge += 1
                        ra, rb = find(cu), find(cv)
                        if ra != rb:
                            uf[ra] = rb
                    if len(lv) >= 8:
                        continue
                    lv[cu] = (lab[u][cu][0] + 1, u, e2)
                    dq.append((v, cu))
        if nbridge == before:
            break
    return nbridge


def insert(max_new=1500, pids=None):
    """Insert uncovered corridor stretches as NEW H2 elements -> vNNNN.

    A corridor point is 'covered' when within 20 km of an element already
    attributed to that corridor (h2_patch score >= 0.6). Consecutive
    uncovered runs >= 15 km become node/element chains (confidence C,
    Prueflog: reports/h2_insert_prueflog.csv).
    """
    import csv as _csv
    import xml.etree.ElementTree as ET
    from pyproj import Transformer
    from . import patch as P
    from .util import sha256_file
    jc = sqlite3.connect(C.JOINS_DB)
    tc = sqlite3.connect(C.TOPOLOGY_DB)
    tr = Transformer.from_crs("EPSG:4326", "EPSG:3035", always_xy=True)
    src = P._latest_file("H2")
    tree = ET.parse(src)
    root = tree.getroot()
    nodes = root.find("NODES")
    elems = root.find("ELEMENTS")
    ctr = {"nid": max(int(x.get("id")) for x in nodes.findall("NODE")) + 1,
           "eid": max(int(x.get("id")) for x in elems) + 1}
    log = []
    n_new = [0]
    attr = {}
    ins, ins_eids = [], []
    ig = {}
    nmap = {r[0]: (r[1], r[2]) for r in tc.execute(
        "select id, lon, lat from nodes where topology='H2' "
        "and lon is not null")}
    h2pts, h2eids = [], []
    for eid, na, nb in tc.execute(
            "select id, a_node, b_node from elements where topology='H2' "
            "and type='pipe' and a_node is not null"):
        pa, pb = nmap.get(na), nmap.get(nb)
        if not pa or not pb:
            continue
        k = max(1, int(_hav(pa, pb) / 2.0))
        for i in range(k + 1):
            t = i / k
            h2pts.append((pa[0] + t * (pb[0] - pa[0]),
                          pa[1] + t * (pb[1] - pa[1])))
            h2eids.append(eid)
    h2g = _grid(h2pts)
    mids, mid_eids = [], []
    for eid, mlon, mlat in tc.execute(
            "select id, mid_lon, mid_lat from elements where topology='H2' "
            "and type='pipe' and mid_lon is not null"):
        mids.append((mlon, mlat))
        mid_eids.append(eid)
    mg = _grid(mids)
    import networkx as nx
    G = nx.Graph()
    nrec = list(tc.execute(
        "select id, lon, lat from nodes where topology='H2' "
        "and lon is not null"))
    nids = [r[0] for r in nrec]
    npts = [(r[1], r[2]) for r in nrec]
    for r in nrec:
        G.add_node(r[0])
    for eid, a, b, ln in tc.execute(
            "select id, a_node, b_node, length_km from elements "
            "where topology='H2' and type='pipe' "
            "and a_node is not null and b_node is not null"):
        if a in G and b in G and a != b:
            G.add_edge(a, b, len=ln or 1.0, eid=eid)
    ng = _grid(npts) if npts else {}

    patch_eids = {}
    for eid, pid in jc.execute(
            "select elem_id, pid from h2_patch where score >= 0.6"):
        try:
            patch_eids.setdefault(int(eid), set()).add(pid)
        except (TypeError, ValueError):
            continue
    node_pid = {}
    for eid, a, b in tc.execute(
            "select id, a_node, b_node from elements where topology='H2' "
            "and type='pipe' and a_node is not null and b_node is not null"):
        ps = patch_eids.get(eid)
        if ps:
            node_pid.setdefault(a, set()).update(ps)
            node_pid.setdefault(b, set()).update(ps)
    stitch_cache = {}

    def stitch_geo(pid):
        pts = stitch_cache.get(pid)
        if pts is None:
            pts = stitch_cache[pid] = [(r[0], r[1]) for r in jc.execute(
                "select lon, lat from h2_poly where pid=? order by seq",
                (pid,))]
        return pts

    def near_same_pid(pid, pt, skip):
        i, d = -1, 1e18
        if not npts:
            return i, d
        cp = stitch_geo(pid)
        x, y = int(pt[0] / 0.25), int(pt[1] / 0.25)
        for gx in range(x - 5, x + 6):
            for gy in range(y - 5, y + 6):
                for j in ng.get((gx, gy), ()):
                    if nids[j] in skip:
                        continue
                    dd = _hav(pt, npts[j])
                    if dd > 60 or dd >= d:
                        continue
                    ok = dd <= 40 and pid in node_pid.get(nids[j], ())
                    if not ok and len(cp) > 1:
                        _, dc = _proj_poly(npts[j], cp)
                        ok = (dd <= 40 and dc <= 25) or (dd <= 60 and dc <= 15)
                    if ok:
                        i, d = j, dd
        return i, d

    st_cnt = [0, 0, 0]

    def flush(run, name, code, dn, pid):
        if n_new[0] >= max_new or len(run) < 2:
            return
        if sum(_hav(a, b) for a, b in zip(run, run[1:])) < 15:
            return
        run = _dp(run, 1.2)
        run3 = [run[0]]
        for pt in run[1:]:
            prev = run3[-1]
            k = max(1, int(_hav(prev, pt) / 25.0 + 0.9999))
            for i in range(1, k + 1):
                t = i / k
                run3.append((prev[0] + t * (pt[0] - prev[0]),
                             prev[1] + t * (pt[1] - prev[1])))
        run = run3
        run2 = [run[0]]
        for pt in run[1:]:
            if _hav(run2[-1], pt) >= 0.1:
                run2.append(pt)
        if len(run2) < 2:
            return
        run = run2
        seg_eids = []
        ids = []
        for lon, lat in run:
            x, y = tr.transform(lon, lat)
            nid = ctr["nid"]
            ctr["nid"] += 1
            ne = ET.SubElement(nodes, "NODE")
            ne.set("id", str(nid))
            ne.set("name", f"H2KOR{pid}-{nid}")
            ne.set("alias", "")
            ne.set("x", f"{x:.6f}")
            ne.set("y", f"{y:.6f}")
            ne.set("height", "0.0")
            ids.append(nid)
            # make this node stitchable for later corridors
            npts.append((lon, lat))
            nids.append(nid)
            ng.setdefault((int(lon / 0.25), int(lat / 0.25)),
                          []).append(len(npts) - 1)
        for i in range(len(run) - 1):
            eid = ctr["eid"]
            ctr["eid"] += 1
            el = ET.SubElement(elems, "ELEMENT")
            el.set("id", str(eid))
            el.set("type", "pipe")
            el.set("name", f"H2KOR{pid}-{eid}")
            el.set("alias", code or "")
            el.set("subsystem", "101")
            el.set("diameter", str(dn) if dn else "1000.0")
            el.set("diameter_unit", "mm")
            el.set("roughness", "0.006")
            el.set("roughness_unit", "mm")
            seg = _hav(run[i], run[i + 1])
            el.set("length", f"{seg:.3f}")
            el.set("length_unit", "km")
            el.set("pwm", "DIAMETER")
            el.set("dm", "base")
            el.set("pwp", "1.0")
            el.set("sizeFactor", "250.0")
            for k, nid in ((0, ids[i]), (1, ids[i + 1])):
                ch = ET.SubElement(el, "NODE")
                ch.set("id", str(nid))
                ch.set("connection", str(k))
            log.append((eid, pid, (name or "")[:80], code or "",
                        dn or 1000.0, round(seg, 3), "gazetteer", "C"))
            jc.execute(UPSERT_PATCH, (eid, pid, 0.0, 0.7))
            n_new[0] += 1
            seg_eids.append(eid)
        for i, pt in enumerate(run):
            e2 = ([] + ([seg_eids[i - 1]] if i > 0 else [])
                  + ([seg_eids[i]] if i < len(run) - 1 else []))
            ins.append(pt)
            ins_eids.append(e2)
            ig.setdefault((int(pt[0] / 0.25), int(pt[1] / 0.25)),
                          []).append(len(ins) - 1)
        ids_s = set(ids)
        for (end, pt) in ((ids[0], run[0]), (ids[-1], run[-1])):
            if n_new[0] >= max_new:
                return
            i, d = _near(ng, npts, pt[0], pt[1]) if npts else (-1, 1e18)
            if i >= 0 and d <= 10 and nids[i] not in ids_s:
                st_cnt[0] += 1
            else:
                i, d = near_same_pid(pid, pt, ids_s)
                if not (i >= 0 and d <= 60):
                    st_cnt[2] += 1
                    continue
                st_cnt[1] += 1
            eid = ctr["eid"]
            ctr["eid"] += 1
            el = ET.SubElement(elems, "ELEMENT")
            el.set("id", str(eid))
            el.set("type", "pipe")
            el.set("name", f"H2KOR{pid}-{eid}")
            el.set("alias", code or "")
            el.set("subsystem", "101")
            el.set("diameter", str(dn) if dn else "1000.0")
            el.set("diameter_unit", "mm")
            el.set("roughness", "0.006")
            el.set("roughness_unit", "mm")
            el.set("length", f"{d:.3f}")
            el.set("length_unit", "km")
            el.set("pwm", "DIAMETER")
            el.set("dm", "base")
            el.set("pwp", "1.0")
            el.set("sizeFactor", "250.0")
            for k, nid in ((0, end), (1, nids[i])):
                ch = ET.SubElement(el, "NODE")
                ch.set("id", str(nid))
                ch.set("connection", str(k))
            log.append((eid, pid, (name or "")[:80], code or "",
                        dn or 1000.0, round(d, 3), "network-link", "C"))
            jc.execute(UPSERT_PATCH, (eid, pid, round(d, 2), 0.7))
            n_new[0] += 1

    def handle(run, name, code, dn, pid):
        if len(run) < 2 or sum(
                _hav(a, b) for a, b in zip(run, run[1:])) < 15:
            return
        flush(run, name, code, dn, pid)

    gj = {r[0] for r in jc.execute(
        "select distinct pid from h2_poly where src='geojson'")}
    sel = ("select pid, name, code, dn from h2_corr_meta m "
           + ("where pid in (%s) " % ",".join("?" * len(pids)) if pids else "")
           + "order by (m.pid like 'EC-%'), "
           "(select count(*) from h2_poly p where p.pid=m.pid) desc")
    for pid, name, code, dn in jc.execute(sel, pids or []):
        pts = [(r[0], r[1]) for r in jc.execute(
            "select lon, lat from h2_poly where pid=? order by seq", (pid,))]
        if len(pts) < 2:
            continue
        seen = {}
        for i in range(len(pts) - 1) if pid in gj else ():
            a, b = pts[i], pts[i + 1]
            if _hav(a, b) > 50:
                continue
            for gx in range(int(min(a[0], b[0]) / .25) - 1,
                            int(max(a[0], b[0]) / .25) + 2):
                for gy in range(int(min(a[1], b[1]) / .25) - 1,
                                int(max(a[1], b[1]) / .25) + 2):
                    for j in mg.get((gx, gy), ()):
                        if j not in seen:
                            d = _pt_seg(mids[j], a, b)
                            if d <= (10 if pid in gj else 5):
                                seen[j] = round(d, 2)
        for j, d in seen.items():
            jc.execute(UPSERT_PATCH, (mid_eids[j], pid, d, 0.65))
            e0 = mid_eids[j]
            if e0 not in attr or d < attr[e0][0]:
                attr[e0] = (d, pid)
        eids = [r[0] for r in jc.execute(
            "select elem_id from h2_patch where pid=? and score>=0.6",
            (pid,))]
        matched = [(r[0], r[1]) for r in tc.execute(
            "select mid_lon, mid_lat from elements where topology='H2' "
            "and id in (%s)" % ",".join("?" * len(eids)), eids)] \
            if eids else []
        dense = [pts[0]]
        for a, b in zip(pts, pts[1:]):
            if _hav(a, b) > 50:
                dense.append(b)
                continue
            k = max(1, int(_hav(a, b) / 2.0))
            for i in range(1, k + 1):
                t = i / k
                dense.append((a[0] + t * (b[0] - a[0]),
                              a[1] + t * (b[1] - a[1])))
        run = []
        for i, p in enumerate(dense):
            if run and _hav(run[-1], p) > 50:
                handle(run, name, code, dn, pid)
                run = []
            covered = bool(matched) and min(
                _hav(p, m) for m in matched) <= 20
            if not covered and h2pts:
                bi, dd = _near(h2g, h2pts, p[0], p[1])
                if dd <= 15:
                    covered = True
                    jc.execute(UPSERT_PATCH,
                               (h2eids[bi], pid, round(dd, 2), 0.65))
                    e0 = h2eids[bi]
                    if e0 not in attr or dd < attr[e0][0]:
                        attr[e0] = (round(dd, 2), pid)
            if not covered and ins:
                ii, dd = _near(ig, ins, p[0], p[1])
                if dd <= 15:
                    covered = True
                    for e2 in ins_eids[ii]:
                        jc.execute(UPSERT_PATCH,
                                   (e2, pid, round(dd, 2), 0.65))
            if not covered:
                run.append(p)
            elif run:
                handle(run, name, code, dn, pid)
                run = []
        handle(run, name, code, dn, pid)

    polys, nm_cache = {}, {}
    eend = {ed["eid"]: (a, b) for a, b, ed in G.edges(data=True)}
    owner = {}
    for eid, pp in jc.execute(
            "select elem_id, pid from h2_patch where score >= 0.6"):
        try:
            eid = int(eid)
        except (TypeError, ValueError):
            continue
        if eid in eend:
            owner.setdefault(eid, set()).add(pp)
    nbridge = _bridge_pass(G, eend, owner, jc, tc, log, polys, nm_cache,
                           attr)
    print(f"bridge: {nbridge} gap elements attributed")

    eend_b, adj_b = {}, {}
    for eid, na, nb in tc.execute(
            "select id, a_node, b_node from elements where topology='H2' "
            "and type='pipe' and a_node is not null and b_node is not null"):
        eend_b[eid] = (na, nb)
        adj_b.setdefault(na, []).append(eid)
        adj_b.setdefault(nb, []).append(eid)

    def corr_pts(pid):
        pts = polys.get(pid)
        if pts is None:
            pts = polys[pid] = [(r[0], r[1]) for r in jc.execute(
                "select lon, lat from h2_poly where pid=? order by seq",
                (pid,))]
        return pts

    def _ang(p, q, r):
        if not (p and q and r):
            return 180.0
        v1 = ((p[0] - q[0]) * .62, p[1] - q[1])
        v2 = ((r[0] - q[0]) * .62, r[1] - q[1])
        d1 = math.hypot(*v1)
        d2 = math.hypot(*v2)
        if d1 < 1e-9 or d2 < 1e-9:
            return 180.0
        c = (v1[0] * v2[0] + v1[1] * v2[1]) / (d1 * d2)
        return math.degrees(math.acos(max(-1.0, min(1.0, c))))

    orig = dict(nmap)
    frozen, moved, mdist = set(), {}, {}
    while True:
        moved, mdist = {}, {}
        for n, en in adj_b.items():
            if n in frozen or len(en) != 2 or n not in nmap:
                continue
            ps = set()
            for e2 in en:
                v = attr.get(e2)
                if not v or v[1] not in gj:
                    ps = None
                    break
                ps.add(v[1])
            if not ps or len(ps) != 1:
                continue
            pts = corr_pts(next(iter(ps)))
            if len(pts) < 2:
                continue
            q, d = _proj_poly(nmap[n], pts)
            if 2 < d <= 5:
                o1, o2 = [
                    (eend_b[e2][1] if eend_b[e2][0] == n else eend_b[e2][0])
                    for e2 in en]

                def pos(x, _m=moved, _n=nmap, _o=orig):
                    return _m.get(x) or _n.get(x) or _o.get(x)
                if _ang(pos(o1), q, pos(o2)) < \
                        _ang(orig.get(o1), orig.get(n), orig.get(o2)) - 5:
                    continue
                moved[n] = q
                mdist[n] = d
        bad = set()
        for na, nb in eend_b.values():
            if na not in moved and nb not in moved:
                continue
            pa = moved.get(na) or nmap.get(na)
            pb = moved.get(nb) or nmap.get(nb)
            if pa and pb and _hav(pa, pb) < 0.5:
                bad.add(na)
                bad.add(nb)
        if not bad:
            break
        frozen |= bad
    for eid, (na, nb) in eend_b.items():
        if na not in moved and nb not in moved:
            continue
        pid = attr[eid][1]
        meta = nm_cache.get(pid)
        if meta is None:
            meta = nm_cache[pid] = jc.execute(
                "select name, code, dn from h2_corr_meta where pid=?",
                (pid,)).fetchone() or ("", "", None)
        log.append((eid, pid, (meta[0] or "")[:80], meta[1] or "",
                    meta[2] or 1000.0,
                    round(min(mdist[n] for n in (na, nb) if n in moved), 2),
                    "rerouted", "B"))
    xnodes = {int(x.get("id")): x for x in nodes.findall("NODE")}
    for nid, (lon, lat) in moved.items():
        el = xnodes.get(nid)
        if el is None:
            continue
        x, y = tr.transform(lon, lat)
        el.set("x", f"{x:.6f}")
        el.set("y", f"{y:.6f}")
    xelems = {int(x.get("id")): x for x in elems.findall("ELEMENT")}
    for eid, na, nb in tc.execute(
            "select id, a_node, b_node from elements where topology='H2' "
            "and a_node is not null and b_node is not null"):
        if na in moved or nb in moved:
            pa = moved.get(na) or nmap.get(na)
            pb = moved.get(nb) or nmap.get(nb)
            el = xelems.get(eid)
            if pa and pb and el is not None:
                el.set("length", f"{_hav(pa, pb):.3f}")

    jc.commit()
    vdir = ver = None
    for v in range(1, 99):
        cand = C.TOPOLOGIES / f"v{v:04d}"
        if not cand.exists():
            vdir, ver = cand, f"v{v:04d}"
            break
    vdir.mkdir()
    out_xml = vdir / src.name
    tree.write(out_xml, encoding="utf-8", xml_declaration=True)
    problems = P.integrity("H2", out_xml, [])
    g2, eend2 = _graph_from_xml(out_xml)
    owner2 = {}
    for eid2, pp in jc.execute("select elem_id, pid from h2_patch "
                               "where score>=0.6"):
        try:
            eid2 = int(eid2)
        except (TypeError, ValueError):
            continue
        if eid2 in eend2:
            owner2.setdefault(eid2, set()).add(pp)
    n2 = _bridge_pass(g2, eend2, owner2, jc, tc, log, polys, nm_cache, None)
    jc.commit()
    print(f"bridge pass 2: {n2} more gap elements attributed")
    man = {"version": ver, "parent_version": src.parent.name,
           "parent": {src.name: sha256_file(src)},
           "outputs": {src.name: {"sha256": sha256_file(out_xml),
                                  "new_elements": n_new[0],
                                  "integrity": "ok" if not problems
                                  else problems}},
           "note": f"H2 corridor insertions (confidence C): {n_new[0]} "
                   f"new elements, {len(moved)} nodes rerouted onto "
                   f"corridor; Prueflog reports/h2_insert_prueflog.csv"}
    (vdir / "manifest.json").write_text(json.dumps(man, indent=1),
                                        encoding="utf-8")
    with open(C.REPORTS / "h2_insert_prueflog.csv", "w", newline="",
              encoding="utf-8") as f:
        w = _csv.writer(f, delimiter=";")
        w.writerow(["element_id", "korridor_pid", "korridor", "code",
                    "dn_mm", "laenge_km", "geometrie", "confidence"])
        w.writerows(log)
    print(f"{ver}: {n_new[0]} new elements, stitch near/same-pid/open = "
          f"{st_cnt[0]}/{st_cnt[1]}/{st_cnt[2]}, integrity "
          f"{'ok' if not problems else problems} -> {vdir}")

if __name__ == "__main__":
    import sys
    if "overlay" in sys.argv:
        overlay(force="force" in sys.argv)
    elif "emit" in sys.argv:
        emit()
    elif "insert" in sys.argv:
        insert()
    else:
        build(force="force" in sys.argv)
