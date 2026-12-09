import collections
import csv
import heapq
import json
import os
import re
import sqlite3

from . import config as C
from .geo import Grid, clusters, km_between

ALIAS_RE = re.compile(r"\b([A-Z]{2})[-_](\d{2,5})\b")


def _con():
    return sqlite3.connect(C.JOINS_DB)


def _reg_texts():
    reg = sqlite3.connect(C.REGISTRY_DB)
    return reg, reg.execute(
        "select rel_path, sha256, tier from files where has_text=1")


def find_source(reg, *substrings):
    row = reg.execute(
        "select rel_path, sha256 from files where has_text=1 and lower(rel_path) like ?",
        ("%" + substrings[0].lower() + "%",)).fetchone()
    return row


# ---------------- J-01 / J-02: H2 alias families ----------------

def j01_j02(con, topo_con):
    rows = topo_con.execute(
        "select id, alias, name, mid_lon, mid_lat, country from elements "
        "where topology='H2' and alias != ''").fetchall()
    fam = {}
    for eid, alias, name, lon, lat, cc in rows:
        m = ALIAS_RE.search(alias) or ALIAS_RE.search(name)
        if m:
            pid = f"{m.group(1)}_{m.group(2)}"
            fam.setdefault(pid, []).append((eid, lon, lat))
    for pid, members in fam.items():
        pts = [(e, lo, la) for e, lo, la in members if lo is not None]
        if not pts:
            continue
        cl = clusters(pts, C.J02_EPS_KM)
        groups = {}
        for e, g in cl.items():
            groups.setdefault(g, []).append(e)
        ccs = {r[0] for r in topo_con.execute(
            "select distinct country from elements where id in (%s)" %
            ",".join("?" * len(members)), [e for e, _, _ in pts]) if r[0]}
        spread = 0.0
        if len(groups) > 1:
            spread = max(km_between(a[1], a[2], b[1], b[2])
                         for a in pts for b in pts) / 2
        eids = sorted(e for e, _, _ in pts)
        con.execute("insert or replace into j01 values(?,?,?,?,?,?)",
                    (pid, eids[0], json.dumps(eids),
                     len(groups), json.dumps(sorted(ccs)), round(spread, 1)))
    print(f"J-01/02: {len(fam)} alias families, "
          f"{sum(1 for g in fam.values())} rows")


# ---------------- J-03: TYNDP ----------------

def j03(con, topo_con, reg):
    tdir = C.SOURCES / "TYNDP_2024_Annex_A_-_List_of_projects"
    if not tdir.exists():
        print("J-03: TYNDP dir missing")
        return
    codes = {}
    for fn in os.listdir(tdir):
        if not fn.endswith(".csv"):
            continue
        with open(tdir / fn, newline="", encoding="utf-8-sig", errors="replace") as f:
            lines = f.read().splitlines()
        if len(lines) < 3:
            continue
        rdr = csv.DictReader(lines[1:])
        for r in rdr:
            code = None
            for k in r:
                if k and re.search(r"code", k, re.I) and r[k] and \
                        re.match(r"^[A-Z0-9]{2,3}-[A-Z]-\d{3}$", str(r[k]).strip()):
                    code = str(r[k]).strip()
                    break
            if not code:
                continue
            name = next((r[k] for k in r if k and re.search(r"name|project", k, re.I) and r[k]), "")
            codes[code] = (name, fn)
    con.executemany("insert or replace into tyndp values(?,?,?)",
                    [(k, v[0], v[1]) for k, v in codes.items()])
    n_match = 0
    for topo in ("H2", "CH4"):
        for eid, alias, name in topo_con.execute(
                "select id, alias, name from elements where topology=?", (topo,)):
            for m in re.finditer(r"\b([A-Z0-9]{2,3}-[A-Z]-\d{3})\b", (alias or "") + " " + (name or "")):
                if m.group(1) in codes:
                    con.execute("insert or replace into j03 values(?,?,?)",
                                (f"{topo}:{eid}", m.group(1), "code_join"))
                    n_match += 1
    print(f"J-03: {len(codes)} TYNDP codes, {n_match} direct code joins")


# ---------------- J-05 / J-06: UGS & LNG vs IGGIELGN ----------------

def _text_features(p):
    feats = []
    cur_loc, body = None, []
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith("@@LOC "):
            if cur_loc:
                feats.append((cur_loc, "\n".join(body)))
            cur_loc, body = line[6:], []
        else:
            body.append(line)
    if cur_loc:
        feats.append((cur_loc, "\n".join(body)))
    return feats


def _ref_features(reg, like, exclude=()):
    out = []
    for rel, sha in reg.execute(
            "select rel_path, sha256 from files where lower(rel_path) like ? and has_text=1",
            (like.lower(),)):
        if any(x in rel.lower() for x in exclude):
            continue
        p = C.TEXT / (sha + ".md")
        if not p.exists():
            continue
        for loc, body in _text_features(p):
            m = re.search(r"centroid=\(([-\d.]+),([-\d.]+)\)", body)
            nm = re.search(r"name=([^\n]*)", body)
            cc = re.search(r"country=([A-Z]{2})", body)
            if not nm or nm.group(1).strip() in ("", "None"):
                continue
            out.append((f"{rel}#{loc.split(':')[-1]}", nm.group(1).strip(),
                        cc.group(1) if cc else None,
                        (float(m.group(1)), float(m.group(2))) if m else None))
    return out


def _nn_join(con, kind, topo_con, cand, refs):
    g = Grid(cell_km=10)
    for fid, name, cc, xy in refs:
        if xy:
            g.add(xy[0], xy[1], (fid, name, cc))
    n = 0
    for oid, name, cc, lon, lat in cand:
        if lon is None:
            continue
        d, hit = g.near(lon, lat, C.J05_MATCH_KM if kind == "ugs" else C.J07_MATCH_KM)
        if hit:
            ns = __import__("difflib").SequenceMatcher(None, name.lower(), hit[1].lower()).ratio()
            con.execute("insert or replace into infra_join values(?,?,?,?,?,?)",
                        (kind, oid, hit[0], hit[1], round(d, 1), round(ns, 2)))
            n += 1
    print(f"{kind}: {n}/{len(cand)} candidates matched")


def _ctx_candidates(topo_con, types):
    q = ",".join("?" * len(types))
    return [(f"CH4:{nid}", name, cc, lon, lat) for nid, name, cc, lon, lat in
            topo_con.execute(
                f"select n.id, n.name, n.country, n.lon, n.lat from nodes n "
                f"join node_ctx x on x.topology=n.topology and x.name=n.name "
                f"where n.topology='CH4' and json_extract(x.raw,'$.type') in ({q})",
                list(types))]


def j05_j06_j07(con, topo_con, reg):
    ugs = _ref_features(reg, "%storages.geojson") + _ref_features(reg, "%speicher.geojson")
    lng = _ref_features(reg, "%lngs.geojson") + _ref_features(reg, "%lng%.geojson")
    comp = _ref_features(reg, "%compressors.geojson") + _ref_features(reg, "%verdichter%.geojson")
    print(f"refs: {len(ugs)} storages, {len(lng)} lng, {len(comp)} compressors")
    _nn_join(con, "ugs", topo_con, _ctx_candidates(topo_con, ["UGS"]), ugs)
    _nn_join(con, "lng", topo_con, _ctx_candidates(topo_con, ["LNG"]), lng)
    cand = [(f"{topo}:{eid}", name or str(eid), cc, lon, lat)
            for topo, eid, name, cc, lon, lat in topo_con.execute(
                "select topology, id, name, country, mid_lon, mid_lat from elements "
                "where type='compressor station'")]
    _nn_join(con, "cs", topo_con, cand, comp)


# ---------------- J-08 v2: route overlay vs catalog feats ----------------

def _pipe_grid(con, fuel_cond):
    g = Grid(cell_km=C.J08_BUFFER_KM)
    for fid, lon, lat in con.execute(
            f"select p.feat, p.lon, p.lat from feat_pts p join feats f on f.id=p.feat "
            f"where f.kind='pipe' and ({fuel_cond}) and p.lon is not null"):
        g.add(lon, lat, fid)
    return g


def _near_files(g, fmeta, lon, lat, max_km, topk=3):
    r = int(max_km / 111.0 / g.cell) + 1
    cx, cy = int(lon / g.cell), int(lat / g.cell)
    best = {}
    for i in range(cx - r, cx + r + 1):
        for j in range(cy - r, cy + r + 1):
            for (x, y, fid) in g.cells.get((i, j), ()):
                d = km_between(lon, lat, x, y)
                if d <= max_km and (fid not in best or d < best[fid]):
                    best[fid] = d
    byfile = {}
    for fid, d in best.items():
        m = fmeta.get(fid)
        if m and (m[0] not in byfile or d < byfile[m[0]][0]):
            byfile[m[0]] = (d, fid, m)
    return sorted(byfile.values(), key=lambda t: t[0])[:topk]


# ENTSOG publishes a curated hydrogen project map; its corridor lines are a
# second, independent look at where a pipe is supposed to run
H2IM_PSRC = ("ENTSOG Hydrogen Infrastructure Map "
             "https://www.h2inframap.eu [B]")
H2IM_REL = "h2inframap.eu/2025Q4"   # one register entry, not one per project
H2IM_LAYERS = ("transmission", "high_pressure_distribution")


def _h2im_parts(geom):
    """coordinate lists of a (Multi)LineString."""
    if not geom:
        return []
    if geom["type"] == "LineString":
        return [geom["coordinates"]]
    if geom["type"] == "MultiLineString":
        return geom["coordinates"]
    return []


def _h2im_grid(step=2.0):
    """Grid over the h2inframap.eu corridors, carrying the project name;
    None when the service data has not been fetched."""
    d = C.SOURCES / "h2inframap"
    g = Grid(cell_km=C.J08_CORR_KM)
    for lay in H2IM_LAYERS:
        p = d / f"{lay}.geojson"
        if not p.exists():
            continue
        for f in json.loads(p.read_text(encoding="utf-8")).get("features", []):
            pr = f.get("properties") or {}
            nm = (pr.get("Project_Na") or "").strip() or lay
            for part in _h2im_parts(f.get("geometry")):
                for a, b in zip(part, part[1:]):
                    k = max(1, int(km_between(a[0], a[1], b[0], b[1]) / step + 0.999))
                    for i in range(k):
                        t = i / k
                        g.add(a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]),
                              nm)
    return g if g.cells else None


def _h2im_corroborate(con, topo_con, g, radius=None):
    """H2 pipes that no catalog line covers but that lie on a corridor of that
    map (so the map adds evidence, it does not repeat it)."""
    radius = radius if radius is not None else C.J08_CORR_KM
    have = {int(obj.split(":")[1]) for (obj,) in con.execute(
        "select obj from route_match where obj like 'H2:%'")}
    have |= {int(obj.split(":")[1]) for (obj,) in con.execute(
        "select obj from h2_gas_match")}
    con.execute("create table if not exists h2_im_match(obj text primary key, "
                "project text, dist_km real)")
    con.execute("delete from h2_im_match")
    n = tot = 0
    for eid, lon, lat in topo_con.execute(
            "select id, mid_lon, mid_lat from elements where topology='H2' "
            "and type='pipe' and mid_lon is not null"):
        if eid in have:
            continue
        tot += 1
        dist, nm = g.near(lon, lat, radius)
        if nm:
            n += 1
            con.execute("insert or replace into h2_im_match values(?,?,?)",
                        (f"H2:{eid}", nm, round(dist, 2)))
    print(f"J-08 H2 map corroboration: +{n}/{tot} still-open pipes within "
          f"{radius} km of an h2inframap.eu corridor")


# a name printed on a corridor line says "this line runs through project X",
# not "this pipe belongs to project X" - so it is a tier B attribution and
# offshore corridors must not name onshore pipes
H2IM_OFFSHORE = ("offshore",)


def _h2im_attribute(con, topo_con, g, radius=None):
    """Project names of the ENTSOG map onto every H2 pipe lying on that
    corridor.  Unlike the corroboration row this looks at all pipes: one that
    a catalog line already covers can still sit on a published hydrogen
    project, and it is the project name, not the corroboration, that the map
    is asked to show."""
    radius = radius if radius is not None else C.H2IM_NAME_KM
    con.execute("create table if not exists h2_im_proj(obj text primary key, "
                "project text, dist_km real, score real)")
    con.execute("delete from h2_im_proj")
    n = tot = 0
    for eid, lon, lat in topo_con.execute(
            "select id, mid_lon, mid_lat from elements where topology='H2' "
            "and type='pipe' and mid_lon is not null"):
        tot += 1
        dist, nm = g.near(lon, lat, radius)
        if not nm or nm in H2IM_LAYERS or \
                any(t in nm.lower() for t in H2IM_OFFSHORE):
            continue
        n += 1
        con.execute("insert or replace into h2_im_proj values(?,?,?,?)",
                    (f"H2:{eid}", nm, round(dist, 2),
                     round(1 - dist / float(radius), 3)))
    print(f"J-08 H2 map attribution: {n}/{tot} pipes named by an "
          f"h2inframap.eu corridor within {radius} km (tier B)")


def _shortest(cadj, src):
    """Dijkstra over the unnamed network: distance to each node and the pipe it
    came in on, so a route can be walked back."""
    dist, prev, inf = {src: 0.0}, {}, float("inf")
    pq = [(0.0, src)]
    while pq:
        d, nd = heapq.heappop(pq)
        if d > dist.get(nd, inf):
            continue
        for km, e, other in cadj[nd]:
            nd2 = d + km
            if nd2 < dist.get(other, inf):
                dist[other] = nd2
                prev[other] = (nd, e)
                heapq.heappush(pq, (nd2, other))
    return dist, prev


def _proj_continuation(con, topo_con):
    """Bridge the gaps that a named corridor crosses.

    A project drawn as several pipes only reads as one line when every pipe of
    it carries the name, and in Finland or Sweden the unnamed stretches between
    two named sections of the same project run over many pipes.  So: for each
    project mark the nodes its named pipes touch, then fill the unnamed pipes on
    the route between two of those sections, however long the route is.

    The route is the *shortest path* between two sections that are neighbours -
    a pair counts only when no third section lies closer to both (a relative
    neighbourhood test).  Filling every pipe that merely connects two sections
    would have dragged 637 km of the Polish gas grid in to bridge a 318 km gap,
    because there the network is a mesh and one project touches 45 nodes; the
    neighbour test keeps a thin corridor and drops the web.  A shortest route
    never enters a dead end, so a branch that leads nowhere is not named, and
    where two projects could both claim a pipe the shorter bridge wins.

    What is left is the junction rule: a single pipe whose ends name *different*
    projects keeps both names, because there it really is where they meet.

    All of this is inference from the network, not a source: it goes in its own
    table, cites no dataset, and the map tooltip says where the name came
    from."""
    named = {}
    for eid, nm in con.execute(
            "select p.elem_id, m.name from h2_patch p join h2_corr_meta m "
            "using (pid) where p.score >= 0.6 order by p.score desc"):
        named.setdefault(str(eid), nm)
    for obj, nm in con.execute(
            "select obj, project from h2_match order by score desc"):
        named.setdefault(str(obj).split(":", 1)[1], nm)
    for obj, nm in con.execute("select obj, project from h2_im_proj"):
        named.setdefault(str(obj).split(":", 1)[1], nm)

    pipes, at = {}, collections.defaultdict(list)
    for eid, nm, a, b, km in topo_con.execute(
            "select id, name, a_node, b_node, length_km from elements "
            "where topology='H2' and type='pipe'"):
        eid = str(eid)
        pipes[eid] = (nm or "", str(a), str(b), km or 0.0)
        at[str(a)].append(eid)
        at[str(b)].append(eid)
    open_p = {e for e, (nm, _, _, _) in pipes.items()
              if e not in named and not nm.startswith(C.INSERTED_PREFIX)}

    # the unnamed network, split into components once: a project can only bridge
    # inside one of them, and only where it touches two nodes of it
    adj = collections.defaultdict(set)
    for e in open_p:
        _, a, b, _ = pipes[e]
        adj[a].add(e)
        adj[b].add(e)
    comp_of, node_comp, comps = {}, {}, []
    for e in sorted(open_p):
        if e in comp_of:
            continue
        idx, stack = len(comps), [e]
        comps.append(set())
        while stack:
            cur = stack.pop()
            comp_of[cur] = idx
            comps[idx].add(cur)
            _, a, b, _ = pipes[cur]
            for nd in (a, b):
                node_comp[nd] = idx
                for nxt in adj[nd]:
                    if nxt not in comp_of:
                        comp_of[nxt] = idx      # reserve, avoids re-pushing
                        stack.append(nxt)

    touch = collections.defaultdict(set)
    for eid, nm in named.items():
        p = pipes.get(eid)
        if p and nm:
            touch[nm].update((p[1], p[2]))

    routes, cache, cadj = {}, {}, {}

    def graph(idx):
        """The unnamed component as a weighted graph, built once per component:
        the shortest route between two sections never enters a dead end, so no
        pruning is needed and every project can share the distances."""
        g = cadj.get(idx)
        if g is None:
            g = collections.defaultdict(list)
            for e in comps[idx]:
                _, a, b, km = pipes[e]
                g[a].append((km, e, b))
                g[b].append((km, e, a))
            cadj[idx] = g
        return g

    for proj, nodes in touch.items():
        hits = collections.Counter(node_comp[n] for n in nodes if n in node_comp)
        for idx, hits_n in hits.items():
            if hits_n < 2:
                continue
            g = graph(idx)
            term = [t for t in sorted(nodes) if t in g]
            if len(term) < 2:
                continue
            for t in term:
                if (idx, t) not in cache:
                    cache[(idx, t)] = _shortest(g, t)
            dist = {t: cache[(idx, t)][0] for t in term}
            pairs = []
            for i, u in enumerate(term):
                for v in term[i + 1:]:
                    d = dist[u].get(v)
                    if d is None or d <= 0:
                        continue
                    if any(max(dist[u][w], dist[v][w]) < d
                           for w in term if w not in (u, v)
                           and w in dist[u] and w in dist[v]):
                        continue         # a third section is nearer: not a gap
                    pairs.append((d, u, v))
            for d, u, v in sorted(pairs):        # shortest bridges first
                # prev points from any node back to the root u, so walk from v
                path, nd, back = [], v, cache[(idx, u)][1]
                while nd != u and nd in back:
                    prev_nd, e = back[nd]
                    path.append(e)
                    nd = prev_nd
                if nd != u:                      # no complete route - skip
                    continue
                for e in path:
                    cur = routes.get(e)
                    if cur is None or d < cur[2]:
                        routes[e] = (proj, len(path), d)

    con.execute("create table if not exists h2_proj_cont(obj text primary key,"
                " project text, also text, score real, note text)")
    con.execute("delete from h2_proj_cont")
    n = bridged = widest = 0
    for eid, (nm, a, b, _km) in pipes.items():
        if eid in named or nm.startswith(C.INSERTED_PREFIX):
            continue
        if eid in routes:
            proj, k, gap = routes[eid]
            n += 1
            bridged += 1
            widest = max(widest, gap)
            con.execute("insert or replace into h2_proj_cont values(?,?,?,?,?)",
                        (f"H2:{eid}", proj, "", 1.0,
                         f"gap of {k} unnamed pipe{'s' if k > 1 else ''} "
                         f"({gap:.0f} km) between two {proj} sections"[:220]))
            continue
        ends = [{named[o] for o in at[end] if o != eid and o in named}
                for end in (a, b)]
        if not all(ends):
            continue
        both = ends[0] & ends[1]
        cnt = collections.Counter()
        for s in ends:
            cnt.update(s)
        pool = both or (ends[0] | ends[1])
        proj = sorted(pool, key=lambda p: (-cnt[p], p))[0]
        rest = "; ".join(sorted(p for p in ends[0] | ends[1] if p != proj))
        n += 1
        con.execute("insert or replace into h2_proj_cont values(?,?,?,?,?)",
                    (f"H2:{eid}", proj, rest, 0.6 if not both else 1.0,
                     f"between {' / '.join(sorted(ends[0]))} and "
                     f"{' / '.join(sorted(ends[1]))}"[:220]))
    print(f"J-08 H2 project continuation: {n} pipes named through unnamed "
          f"gaps ({bridged} bridged same-project routes, widest "
          f"{widest:.0f} km, {n - bridged} at a junction of two projects)")


def j08(con, topo_con):
    grids = {"gas": _pipe_grid(con, "f.fuel is null or f.fuel='gas'"),
             "h2": _pipe_grid(con, "f.fuel='h2'")}
    fmeta = {r[0]: r[1:] for r in con.execute(
        "select id, rel, locator, fid, tier, prov, dn_mm, pressure_bar, name "
        "from feats")}
    con.execute("delete from route_feats")
    con.execute("delete from route_match")
    unmatched = []
    for topo, pool in (("CH4", "gas"), ("H2", "h2")):
        n = tot = 0
        for eid, lon, lat in topo_con.execute(
                "select id, mid_lon, mid_lat from elements where topology=? "
                "and type='pipe' and mid_lon is not null", (topo,)):
            tot += 1
            hits = _near_files(grids[pool], fmeta, lon, lat, C.J08_BUFFER_KM)
            if not hits:
                if topo == "H2":
                    unmatched.append((eid, lon, lat))
                continue
            n += 1
            con.execute("insert or replace into route_match values(?,?,?)",
                        (f"{topo}:{eid}", hits[0][2][0], round(hits[0][0], 2)))
            for d, fid, (rel, loc, rf, tier, prov, dn, pr, name) in hits:
                con.execute("insert or replace into route_feats values(?,?,?,?,?,?,?,?)",
                            (f"{topo}:{eid}", rel, rf, loc, round(d, 2), tier, prov,
                             json.dumps({"dn_mm": dn, "pressure_bar": pr,
                                         "name": name}, ensure_ascii=False)))
        print(f"J-08 {topo}: {n}/{tot} pipes within {C.J08_BUFFER_KM} km of a "
              f"catalog line")
    con.execute("create table if not exists h2_gas_match(obj text primary key, "
                "ref_file text, dist_km real)")
    con.execute("delete from h2_gas_match")
    n = 0
    for eid, lon, lat in unmatched:
        hits = _near_files(grids["gas"], fmeta, lon, lat, C.J08_CORR_KM)
        if hits:
            n += 1
            con.execute("insert or replace into h2_gas_match values(?,?,?)",
                        (f"H2:{eid}", hits[0][2][0], round(hits[0][0], 2)))
    print(f"J-08 H2 corridor corroboration: +{n}/{len(unmatched) + n} via gas "
          f"lines within {C.J08_CORR_KM} km")
    g_im = _h2im_grid()
    if g_im:
        _h2im_corroborate(con, topo_con, g_im)
        _h2im_attribute(con, topo_con, g_im)
    for topo in ("CH4", "H2"):
        _continuation(con, topo_con, grids["gas"], fmeta, topo)
    _proj_continuation(con, topo_con)


def _continuation(con, topo_con, gas, fmeta, topo, radius=None, cap=10.0):
    """Extend documented stretches over green gaps: a pipe counts as
    continuation when its body or an endpoint lies within radius km of a
    documented line, or when it belongs to a gap whose entry and exit gates
    are documented or corridor-attributed (purple) pipes and every pipe stays
    within cap km (body) of a documented line."""
    from collections import defaultdict
    radius = radius if radius is not None else C.J08_CORR_KM
    nxy = {nid: (lon, lat) for nid, lon, lat in topo_con.execute(
        "select id, lon, lat from nodes where topology=?", (topo,))}
    pipes, adj = {}, defaultdict(list)
    for eid, a, b, lon, lat in topo_con.execute(
            "select id, a_node, b_node, mid_lon, mid_lat from elements "
            "where topology=? and type='pipe'", (topo,)):
        pipes[eid] = (a, b, lon, lat)
        adj[a].append(eid)
        adj[b].append(eid)
    refs = {}
    for obj, ref, dist in con.execute(
            "select obj, ref_file, dist_km from route_match "
            "where obj like ?", (f"{topo}:%",)):
        refs[int(obj.split(":")[1])] = (ref, dist)
    if topo == "H2":
        for obj, ref, dist in con.execute(
                "select obj, ref_file, dist_km from h2_gas_match"):
            refs.setdefault(int(obj.split(":")[1]), (ref, dist))
        try:
            rows = con.execute("select obj, project, dist_km from "
                               "h2_im_match").fetchall()
        except sqlite3.OperationalError:
            rows = []
        for obj, proj, dist in rows:
            refs.setdefault(int(obj.split(":")[1]), (H2IM_REL, dist))
    # corridor-attributed (purple) pipes count as entry/exit gates for
    # sandwich continuation, but not as green seeds themselves
    purple = set()
    if topo == "H2":
        for (eid,) in con.execute(
                "select distinct elem_id from h2_patch where score >= 0.6"):
            try:
                purple.add(int(eid))
            except (TypeError, ValueError):
                pass
    con.execute("create table if not exists pipe_continuation(topology text, "
                "obj text primary key, ref_file text, dist_km real, "
                "method text)")
    con.execute("delete from pipe_continuation where topology=?", (topo,))
    n_ep = n_sw = 0
    for eid, (a, b, lon, lat) in pipes.items():
        if eid in refs:
            continue
        best = None
        for nid in (a, b):
            xy = nxy.get(nid)
            if not xy:
                continue
            hits = _near_files(gas, fmeta, xy[0], xy[1], radius)
            if hits and (best is None or hits[0][0] < best[0]):
                best = (hits[0][0], hits[0][2][0])
        if best:
            n_ep += 1
            refs[eid] = (best[1], best[0])
            con.execute("insert or replace into pipe_continuation values("
                        "?,?,?,?,?)", (topo, f"{topo}:{eid}", best[1],
                                       round(best[0], 2), "endpoint"))
    comp = {}
    for eid in pipes:
        if eid in refs or eid in purple or eid in comp:
            continue
        stack, cur = [eid], []
        comp[eid] = len(comp)
        while stack:
            e = stack.pop()
            cur.append(e)
            for n in adj[pipes[e][0]] + adj[pipes[e][1]]:
                if n not in refs and n not in purple and n not in comp:
                    comp[n] = comp[eid]
                    stack.append(n)
        gates = {}
        for e in cur:
            for n in adj[pipes[e][0]] + adj[pipes[e][1]]:
                if (n in refs or n in purple) and n not in cur:
                    gates[n] = (pipes[e][0] if n in adj[pipes[e][1]]
                                or n not in adj[pipes[e][0]] else pipes[e][1])
        if len(gates) < 2 or len({n for n in gates}) < 2:
            continue
        ok, dists, files = True, [], []
        for e in cur:
            a, b, lon, lat = pipes[e]
            ds = []
            for xy in (nxy.get(a), nxy.get(b), (lon, lat)):
                if not xy or xy[0] is None:
                    continue
                hits = _near_files(gas, fmeta, xy[0], xy[1], cap)
                if hits:
                    ds.append((hits[0][0], hits[0][2][0]))
            if not ds:
                ok = False
                break
            d, rf = min(ds)
            dists.append(d)
            files.append(rf)
        if not ok:
            continue
        ref = next((refs[n][0] for n in gates if n in refs), files[0])
        for e, d in zip(cur, dists):
            n_sw += 1
            refs[e] = (ref, d)
            con.execute("insert or replace into pipe_continuation values("
                        "?,?,?,?,?)", (topo, f"{topo}:{e}", ref, round(d, 2),
                                       "sandwich"))
    print(f"J-08 {topo} continuation: +{n_ep} endpoint, +{n_sw} sandwich")


# ---------------- J-05/06/07 v2: point objects vs catalog feats ----------------

def infra_feats_join(con, topo_con):
    con.execute("delete from infra_feats")
    pools = {
        "ugs": (_ctx_candidates(topo_con, ["UGS"]), C.J05_MATCH_KM),
        "lng": (_ctx_candidates(topo_con, ["LNG"]), C.J07_MATCH_KM),
        "cs": ([(f"{topo}:{eid}", name or str(eid), cc, lon, lat)
                for topo, eid, name, cc, lon, lat in topo_con.execute(
                    "select topology, id, name, country, mid_lon, mid_lat from "
                    "elements where type='compressor station'")], C.J05_MATCH_KM),
        "tpp": (_ctx_candidates(topo_con, ["TPP"]), C.J05_MATCH_KM),
        "ic": (_ctx_candidates(topo_con, ["IC"]), C.J05_MATCH_KM),
    }
    import difflib
    for kind, (cand, km) in pools.items():
        g = Grid(cell_km=5)
        fmeta = {}
        for fid, lon, lat, name, rel, loc, fid_, tier, attrs in con.execute(
                "select id, lon, lat, name, rel, locator, fid, tier, attrs from feats "
                "where kind=? and lon is not null", (kind,)):
            g.add(lon, lat, fid)
            fmeta[fid] = (name, rel, loc, fid_, tier, attrs)
        n = 0
        for oid, name, cc, lon, lat in cand:
            if lon is None:
                continue
            d, hit = g.near(lon, lat, km)
            if not hit:
                continue
            ref_name, rel, loc, ref_id, tier, attrs = fmeta[hit]
            ns = difflib.SequenceMatcher(None, (name or "").lower(),
                                         (ref_name or "").lower()).ratio()
            if ns < 0.4 and d > 2:
                continue
            con.execute("insert or replace into infra_feats values("
                        "?,?,?,?,?,?,?,?,?,?,?)",
                        (kind, oid, rel, loc, ref_id, ref_name, round(d, 2),
                         round(ns, 2), tier, attrs, None))
            n += 1
        print(f"infra_feats {kind}: {n}/{len(cand)} candidates matched")


# ---------------- J-15: H2 topology <-> TYNDP sections bridge ----------------

def _norm_city(s):
    import unicodedata
    s = unicodedata.normalize("NFKD", str(s or ""))
    s = s.encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z ]", " ", s).strip()


def j15(con, topo_con, reg):
    import difflib
    secs = {}
    for code, proj, sec, dn, pr, pw, yr, nr, mat, rel, loc in con.execute(
            "select code, project, section, dn_mm, pressure_bar, power_mw, year,"
            " new_rep, maturity, rel, locator from tyndp_sec where kind='H2T' "
            "and section is not null"):
        toks = [_norm_city(p) for p in re.split(r"\s+[-–—]\s+", sec) if p.strip()]
        if len(toks) >= 2:
            secs[(code, sec)] = (proj, dn, pr, pw, yr, nr, mat, rel, loc, toks[:2])
    tier = reg.execute("select tier from files where rel_path like '%TYNDP%H2T%'").fetchone()
    tier = tier[0] if tier else 3

    # GEM / Paula H2 line features with city endpoints -> best TYNDP section
    feat_sec, feat_pts = {}, {}
    for fid, name, attrs in con.execute(
            "select id, name, attrs from feats where kind='pipe' and fuel='h2'"):
        a = json.loads(attrs or "{}")
        cities = {_norm_city(a.get("startlocation")), _norm_city(a.get("endlocation"))}
        cities.discard("")
        if not cities:
            continue
        for key, (proj, dn, pr, pw, yr, nr, mat, rel, loc, toks) in secs.items():
            ends = sum(1 for t in toks if t in cities)
            if ends == 0:
                continue
            sim = difflib.SequenceMatcher(None, (proj or "").lower(),
                                          (name or "").lower()).ratio()
            score = ends + (0.5 if sim > 0.5 else 0)
            if score >= 2 or (score >= 1 and sim > 0.5):
                if fid not in feat_sec or score > feat_sec[fid][1]:
                    feat_sec[fid] = (key, score)
    for fid, lon, lat in con.execute(
            "select feat, lon, lat from feat_pts where feat in (%s)"
            % ",".join("?" * len(feat_sec)), list(feat_sec)) if feat_sec else ():
        feat_pts.setdefault(fid, []).append((lon, lat))

    # Spanish H2 segments (tier 5 / unregistered: geometry+status only, never cited)
    sp = []
    sp_rel = next((r[0] for r in reg.execute(
        "select rel_path from files where lower(rel_path) like '%spanish_h2_pipes%'")),
        "h2inframap/spanish_h2_pipes.csv")
    if (C.SOURCES / sp_rel).exists():
        from .catalog import _table_rows
        rows = list(_table_rows(sp_rel))
        hdr = [str(c).strip().lstrip("\ufeff").lower() for c in rows[0][1]]
        for loc, cells in rows[1:]:
            d = {hdr[j]: cells[j] for j in range(min(len(hdr), len(cells)))}
            seg = d.get("segment", "")
            toks = [_norm_city(p) for p in re.split(r"\s+[-–—]\s+", seg) if p.strip()]
            try:
                pts = [(float(d["start_lon"]), float(d["start_lat"])),
                       (float(d["end_lon"]), float(d["end_lat"]))]
            except (KeyError, ValueError):
                continue
            sp.append((seg, toks, pts, d.get("status", ""), loc, sp_rel))

    g = Grid(cell_km=5)
    for fid, pts in feat_pts.items():
        for x, y in pts:
            g.add(x, y, ("f", fid))
    for i, (seg, toks, pts, st, loc, rel) in enumerate(sp):
        for x, y in pts:
            g.add(x, y, ("s", i))

    con.execute("delete from h2_match")
    n_bridge = n_code = 0
    for eid, lon, lat in topo_con.execute(
            "select id, mid_lon, mid_lat from elements where topology='H2' "
            "and type='pipe' and mid_lon is not null"):
        obj = f"H2:{eid}"
        d, hit = g.near(lon, lat, 5)
        if hit:
            if hit[0] == "f":
                (code, sec), score = feat_sec[hit[1]]
                proj, dn, pr, pw, yr, nr, mat, rel, loc, _ = secs[(code, sec)]
                con.execute("insert or replace into h2_match values("
                            + ",".join("?" * 13) + ")",
                            (obj, code, sec, proj, dn, pr, pw, yr, nr, mat,
                             round(score, 2), "gem_bridge", rel))
                n_bridge += 1
            else:
                seg, toks, pts, st, loc, rel = sp[hit[1]]
                code = ""
                for key, v in secs.items():
                    if any(t in v[9] for t in toks):
                        code = key[0]
                        break
                nr = ("Repurposed" if re.search(r"adapt|repurpos|konvert", st, re.I)
                      else "New" if re.search(r"nuev|new|plan", st, re.I) else st)
                con.execute("insert or replace into h2_match values("
                            + ",".join("?" * 13) + ")",
                            (obj, code, seg, None, None, None, None, None, nr,
                             None, round(2.5 - d / 10, 2), "spanish_map", rel))
                n_bridge += 1
    for obj, code in con.execute("select obj, code from j03"):
        if obj.startswith("H2:") and con.execute(
                "select 1 from tyndp_sec where code=? and kind='H2T'", (code,)).fetchone():
            r = con.execute("select section, project, dn_mm, pressure_bar, power_mw,"
                            " year, new_rep, maturity, rel from tyndp_sec where code=?",
                            (code,)).fetchone()
            con.execute("insert or replace into h2_match values("
                        + ",".join("?" * 13) + ")",
                        (obj, code, r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7],
                         3.0, "code_join", r[8]))
            n_code += 1
    print(f"J-15: {n_bridge} bridge + {n_code} code-join h2_match rows "
          f"({len(secs)} sections, {len(feat_sec)} linked ref feats, tier {tier})")


# ---------------- J-10 / J-11 / J-12 / J-14 ----------------

def j10(con, topo_con):
    n = 0
    for topo, eid, name, alias in topo_con.execute(
            "select topology, id, name, alias from elements where type in "
            "('control valve','valve')"):
        if re.search(r"(IC|INTERCONNECT|GRENZ|BOUNDARY|XPT|TPL)", (name or "") + (alias or ""), re.I):
            con.execute("insert or replace into ic_flags values(?,?,?)",
                        (topo, f"element:{eid}", name))
            n += 1
    for nid, name in topo_con.execute(
            "select n.id, n.name from nodes n join node_ctx x "
            "on x.topology=n.topology and x.name=n.name "
            "where n.topology='CH4' and json_extract(x.raw,'$.type')='IC'"):
        con.execute("insert or replace into ic_flags values(?,?,?)", ("CH4", f"node:{nid}", name))
        n += 1
    print(f"J-10: {n} interconnector candidates")


def j11(con, topo_con):
    n = 0
    for topo, nid, name, lon, lat, cc, nuts in topo_con.execute(
            "select topology,id,name,lon,lat,country,nuts3 from nodes"):
        if lon is None:
            con.execute("insert or replace into qc_flags values(?,?,?,?)",
                        (topo, nid, "no_coords", name))
            n += 1
        elif cc is None:
            con.execute("insert or replace into qc_flags values(?,?,?,?)",
                        (topo, nid, "outside_nuts0", f"{lon:.3f},{lat:.3f}"))
            n += 1
    for topo, eid, a, b in topo_con.execute(
            "select topology,id,a_node,b_node from elements"):
        if a == b:
            con.execute("insert or replace into qc_flags values(?,?,?,?)",
                        (topo, eid, "self_loop", ""))
            n += 1
    print(f"J-11: {n} QC flags")


def j12(con, topo_con):
    g = Grid(cell_km=C.J12_BUFFER_KM)
    for lon, lat, eid in topo_con.execute(
            "select mid_lon, mid_lat, id from elements where topology='CH4' "
            "and type='pipe' and mid_lon is not null"):
        g.add(lon, lat, eid)
    n = 0
    for eid, lon, lat in topo_con.execute(
            "select id, mid_lon, mid_lat from elements where topology='H2' "
            "and type='pipe' and mid_lon is not null"):
        d, hit = g.near(lon, lat, C.J12_BUFFER_KM)
        if hit is not None:
            con.execute("insert or replace into h2_corroborated values(?,?,?)",
                        (eid, hit, round(d, 2)))
            n += 1
    print(f"J-12: {n} H2 pipes corroborated by CH4 corridor")


def j14(con, topo_con):
    deg = {}
    for topo, a, b in topo_con.execute("select topology,a_node,b_node from elements"):
        for k in (a, b):
            if k is not None:
                deg[(topo, k)] = deg.get((topo, k), 0) + 1
    n_j = n_c = 0
    for (topo, nid), d in deg.items():
        if d > 2:
            con.execute("insert or replace into triage values(?,?,?)", (topo, nid, "junction"))
            n_j += 1
        elif d <= 2:
            con.execute("insert or replace into triage values(?,?,?)", (topo, nid, "stub_or_pair"))
            n_c += 1
    print(f"J-14: {n_j} junctions, {n_c} stubs")


# ---------------- coverage ----------------

def coverage(con, reg):
    cov = {}
    for rel, sha, tier in reg.execute(
            "select rel_path, sha256, tier from files where has_text=1"):
        row = reg.execute("select countries, objtypes from files where rel_path=?",
                          (rel,)).fetchone()
        for cc in json.loads(row[0]):
            for ot in json.loads(row[1]):
                key = (cc, ot)
                best, cnt = cov.get(key, (9, 0))
                cov[key] = (min(best, tier), cnt + 1)
    con.executemany("insert or replace into coverage values(?,?,?,?)",
                    [(cc, ot, t, n) for (cc, ot), (t, n) in sorted(cov.items())])
    print(f"coverage: {len(cov)} (country,objtype) cells")


def run(only=None):
    C.WORK.mkdir(parents=True, exist_ok=True)
    con = _con()
    cols = [r[1] for r in con.execute("PRAGMA table_info(route_feats)")]
    if cols and "locator" not in cols:
        con.execute("drop table route_feats")
    for t in ("create table if not exists j01(pid text primary key, rep int, members text, "
              "n_clusters int, countries text, spread_km real)",
              "create table if not exists tyndp(code text primary key, name text, file text)",
              "create table if not exists j03(obj text primary key, code text, method text)",
              "create table if not exists infra_join(kind text, obj text, ref_id text, "
              "ref_name text, dist_km real, name_score real, primary key(kind,obj,ref_id))",
              "create table if not exists route_match(obj text primary key, ref_file text, dist_km real)",
              "create table if not exists route_feats(obj text, ref_file text, ref_id text, "
              "locator text, dist_km real, tier int, prov text, attrs text, "
              "primary key(obj, ref_file))",
              "create table if not exists infra_feats(kind text, obj text, ref_file text, "
              "locator text, ref_id text, name text, dist_km real, name_score real, "
              "tier int, attrs text, prov text, primary key(kind,obj,ref_file))",
              "create table if not exists h2_match(obj text, code text, section text, "
              "project text, dn_mm real, pressure_bar real, power_mw real, year text, "
              "new_rep text, maturity text, score real, method text, rel text, "
              "primary key(obj, code, section))",
              "create table if not exists ic_flags(topology text, obj text, name text, primary key(topology,obj))",
              "create table if not exists qc_flags(topology text, id int, flag text, detail text, "
              "primary key(topology,id,flag))",
              "create table if not exists h2_corroborated(h2_id int primary key, ch4_id int, dist_km real)",
              "create table if not exists triage(topology text, id int, kind text, primary key(topology,id))",
              "create table if not exists coverage(country text, objtype text, best_tier int, "
              "n_sources int, primary key(country,objtype))"):
        con.execute(t)
    topo_con = sqlite3.connect(C.TOPOLOGY_DB)
    reg, _ = _reg_texts()

    nfeats = con.execute("select count(*) from sqlite_master where name='feats'").fetchone()[0]
    if not nfeats or con.execute("select count(*) from feats").fetchone()[0] == 0:
        from . import catalog
        catalog.build()

    def want(x):
        return only in (None, "all", x)
    if want("j01"):
        j01_j02(con, topo_con)
    if want("j03"):
        j03(con, topo_con, reg)
    if want("infra"):
        j05_j06_j07(con, topo_con, reg)
        infra_feats_join(con, topo_con)
    if want("j08"):
        j08(con, topo_con)
    if want("j15"):
        j15(con, topo_con, reg)
    if want("j10"):
        j10(con, topo_con)
    if want("j11"):
        j11(con, topo_con)
    if want("j12"):
        j12(con, topo_con)
    if want("j14"):
        j14(con, topo_con)
    if want("coverage"):
        coverage(con, reg)
    con.commit()


if __name__ == "__main__":
    import sys
    only = None
    if "--only" in sys.argv:
        only = sys.argv[sys.argv.index("--only") + 1]
    run(only)
