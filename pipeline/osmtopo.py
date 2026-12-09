"""osmtopo: OSM-guided CH4 topology rebuild.

Design: research/osm_topology_rebuild_plan.md (rev. 1b).
Steps:  osm-topo lines | match | segment | fit | write | verify |
        report | viz | all
Sidecar DB: work/osm_topo.db. topology.db and EU_BASE_11.XML are never
modified; the new XML goes to work/EU_BASE_11_OSM1.XML.
"""
import csv
import gzip
import json
import math
import os
import re
import sqlite3
import time
import xml.etree.ElementTree as ET
from collections import defaultdict

import numpy as np
from pyproj import Transformer

from . import config as C

DB = C.WORK / "osm_topo.db"
OSM_GZ = C.SOURCES / "osm" / "eu_gas_pipes_2026-11-12.json.gz"
REG_SEED = C.WORK / "tso_registry_seed.json"
OUT_XML = C.WORK / "EU_BASE_11_OSM1.XML"
VIZ_OLD = C.ROOT / "map_old_topo.html"
NET_TYPES = {"valve", "control valve", "compressor station"}
CHANGELOG = C.WORK / "osm_rebuild_changelog.csv"
REPORT = C.REPORTS / "osm_rebuild_report.md"

P = dict(
    merge_tol_m=150, bear_max_deg=60,
    match_dbar_km=4, match_cov=0.8, match_theta_deg=35, dominance=0.5,
    mapped_frac=0.5, gap_r_km=15, buffer_km=5, stub_km=1, cand_r_m=26000,
    subpass_frac=0.8,
    loose_dbar_km=10, loose_buffer_km=10, loose_shift_max_km=30,
    l2_dbar_km=15, l2_buffer_km=15, l3_dbar_km=20, l3_buffer_km=20,
    l4_dbar_km=25, l4_buffer_km=25,
    snap_max_km=15, snap_far_km=8, eps_clean_m=1500, eps_flag_m=2500,
    budget_frac=0.2, seg_max_km=250, cs_max_km=15, junc_conf_km=5,
    # audit 2026-12-02: only a pipe whose own geometry already follows its
    # matched OSM line (cov at original position, buffer_km) may be bent onto
    # it with inserted vertices; weaker matches keep a straight chord
    insert_min_cov=0.5,
    tap_max_km=25, new_node_id0=9000000, new_elem_id0=9200000,
)

T35 = Transformer.from_crs("EPSG:4326", "EPSG:3035", always_xy=True)
CS_RE = re.compile(r"^CS\d+")


def norm(s):
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def con_db():
    con = sqlite3.connect(DB)
    con.execute("create table if not exists meta(k text primary key, v text)")
    con.execute("""create table if not exists ways(way_id integer primary key,
        len_km real, cls text, flagged int, name text, operator text,
        op_wd text, usage text, line_id int, pts blob)""")
    con.execute("""create table if not exists lines(line_id integer primary key,
        name text, operator text, op_wd text, len_km real, n_ways int,
        flagged_frac real, country text, pts blob)""")
    con.execute("create table if not exists line_ways(line_id int, way_id int)")
    con.execute("""create table if not exists pipe_match(pipe_id integer primary key,
        line_id int, score real, d_bar real, cov real, theta real,
        mapped real, status text, tier int)""")
    try:
        con.execute("alter table lines add column cls text")
    except sqlite3.OperationalError:
        pass
    try:
        con.execute("alter table pipe_match add column tier int")
    except sqlite3.OperationalError:
        pass
    con.execute("""create table if not exists segments(seg_id text primary key,
        line_id int, country text, len_km real, a_node int, b_node int,
        best_way int, operator text, op_conf text, status text, offtakes text)""")
    con.execute("create table if not exists seg_pipes(seg_id text, pipe_id int, seq int)")
    con.execute("create table if not exists seg_ways(seg_id text, way_id int, overlap_km real)")
    con.execute("create table if not exists seg_lines(seg_id text, line_id int)")
    con.execute("""create table if not exists node_moves(node_id integer primary key,
        old_x real, old_y real, new_x real, new_y real, kind text, flag text)""")
    con.execute("""create table if not exists inserts(pipe_id int, seq int,
        x real, y real, new_node_id int, new_elem_id int)""")
    return con


def _blob(a):
    return np.asarray(a, dtype="<f8").tobytes()


def _unblob(b):
    return np.frombuffer(b, dtype="<f8").reshape(-1, 2)


def _plen(pts):
    d = np.diff(pts, axis=0)
    return float(np.hypot(d[:, 0], d[:, 1]).sum())


def _ang(v1, v2):
    c = (v1[0] * v2[0] + v1[1] * v2[1]) / (
        math.hypot(*v1) * math.hypot(*v2) + 1e-12)
    return math.degrees(math.acos(max(-1.0, min(1.0, c))))


def _angU(v1, v2):
    a = _ang(v1, v2)
    return min(a, 180.0 - a)


class MGrid:
    def __init__(self, cell_m):
        self.c = float(cell_m)
        self.d = {}

    def add(self, x, y, v):
        self.d.setdefault((int(x // self.c), int(y // self.c)), []).append((x, y, v))

    def near(self, x, y, r):
        c = self.c
        out = []
        for i in range(int((x - r) // c), int((x + r) // c) + 1):
            for j in range(int((y - r) // c), int((y + r) // c) + 1):
                for px, py, v in self.d.get((i, j), ()):
                    if (px - x) ** 2 + (py - y) ** 2 <= r * r:
                        out.append((px, py, v))
        return out


class UF:
    def __init__(self):
        self.p = {}

    def find(self, a):
        self.p.setdefault(a, a)
        while self.p[a] != a:
            self.p[a] = self.p[self.p[a]]
            a = self.p[a]
        return a

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[rb] = ra


def _pt_seg_d(p, a, b):
    p = np.atleast_2d(p)
    ab = b - a
    L2 = float(ab @ ab) + 1e-12
    t = np.clip(((p - a) @ ab) / L2, 0, 1)
    q = a + np.outer(t, ab)
    return np.hypot(p[:, 0] - q[:, 0], p[:, 1] - q[:, 1])


def _dp(pts, eps):
    n = len(pts)
    if n <= 2:
        return list(range(n))
    keep = {0, n - 1}
    stack = [(0, n - 1)]
    while stack:
        i, j = stack.pop()
        if j <= i + 1:
            continue
        d = _pt_seg_d(pts[i + 1:j], pts[i], pts[j])
        k = int(np.argmax(d))
        if d[k] > eps:
            keep.add(i + 1 + k)
            stack.append((i, i + 1 + k))
            stack.append((i + 1 + k, j))
    return sorted(keep)


def _poly_d(pts, poly):
    best = np.full(len(pts), np.inf)
    for i in range(len(poly) - 1):
        best = np.minimum(best, _pt_seg_d(pts, poly[i], poly[i + 1]))
    return best


def _resample(pts, step_m):
    pts = np.asarray(pts, dtype=float)
    d = np.diff(pts, axis=0)
    seg = np.hypot(d[:, 0], d[:, 1])
    out = [pts[0]]
    pos = 0.0
    acc = 0.0
    for i in range(len(seg)):
        if seg[i] <= 1e-9:
            continue
        while acc + seg[i] - pos >= step_m:
            t = (pos + step_m - acc) / seg[i]
            out.append(pts[i] + t * d[i])
            pos += step_m
        pos = acc + seg[i]
        out.append(pts[i + 1])
        acc += seg[i]
    return np.array(out)


def _topo_nodes():
    topo = sqlite3.connect(C.TOPOLOGY_DB)
    pos = {r[0]: np.array(r[1:3], float) for r in topo.execute(
        "select id, x, y from nodes where topology='CH4'")}
    names = dict(topo.execute("select id, name from nodes where topology='CH4'"))
    return topo, pos, names


# ---------------------------------------------------------------- step: lines

def step_lines(con):
    t0 = time.time()
    reg = {norm(x) for x in json.load(open(REG_SEED))}
    data = json.load(gzip.open(OSM_GZ))
    ways = []
    for w in data["elements"]:
        g = w.get("geometry") or []
        if len(g) < 2:
            continue
        t = w.get("tags", {})
        xs, ys = T35.transform(np.array([p["lon"] for p in g]),
                               np.array([p["lat"] for p in g]))
        pts = np.stack([xs, ys], axis=1)
        usage = (t.get("usage") or "").strip().lower()
        op = (t.get("operator") or "").strip()
        wd = (t.get("operator:wikidata") or "").strip()
        fl = 1 if ("fixme" in t or t.get("interpolated")) else 0
        if usage in ("transmission", "transport"):
            cls = "TSO"
        elif usage in ("distribution", "household_distribution", "distibution"):
            cls = "DSO"
        elif usage in ("gathering", "facility", "industrial", "flare_header", "branch"):
            cls = "OTHER"
        elif norm(op) in reg:
            cls = "TSO"
        else:
            cls = "UNKNOWN"
        ways.append(dict(id=w["id"], pts=pts, len=_plen(pts),
                         name=(t.get("name") or "").strip(), op=op, wd=wd,
                         usage=usage, cls=cls, fl=fl))
    print("classes:", sorted({c: sum(1 for w in ways if w["cls"] == c)
                              for c in {w["cls"] for w in ways}}.items(),
                             key=lambda x: -x[1]))
    con.execute("delete from ways")
    con.executemany("insert or replace into ways(way_id,len_km,cls,flagged,name,"
                    "operator,op_wd,usage,line_id,pts) values(?,?,?,?,?,?,?,?,null,?)",
                  [(w["id"], w["len"] / 1000, w["cls"], w["fl"], w["name"],
                    w["op"], w["wd"], w["usage"], _blob(w["pts"])) for w in ways])
    con.commit()

    def ident(w):
        if w["name"]:
            return ("n", norm(w["name"]))
        if w["wd"]:
            return ("w", w["wd"])
        if norm(w["op"]) in reg:
            return ("o", norm(w["op"]))
        return ("x", w["id"])

    # junction UF on endpoints (150 m, same identity, bearing continuity)
    uf = UF()
    for w in ways:
        uf.find((w["id"], "s"))
        uf.find((w["id"], "e"))
    g = MGrid(200.0)
    for w in ways:
        for side in ("s", "e"):
            pos = w["pts"][0] if side == "s" else w["pts"][-1]
            da = (w["pts"][-1] - w["pts"][-2]) if side == "e" else \
                 (w["pts"][1] - w["pts"][0])
            da = da if side == "e" else -da
            for px, py, (side2, w2) in g.near(pos[0], pos[1], P["merge_tol_m"]):
                if w2["id"] == w["id"]:
                    continue
                db = (w2["pts"][-1] - w2["pts"][-2]) if side2 == "e" else \
                     (w2["pts"][1] - w2["pts"][0])
                db = -db if side2 == "e" else db
                if _ang(da, db) <= P["bear_max_deg"]:
                    uf.union((w["id"], side), (w2["id"], side2))
            g.add(pos[0], pos[1], (side, w))

    comps = {}
    for w in ways:
        if w["cls"] != "DSO":
            comps.setdefault(uf.find((w["id"], "s")), []).append(w)
    print(f"non-DSO components: {len(comps)}")

    trails = []
    for grp_all in comps.values():
        groups = {None: grp_all}
        for grp in groups.values():
            vadj = defaultdict(list)
            byid = {}
            for w in grp:
                byid[w["id"]] = w
                vadj[uf.find((w["id"], "s"))].append(w["id"])
                vadj[uf.find((w["id"], "e"))].append(w["id"])
            used = set()

            def walk(start_v):
                cur, trail, wids, dirs = start_v, None, [], None
                prev_id = None
                while True:
                    cands = [wid for wid in vadj.get(cur, []) if wid not in used]
                    if not cands:
                        break
                    best, ba = None, None
                    for wid in cands:
                        w = byid[wid]
                        at_end = uf.find((wid, "e")) == cur
                        od = (w["pts"][-2] - w["pts"][-1]) if at_end else \
                             (w["pts"][1] - w["pts"][0])
                        if dirs is not None:
                            a = _ang(-dirs, od)
                            if a > P["bear_max_deg"]:
                                continue
                        else:
                            a = 0.0
                        key = (a, 0 if prev_id is None or ident(w) == prev_id else 1)
                        if ba is None or key < ba:
                            best, ba = wid, key
                    if best is None:
                        break
                    w = byid[best]
                    prev_id = ident(w)
                    used.add(best)
                    at_end = uf.find((best, "e")) == cur
                    seg_pts = w["pts"][::-1] if at_end else w["pts"]
                    cur = uf.find((best, "s")) if at_end else uf.find((best, "e"))
                    trail = seg_pts.copy() if trail is None else \
                        np.vstack([trail, seg_pts[1:]])
                    dirs = seg_pts[-1] - seg_pts[-2]
                    wids.append(best)
                return trail, wids

            odd = [v for v, es in vadj.items() if len(es) % 2 == 1]
            for v in odd + list(vadj):
                while any(wid not in used for wid in vadj.get(v, [])):
                    tr, wids = walk(v)
                    if tr is None or len(tr) < 2:
                        break
                    trails.append((tr, wids))
    print(f"line objects: {len(trails)}  ({time.time()-t0:.0f}s)")
    _store_lines(con, trails)


def _store_lines(con, trails):
    con.execute("delete from lines")
    con.execute("delete from line_ways")
    con.execute("update ways set line_id=null")
    rows, lw = [], []
    for i, (pts, wids) in enumerate(trails):
        rows.append((i, "", "", "", _plen(pts) / 1000.0, len(wids), 0.0, None,
                     "", _blob(pts)))
        for wid in wids:
            lw.append((i, wid))
    con.executemany("insert into lines(line_id,name,operator,op_wd,len_km,n_ways,"
                    "flagged_frac,country,cls,pts) values(?,?,?,?,?,?,?,?,?,?)", rows)
    con.executemany("insert into line_ways(line_id,way_id) values(?,?)", lw)
    con.executemany("update ways set line_id=? where way_id=?",
                    [(i, wid) for i, wid in lw])
    for lid, in con.execute("select line_id from lines").fetchall():
        mem = con.execute("select name,operator,op_wd,flagged,len_km,cls from ways "
                          "where line_id=?", (lid,)).fetchall()
        if not mem:
            continue
        tot = sum(m[4] for m in mem) or 1.0

        def dom(idx):
            w = defaultdict(float)
            for m in mem:
                if m[idx]:
                    w[m[idx]] += m[4]
            return max(w, key=w.get) if w else ""

        clss = {m[5] for m in mem}
        cls = ("TSO" if "TSO" in clss else
               ("OTHER" if "OTHER" in clss else "UNKNOWN"))
        con.execute("update lines set name=?, operator=?, op_wd=?, flagged_frac=?, "
                    "cls=? where line_id=?",
                    (dom(0), dom(1), dom(2),
                     sum(m[3] * m[4] for m in mem) / tot, cls, lid))
    con.commit()


# ---------------------------------------------------------------- step: match

def _node_grid(con):
    ndeg = defaultdict(set)
    elems = json.load(gzip.open(OSM_GZ))["elements"]
    cls = dict(con.execute("select way_id, cls from ways"))
    for w in elems:
        if cls.get(w["id"]) == "DSO":
            continue
        for nid in w.get("nodes") or []:
            ndeg[nid].add(w["id"])
    g = MGrid(2000.0)
    for w in elems:
        ns, geo = w.get("nodes") or [], w.get("geometry") or []
        if len(ns) != len(geo) or len(ns) < 2 or cls.get(w["id"]) == "DSO":
            continue
        for i, nid in enumerate(ns):
            d = len(ndeg[nid])
            if i in (0, len(ns) - 1) or d >= 3:
                x, y = T35.transform(geo[i]["lon"], geo[i]["lat"])
                g.add(float(x), float(y), d)
    return g


def _osm_deg(g, p):
    deg, bd = 2, 2000.0
    for px, py, d in g.near(p[0], p[1], 2000):
        dd = math.hypot(px - p[0], py - p[1])
        if dd < bd:
            deg, bd = d, dd
    return deg


def step_match(con):
    t0 = time.time()
    lines = {}
    line_ident = {}
    lgrp = {}
    for lid, b, ff, nm, op, wd, cl in con.execute(
            "select line_id, pts, flagged_frac, name, operator, op_wd, "
            "coalesce(cls,'TSO') from lines"):
        pts = _unblob(b)
        rs = _resample(pts, 1000)
        idx = np.arange(len(rs))
        dw = rs[np.minimum(idx + 5, len(rs) - 1)] - rs[np.maximum(idx - 5, 0)]
        lines[lid] = (rs, dw, ff)
        line_ident[lid] = wd or norm(op) or nm or f"l{lid}"
        lgrp[lid] = "A" if cl in ("TSO", "OTHER") else "U"
    g = MGrid(12000)
    for lid, (rs, _, _) in lines.items():
        for p in rs:
            g.add(p[0], p[1], lid)
    topo, pos, names = _topo_nodes()
    pipes = topo.execute(
        "select id, a_node, b_node, length_km, country from elements "
        "where topology='CH4' and type='pipe' and a_node is not null "
        "and b_node is not null and length_km is not null").fetchall()
    con.execute("delete from pipe_match")
    rows = []
    ep = {}
    n_match = n_km = n_loose = n_loose_km = n_amb = n_amb_km = tot_km = 0
    for pid, a, b, lkm, cc in pipes:
        if a not in pos or b not in pos:
            continue
        if lkm < P["stub_km"]:
            rows.append((pid, None, None, None, None, None, None, "stub", None))
            continue
        na, nb = names.get(a) or "", names.get(b) or ""
        if CS_RE.match(na) and CS_RE.match(nb) and na.split("-")[0] == nb.split("-")[0]:
            rows.append((pid, None, None, None, None, None, None,
                         "cs_internal", None))
            continue
        ep[pid] = (a, b)
        pa, pb = pos[a], pos[b]
        n = max(2, int(round(lkm)))
        S = pa + np.outer(np.linspace(0, 1, n + 1), pb - pa)
        w5 = max(1, min(n, 5))
        Sd = S[np.minimum(np.arange(n + 1) + w5, n)] - \
            S[np.maximum(np.arange(n + 1) - w5, 0)]
        cand = defaultdict(list)
        mapped = np.ones(n + 1, dtype=bool)
        for k, p in enumerate(S):
            for px, py, lid in g.near(p[0], p[1], P["cand_r_m"]):
                cand[lid].append(k)
                mapped[k] = True
        mfrac = float(mapped.mean())
        tot_km += lkm
        stats = []
        for lid, ks in cand.items():
            rs, dd, ff = lines[lid]
            dk = np.full(len(S), np.inf)
            the = []
            for k in ks:
                dist = np.hypot(rs[:, 0] - S[k][0], rs[:, 1] - S[k][1])
                j = int(np.argmin(dist))
                dk[k] = dist[j]
                if 0 <= j < len(dd) and dd[j] @ dd[j] > 1e-9:
                    the.append(_angU(Sd[k], dd[j]))
            km = dk[mapped] / 1000.0
            fin = km[np.isfinite(km)]
            if not len(fin):
                continue
            dbar = float(fin.mean())
            cov = float((km <= P["buffer_km"]).mean())
            theta = float(np.median(the)) if the else 180.0
            mk = mapped.astype(int)
            blk = (np.cumsum(mk) - mk) // w5
            wsum = max(float(mapped.sum()), 1.0)
            subs = {}
            for b in np.unique(blk):
                sel = (blk == b) & mapped
                if not sel.any():
                    continue
                sub = dk[sel]
                sub = sub[np.isfinite(sub)]
                if not len(sub):
                    continue
                mu = float(sub.mean()) / 1000.0
                for thr, key in ((P["match_dbar_km"], 0), (P["loose_dbar_km"], 1),
                                 (P["l2_dbar_km"], 2), (P["l3_dbar_km"], 3),
                                 (P["l4_dbar_km"], 4)):
                    if mu <= thr:
                        subs[key] = subs.get(key, 0.0) + float(sel.sum())
            covs = [float((km <= bu).mean()) for bu in
                    (P["buffer_km"], P["loose_buffer_km"], P["l2_buffer_km"],
                     P["l3_buffer_km"], P["l4_buffer_km"])]
            stats.append((covs[1] / (1 + dbar / 2) * (1.25 if lgrp[lid] == "A" else 1.0),
                          lid, dbar, cov, theta, subs.get(0, 0.0) / wsum,
                          covs[1], subs.get(1, 0.0) / wsum,
                          covs[2], subs.get(2, 0.0) / wsum,
                          covs[3], subs.get(3, 0.0) / wsum,
                          covs[4], subs.get(4, 0.0) / wsum))
        stats.sort(key=lambda x: -x[0])
        status, score, dbar, cov, theta = "no_match", None, None, None, None
        tier = None
        lid = stats[0][1] if stats else None
        if stats and mfrac >= P["mapped_frac"]:
            def _tier(si, ci, th):
                okl = [s for s in stats if s[si] >= P["subpass_frac"]
                       and s[ci] >= P["match_cov"] and s[4] <= th]
                if not okl:
                    return None, False
                b = okl[0]
                rivals = [s for s in okl[1:]
                          if lgrp[s[1]] == lgrp[b[1]]
                          and line_ident[s[1]] != line_ident[b[1]]]
                second = rivals[0][0] if rivals else None
                if (second is None or b[0] >= second / P["dominance"]
                        or second < 0.05):
                    return b, True
                return b, False
            b, ok = _tier(5, 3, P["match_theta_deg"])
            if ok:
                status, tier = "matched", 0
            elif b is not None:
                status, tier = "ambiguous", 0
            else:
                for si, ci, th, tt in ((7, 6, 40, 1), (9, 8, 42, 2)):
                    b, ok = _tier(si, ci, th)
                    if b is None:
                        continue
                    status, tier = ("loose", tt) if ok else ("ambiguous", tt)
                    break
            if status in ("matched", "loose"):
                lid, score, dbar, cov, theta = b[1], b[0], b[2], b[3], b[4]
                if status == "matched":
                    n_match += 1
                    n_km += lkm
                else:
                    n_loose += 1
                    n_loose_km += lkm
            elif status == "ambiguous":
                lid, score, dbar, cov, theta = b[1], b[0], b[2], b[3], b[4]
                n_amb += 1
                n_amb_km += lkm
        elif stats:
            score, dbar, cov, theta = stats[0][0], stats[0][2], stats[0][3], stats[0][4]
            status = "osm_gap"
        rows.append((pid, lid if status in ("matched", "loose", "ambiguous")
                      else None,
                      score, dbar, cov, theta, mfrac, status, tier))
    pdeg = defaultdict(int)
    lkm_map = {p[0]: p[3] for p in pipes}
    for a, b in topo.execute("select a_node, b_node from elements where "
                             "topology='CH4' and a_node is not null "
                             "and b_node is not null"):
        pdeg[a] += 1
        pdeg[b] += 1
    ng = _node_grid(con)
    n_deg = n_deg_km = 0.0
    for i, r in enumerate(rows):
        if r[7] not in ("matched", "loose") or r[1] is None:
            continue
        rs = lines[r[1]][0]
        viol = False
        for nd in ep[r[0]]:
            if pdeg.get(nd, 0) != 1:
                continue
            d = np.hypot(rs[:, 0] - pos[nd][0], rs[:, 1] - pos[nd][1])
            pr = rs[int(np.argmin(d))]
            if _osm_deg(ng, pr) == 2:
                viol = True
                break
        if viol:
            rows[i] = (r[0], r[1], r[2], r[3], r[4], r[5], r[6],
                       "ambiguous", -1)
            if r[7] == "matched":
                n_match -= 1
                n_km -= lkm_map[r[0]]
            else:
                n_loose -= 1
                n_loose_km -= lkm_map[r[0]]
            n_amb += 1
            n_amb_km += lkm_map[r[0]]
            n_deg += 1
            n_deg_km += lkm_map[r[0]]
    print(f"degree check: {int(n_deg)} pipes ({n_deg_km:.0f} km) demoted "
          f"to ambiguous (dead end on continuing OSM corridor)")
    bynd = defaultdict(list)
    epall = {}
    for pid, a, b, lkm, cc in pipes:
        bynd[a].append(pid)
        bynd[b].append(pid)
        epall[pid] = (a, b)
    ridx = {r[0]: i for i, r in enumerate(rows)}
    stub_q = [r[0] for r in rows if r[7] == "stub"]
    while stub_q:
        nxt = []
        for pid in stub_q:
            a, b = epall[pid]
            hit = None
            for nb in bynd[a] + bynd[b]:
                nr = rows[ridx[nb]] if nb in ridx else None
                if nr and nr[7] in ("matched", "loose") and nr[1] is not None:
                    hit = nr
                    break
            if hit:
                rows[ridx[pid]] = (pid, hit[1], None, None, None, None,
                                   None, "loose", hit[8] if hit[8] else 1)
            else:
                nxt.append(pid)
        if len(nxt) == len(stub_q):
            break
        stub_q = nxt
    con.executemany("insert or replace into pipe_match(pipe_id,line_id,score,d_bar,"
                    "cov,theta,mapped,status,tier) values(?,?,?,?,?,?,?,?,?)", rows)
    con.commit()
    cov_rows = con.execute("select status, tier, pipe_id from pipe_match").fetchall()
    lkm_map = {p[0]: p[3] for p in pipes}
    cov_km = sum(lkm_map.get(pid) or 0 for stt, tt, pid in cov_rows
                 if stt in ("matched", "loose", "ambiguous"))
    print(f"matched pipes: {n_match} ({n_km:.0f} km)  loose pipes: {n_loose} "
          f"({n_loose_km:.0f} km)  ambiguous: {n_amb} ({n_amb_km:.0f} km)  "
          f"total scored: {tot_km:.0f} km "
          f"({100*cov_km/max(tot_km,1):.1f}% correspondence incl. stubs)  "
          f"({time.time()-t0:.0f}s)")
    pm = {r[0]: r[1] for r in con.execute("select pipe_id,status from pipe_match")}
    agg = defaultdict(lambda: [0.0, 0.0, 0.0])
    for pid, a, b, lkm, cc in pipes:
        st = pm.get(pid)
        if cc and st not in ("stub", "cs_internal", None):
            agg[cc][2] += lkm
            if st == "matched":
                agg[cc][0] += lkm
            elif st in ("loose", "ambiguous"):
                agg[cc][1] += lkm
    print("country coverage (strict% + loose/ambiguous% of scored km):")
    for cc, (m, l, t) in sorted(agg.items(), key=lambda x: -x[1][2])[:15]:
        print(f"  {cc}: {100*m/max(t,1):5.1f}% + {100*l/max(t,1):5.1f}%  ({t:.0f} km)")


# ------------------------------------------------------------- step: segment

def _merge_segs(seg_rows, sp_rows, pipes, pos, cs_nodes, linfo):
    sps = defaultdict(list)
    for sid, pid, k in sp_rows:
        sps[sid].append((k, pid))
    groups = {}
    for r in seg_rows:
        sid = r[0]
        pids = [p for _, p in sorted(sps[sid])]
        nodes = _seg_node_seq(pids, pipes) or [r[4], r[5]]
        groups[sid] = dict(nodes=nodes, pids=pids, rows=[r],
                           lids={r[1]} if r[1] is not None else set())
    par = {s: s for s in groups}

    def find(s):
        while par[s] != s:
            par[s] = par[par[s]]
            s = par[s]
        return s

    edges = []
    bynode = defaultdict(list)
    for sid, g in groups.items():
        if len(g["lids"]) == 1:
            lid = next(iter(g["lids"]))
            for nd in (g["nodes"][0], g["nodes"][-1]):
                bynode[(lid, nd)].append(sid)
    for (lid, nd), ss in bynode.items():
        if nd in cs_nodes:
            continue
        for i in range(len(ss)):
            for j in range(i + 1, len(ss)):
                edges.append((0.0, ss[i], nd, ss[j], nd))
    byname = defaultdict(list)
    for sid, g in groups.items():
        for lid in g["lids"]:
            op, nm = linfo.get(lid, ("", ""))
            if op and nm:
                byname[(op, nm)].append(sid)
                break
    for key, sids in byname.items():
        if len(sids) < 2:
            continue
        g2 = MGrid(2000.0)
        for sid in sids:
            for nd in (groups[sid]["nodes"][0], groups[sid]["nodes"][-1]):
                if nd in pos and nd not in cs_nodes:
                    g2.add(pos[nd][0], pos[nd][1], (sid, nd))
        for sid in sids:
            for nd in (groups[sid]["nodes"][0], groups[sid]["nodes"][-1]):
                if nd not in pos or nd in cs_nodes:
                    continue
                for px, py, (sid2, nd2) in g2.near(pos[nd][0], pos[nd][1], 2000):
                    if sid2 == sid or nd2 == nd:
                        continue
                    d = float(math.hypot(px - pos[nd][0], py - pos[nd][1]))
                    edges.append((d + 1.0, sid, nd, sid2, nd2))
    edges.sort(key=lambda e: e[0])
    n_m = 0
    for dist, s1, n1, s2, n2 in edges:
        r1, r2 = find(s1), find(s2)
        if r1 == r2:
            continue
        g1, g2g = groups[r1], groups[r2]
        if g1["nodes"][0] == g1["nodes"][-1] or g2g["nodes"][0] == g2g["nodes"][-1]:
            continue
        if n1 not in (g1["nodes"][0], g1["nodes"][-1]):
            continue
        if n2 not in (g2g["nodes"][0], g2g["nodes"][-1]):
            continue
        if g1["nodes"][-1] != n1:
            g1["nodes"].reverse()
            g1["pids"].reverse()
        if g2g["nodes"][0] != n2:
            g2g["nodes"].reverse()
            g2g["pids"].reverse()
        g1["nodes"] += g2g["nodes"][1:]
        g1["pids"] += g2g["pids"]
        g1["lids"] |= g2g["lids"]
        g1["rows"] += g2g["rows"]
        par[r2] = r1
        n_m += 1
    out_rows, out_sp, lidsets = [], [], {}
    for sid in groups:
        if find(sid) != sid:
            continue
        g = groups[sid]
        rows = g["rows"]
        st = rows[0][9] if len(rows) == 1 else (
            "matched" if all(r[9] == "matched" for r in rows) else "loose")
        byc, lkm = defaultdict(float), defaultdict(float)
        offs = set()
        for r in rows:
            if r[2]:
                byc[r[2]] += r[3]
            if r[1] is not None:
                lkm[r[1]] += r[3]
            offs.update(o for o in (r[10] or "").split(";") if o)
        lid = max(lkm, key=lkm.get) if lkm else None
        out_rows.append((sid, lid, max(byc, key=byc.get) if byc else None,
                         sum(r[3] for r in rows), g["nodes"][0],
                         g["nodes"][-1], None, None, None, st,
                         ";".join(sorted(offs))[:400]))
        lidsets[sid] = {r[1] for r in rows if r[1] is not None} or {None}
        for k, pid in enumerate(g["pids"]):
            out_sp.append((sid, pid, k))
    print(f"segment merge: {len(seg_rows)} -> {len(out_rows)} "
          f"({n_m} merges, {len(edges)} candidate edges)")
    return out_rows, out_sp, lidsets


def step_segment(con):
    t0 = time.time()
    topo, pos, names = _topo_nodes()
    els = topo.execute("select id, type, a_node, b_node, length_km, country "
                       "from elements where topology='CH4' and a_node is not null "
                       "and b_node is not null").fetchall()
    pipes = {e[0]: e for e in els if e[1] == "pipe"}
    deg = defaultdict(int)
    for eid, typ, a, b, lkm, cc in els:
        deg[a] += 1
        deg[b] += 1
    pm = {r[0]: (r[1], r[2]) for r in con.execute(
        "select pipe_id, line_id, status from pipe_match")}
    matched = {pid: pm[pid][0] for pid in pipes
               if pm.get(pid, (None, ""))[1] in ("matched", "loose")}
    pstat = {pid: pm[pid][1] for pid in matched}

    bset = set()
    for eid, typ, a, b, lkm, cc in els:
        if typ == "compressor station":
            bset.add(a)
            bset.add(b)
    for nid, nm in names.items():
        if CS_RE.match(nm or ""):
            bset.add(nid)

    pbn = defaultdict(list)
    for pid, e in pipes.items():
        pbn[e[2]].append((pid, e[3], e[4]))
        pbn[e[3]].append((pid, e[2], e[4]))

    def chain_len(n_from, n_to, cap=30.0):
        tot, cur, prev = 0.0, n_to, n_from
        for _ in range(200):
            nxt = [(e, o, l) for e, o, l in pbn.get(cur, [])
                   if o != prev and e not in matched]
            if len(nxt) != 1:
                break
            e, o, l = nxt[0]
            tot += l or 0
            prev, cur = cur, o
            if tot > cap or o in bset or deg.get(o, 0) != 2:
                break
        return tot, cur

    offtakes = defaultdict(list)
    for nid in list(deg):
        if deg.get(nid, 0) < 3 or nid in bset:
            continue
        inc = [e for e, o, l in pbn.get(nid, []) if e in matched]
        if not inc:
            continue
        if len({matched[e] for e in inc}) >= 2:
            bset.add(nid)
            continue
        taps = [(e, o, l) for e, o, l in pbn.get(nid, []) if e not in matched]
        if not taps:
            bset.add(nid)
            continue
        cut = False
        for e, o, l in taps:
            cl, term = chain_len(nid, o)
            tname = names.get(term) or f"node{o}"
            if tname.startswith("ST") or cl >= P["tap_max_km"]:
                cut = True
            else:
                offtakes[nid].append(tname)
        if cut:
            bset.add(nid)

    con.execute("delete from segments")
    con.execute("delete from seg_pipes")
    con.execute("delete from seg_ways")
    con.execute("delete from seg_lines")
    seg_rows, sp_rows, sw_rows = [], [], []
    seqc = [0]

    def emit(seq_nodes, seq_pipes, lid):
        chunks, cur_n, cur_p, clen = [], [seq_nodes[0]], [], 0.0
        for i, pe in enumerate(seq_pipes):
            c = pipes[pe][5]
            if cur_p and c is not None and c != pipes[cur_p[-1]][5]:
                chunks.append((cur_n, cur_p))
                cur_n, cur_p, clen = [seq_nodes[i]], [], 0.0
            cur_p.append(pe)
            cur_n.append(seq_nodes[i + 1])
            clen += pipes[pe][4] or 0
            if clen > P["seg_max_km"]:
                chunks.append((cur_n, cur_p))
                cur_n, cur_p, clen = [seq_nodes[i + 1]], [], 0.0
        if cur_p:
            chunks.append((cur_n, cur_p))
        for cn, cp in chunks:
            seqc[0] += 1
            sid = (f"OSM{lid}-{seqc[0]}" if lid is not None
                   else f"OLD{cn[0]}-{seqc[0]}")
            L = sum(pipes[pe][4] or 0 for pe in cp)
            byc = defaultdict(float)
            for pe in cp:
                if pipes[pe][5]:
                    byc[pipes[pe][5]] += pipes[pe][4] or 0
            cc = max(byc, key=byc.get) if byc else None
            offs = sorted({o for nid in cn[1:-1] for o in offtakes.get(nid, [])})
            st = ("unmatched" if lid is None else
                  ("loose" if any(pstat.get(pe) == "loose" for pe in cp)
                   else "matched"))
            seg_rows.append((sid, lid, cc, L, cn[0], cn[-1], None, None, None,
                             st, ";".join(offs)[:400]))
            for k, pe in enumerate(cp):
                sp_rows.append((sid, pe, k))

    def walk_chains(adj, bset, lid):
        used = set()
        starts = [v for v in adj if v in bset or len(adj[v]) == 1]
        for v in sorted(starts) + sorted(adj):
            while any(p not in used for p in adj.get(v, ())):
                pid = next(p for p in adj[v] if p not in used)
                seqn, seqp = [v], []
                cur = v
                while True:
                    nxt = [p for p in adj[cur] if p not in used]
                    if not nxt:
                        break
                    p2 = nxt[0]
                    a, b = pipes[p2][2], pipes[p2][3]
                    o = b if a == cur else a
                    if o in seqn and o not in bset:
                        break
                    used.add(p2)
                    seqp.append(p2)
                    seqn.append(o)
                    cur = o
                    if cur in bset or cur == seqn[0]:
                        break
                if seqp:
                    emit(seqn, seqp, lid)

    by_line = defaultdict(lambda: defaultdict(list))
    for pid, lid in matched.items():
        e = pipes[pid]
        by_line[lid][e[2]].append(pid)
        by_line[lid][e[3]].append(pid)
    for lid, adj in by_line.items():
        walk_chains(adj, bset, lid)

    um = defaultdict(list)
    for pid, e in pipes.items():
        if pm.get(pid, (None, ""))[1] in ("no_match", "ambiguous", "osm_gap"):
            um[e[2]].append((pid, e[3]))
            um[e[3]].append((pid, e[2]))
    used = set()
    for v in sorted(um):
        while any(p not in used for p, o in um.get(v, ())):
            pid = next(p for p, o in um[v] if p not in used)
            seqn, seqp = [v], []
            cur = v
            while True:
                nxt = [(p, o) for p, o in um.get(cur, ()) if p not in used]
                if not nxt:
                    break
                p2, o = nxt[0]
                if o in seqn and o not in bset:
                    break
                used.add(p2)
                seqp.append(p2)
                seqn.append(o)
                cur = o
                if cur in bset or cur == seqn[0]:
                    break
            if seqp:
                emit(seqn, seqp, None)

    cs_nodes = set()
    for eid, typ, a, b, lkm, cc in els:
        if typ == "compressor station":
            cs_nodes.add(a)
            cs_nodes.add(b)
    for nid, nm in names.items():
        if CS_RE.match(nm or ""):
            cs_nodes.add(nid)
    linfo = {r[0]: (r[1] or "", r[2] or "") for r in con.execute(
        "select line_id, operator, name from lines")}
    seg_rows, sp_rows, lidsets = _merge_segs(seg_rows, sp_rows, pipes, pos,
                                             cs_nodes, linfo)
    con.executemany("insert into segments(seg_id,line_id,country,len_km,a_node,"
                    "b_node,best_way,operator,op_conf,status,offtakes) "
                    "values(?,?,?,?,?,?,?,?,?,?,?)", seg_rows)
    con.executemany("insert into seg_pipes(seg_id,pipe_id,seq) values(?,?,?)", sp_rows)
    con.executemany("insert into seg_lines(seg_id,line_id) values(?,?)",
                    [(sid, lid) for sid, lids in lidsets.items()
                     for lid in lids if lid is not None])
    con.commit()

    # best way + operator per matched segment
    lways = defaultdict(list)
    for lid, wid in con.execute("select line_id, way_id from line_ways"):
        lways[lid].append(wid)
    wpts = {}
    upd = []
    for sid, lids in lidsets.items():
        if not any(lid is not None for lid in lids):
            continue
        order = [r[0] for r in con.execute(
            "select pipe_id from seg_pipes where seg_id=? order by seq", (sid,))]
        node_seq = _seg_node_seq(order, pipes)
        if node_seq is None or len(node_seq) < 2:
            continue
        poly = np.array([pos[n] for n in node_seq], dtype=float)
        best_w, best_ov, ops = None, -1.0, defaultdict(float)
        for wid in [w for lid in lids if lid for w in lways.get(lid, [])]:
            if wid not in wpts:
                wpts[wid] = _resample(_unblob(con.execute(
                    "select pts from ways where way_id=?", (wid,)).fetchone()[0]), 2000)
            rs = wpts[wid]
            ov = float((_poly_d(rs, poly) <= 5000).mean()) * _plen(rs) / 1000.0
            sw_rows.append((sid, wid, round(ov, 3)))
            op = con.execute("select operator from ways where way_id=?",
                             (wid,)).fetchone()[0] or ""
            ops[op] += ov
            if ov > best_ov:
                best_ov, best_w = ov, wid
        tot = sum(ops.values()) or 1.0
        top_op, top_v = (max(ops.items(), key=lambda x: x[1]) if ops else ("", 0.0))
        conf = "A" if top_v / tot >= 0.9 else ("B" if top_v / tot >= 0.6 else "")
        upd.append((best_w if best_ov > 0 else None, top_op if (conf and top_op) else None,
                    conf, sid))
    con.executemany("insert into seg_ways(seg_id,way_id,overlap_km) values(?,?,?)",
                    sw_rows)
    con.executemany("update segments set best_way=?, operator=?, op_conf=? "
                    "where seg_id=?", upd)
    con.commit()
    print("segments:", con.execute("select status, count(*), round(sum(len_km)) "
                                   "from segments group by 1").fetchall(),
          f"({time.time()-t0:.0f}s)")


def _seg_node_seq(order, pipes):
    if not order:
        return None
    if len(order) == 1:
        e = pipes[order[0]]
        return [e[2], e[3]]
    for orient in (1, -1):
        e0 = pipes[order[0]]
        s = [e0[2] if orient == 1 else e0[3]]
        ok = True
        for pid in order:
            a, b = pipes[pid][2], pipes[pid][3]
            if a == s[-1]:
                s.append(b)
            elif b == s[-1]:
                s.append(a)
            else:
                ok = False
                break
        if ok:
            return s
    return None


# ----------------------------------------------------------------- step: fit

def step_fit(con):
    t0 = time.time()
    topo, pos, names = _topo_nodes()
    els = topo.execute("select id, type, a_node, b_node, length_km from elements "
                       "where topology='CH4' and a_node is not null "
                       "and b_node is not null").fetchall()
    deg = defaultdict(int)
    for _, _, a, b, _ in els:
        deg[a] += 1
        deg[b] += 1
    pm_s = dict(con.execute("select pipe_id, line_id from pipe_match "
                            "where status='matched'"))
    pipes = {e[0]: (e[2], e[3], e[4]) for e in els if e[1] == "pipe"}
    lines = {r[0]: _unblob(r[1]) for r in con.execute(
        "select line_id, pts from lines")}
    lflag = dict(con.execute("select line_id, flagged_frac from lines"))
    seg_lids = defaultdict(list)
    for sid, lid in con.execute("select seg_id, line_id from seg_lines"):
        seg_lids[sid].append(lid)
    pm_plid = dict(con.execute("select pipe_id, line_id from pipe_match "
                               "where line_id is not null"))

    cs_nodes = {n for n, nm in names.items() if CS_RE.match(nm or "")}
    for eid, typ, a, b, _ in els:
        if typ == "compressor station":
            cs_nodes.add(a)
            cs_nodes.add(b)
    uf = UF()
    for n in cs_nodes:
        uf.find(n)
    for eid, (a, b, lkm) in pipes.items():
        if a in cs_nodes and b in cs_nodes and (lkm or 0) < 2:
            uf.union(a, b)
    clusters = defaultdict(list)
    for n in cs_nodes:
        clusters[uf.find(n)].append(n)

    orig = {k: v.copy() for k, v in pos.items()}
    flags = defaultdict(set)
    moved = set()

    # ---- tier-2: rigid translation of loose segments + strict re-verify ----
    def fit_node_seq(order):
        if not order:
            return None
        if len(order) == 1:
            a, b, _ = pipes[order[0]]
            return [a, b]
        for orient in (1, -1):
            a, b, _ = pipes[order[0]]
            s = [a if orient == 1 else b]
            ok = True
            for pid in order:
                x, y, _ = pipes[pid]
                if x == s[-1]:
                    s.append(y)
                elif y == s[-1]:
                    s.append(x)
                else:
                    ok = False
                    break
            if ok:
                return s
        return None

    claimed = set()
    pm_ok = {}
    n_ok = n_rej = n_conf = 0
    seg_tier = {r[0]: (r[1] or 1) for r in con.execute(
        "select s.seg_id, max(pm.tier) from segments s join seg_pipes sp "
        "on sp.seg_id=s.seg_id join pipe_match pm on pm.pipe_id=sp.pipe_id "
        "where s.status='loose' group by 1")}
    RT = ((4, 5, 35), (6, 8, 38), (9, 11, 40), (12, 14, 42), (15, 17, 48))
    con.execute("update segments set status='loose' where status in "
                "('loose_ok','loose_rejected','loose_conflict')")
    for sid, in con.execute("select seg_id from segments where status='matched'"):
        for pid, in con.execute("select pipe_id from seg_pipes where seg_id=?",
                                (sid,)):
            if pid in pipes:
                claimed.add(pipes[pid][0])
                claimed.add(pipes[pid][1])
    loose_segs = con.execute("select seg_id, line_id, len_km from segments "
                             "where status='loose'").fetchall()
    loose_segs.sort(key=lambda r: (seg_tier.get(r[0], 1), -(r[2] or 0)))
    for sid, lid, _lkm in loose_segs:
        lids = [l for l in seg_lids.get(sid, []) if l in lines]
        if not lids:
            if lid in lines:
                lids = [lid]
            else:
                continue
        order = [r[0] for r in con.execute(
            "select pipe_id from seg_pipes where seg_id=? order by seq", (sid,))]
        nseq = fit_node_seq(order)
        if nseq is None or len(nseq) < 2:
            continue
        mv = [n for n in nseq if n not in cs_nodes and n not in claimed]
        if not mv:
            con.execute("update segments set status='loose_conflict' "
                        "where seg_id=?", (sid,))
            n_conf += 1
            continue
        L = (np.vstack([_resample(lines[l], 1000) for l in lids])
             if len(lids) > 1 else _resample(lines[lids[0]], 1000))
        li = np.arange(len(L))
        dd = L[np.minimum(li + 5, len(L) - 1)] - L[np.maximum(li - 5, 0)]
        Pn = np.array([pos[n] for n in nseq], dtype=float)
        mvix = np.array([n in set(mv) for n in nseq])
        t = np.zeros(2)
        for _ in range(4):
            q = Pn + t
            nn = np.array([L[int(np.argmin(np.hypot(L[:, 0] - p[0],
                                                    L[:, 1] - p[1])))] for p in q])
            t = (nn - Pn)[mvix].mean(axis=0)
        if math.hypot(*t) > P["loose_shift_max_km"] * 1000:
            con.execute("update segments set status='loose_rejected' "
                        "where seg_id=?", (sid,))
            n_rej += 1
            continue
        S = _resample(Pn + t, 1000)
        w5 = 5
        ar = np.arange(len(S))
        dk = np.empty(len(S))
        js = np.empty(len(S), dtype=int)
        for k, p in enumerate(S):
            dcol = np.hypot(L[:, 0] - p[0], L[:, 1] - p[1])
            js[k] = int(np.argmin(dcol))
            dk[k] = dcol[js[k]]
        Sd = S[np.minimum(ar + w5, len(S) - 1)] - S[np.maximum(ar - w5, 0)]
        blk = ar // w5
        rt_db, rt_cov, rt_th = RT[min(int(seg_tier.get(sid, 1)), 4)]
        passw = sum(float((blk == b).sum()) for b in np.unique(blk)
                    if dk[blk == b].mean() <= rt_db * 1000)
        subpass = passw / len(S)
        cov = float((dk <= rt_cov * 1000).mean())
        the = [_angU(Sd[k], dd[js[k]]) for k in range(len(S))
               if js[k] < len(dd) and dd[js[k]] @ dd[js[k]] > 1e-9]
        theta = float(np.mean(the)) if the else 180.0
        if (subpass >= P["subpass_frac"] and cov >= P["match_cov"]
                and theta <= rt_th):
            for n in mv:
                pos[n] = pos[n] + t
                moved.add(n)
                flags[n].add("loose_snapped")
                claimed.add(n)
            for pid in order:
                pm_ok[pid] = pm_plid.get(pid, lid)
            con.execute("update segments set status='loose_ok' where seg_id=?",
                        (sid,))
            n_ok += 1
        else:
            con.execute("update segments set status='loose_rejected' "
                        "where seg_id=?", (sid,))
            n_rej += 1
    pm = dict(pm_s)
    pm.update(pm_ok)
    print(f"loose segments: ok {n_ok}, rejected {n_rej}, conflict {n_conf} "
          f"(-> {len(pm_ok)} pipes added to fit)")
    for it in range(5):
        want = defaultdict(list)
        for pid, lid in pm.items():
            a, b, lkm = pipes[pid]
            L = lines[lid]
            for n in (a, b):
                if n in cs_nodes:
                    continue
                d = np.hypot(L[:, 0] - pos[n][0], L[:, 1] - pos[n][1])
                j = int(np.argmin(d))
                if d[j] > P["snap_max_km"] * 1000:
                    flags[n].add("snap_rejected")
                    continue
                want[n].append((L[j] - pos[n], lkm or 1))
        applied = 0.0
        for n, lst in want.items():
            shs = [s for s, _ in lst]
            if len(shs) > 1:
                spread = max(math.hypot(*(s1 - s2)) for i, s1 in enumerate(shs)
                             for s2 in shs[i + 1:]) / 1000.0
                if spread > P["junc_conf_km"]:
                    flags[n].add("junc_conflict")
                    continue
            w = sum(x[1] for x in lst)
            sh = sum(s * wi for s, wi in lst) / w
            if math.hypot(*sh) > P["snap_max_km"] * 1000:
                continue
            if math.hypot(*sh) >= P["snap_far_km"] * 1000:
                flags[n].add("snap_far")
            pos[n] = pos[n] + sh
            moved.add(n)
            applied = max(applied, math.hypot(*sh))
        for members in clusters.values():
            mset = set(members)
            att = []
            for eid, (a, b, lkm) in pipes.items():
                if eid not in pm:
                    continue
                if a in mset and b not in mset:
                    att.append((a, pm[eid], lkm or 0))
                elif b in mset and a not in mset:
                    att.append((b, pm[eid], lkm or 0))
            if not att:
                continue
            lid = max(att, key=lambda x: x[2])[1]
            L = lines[lid]
            projs = []
            for n, _, _ in att:
                d = np.hypot(L[:, 0] - pos[n][0], L[:, 1] - pos[n][1])
                j = int(np.argmin(d))
                projs.append((n, L[j], j))
            cands = [sum((p - pos[n]) for n, p, _ in projs) / len(projs)]
            i0, i1 = projs[0][2], projs[-1][2]
            lo, hi = sorted((i0, i1))
            for k in range(lo, hi + 1, 5):
                cands.append(L[k] - pos[projs[0][0]])
            best_t, best_r = None, None
            for t in cands:
                if math.hypot(*t) > P["cs_max_km"] * 1000:
                    continue
                r = sum(float(np.hypot(*(pos[n] + t - p))) for n, p, _ in projs)
                if best_r is None or r < best_r:
                    best_r, best_t = r, t
            if best_t is None:
                for n in members:
                    flags[n].add("cs_no_move")
                continue
            if math.hypot(*best_t) > 100:
                for n in members:
                    pos[n] = pos[n] + best_t
                    moved.add(n)
        if applied < 500 and it > 0:
            break

    con.execute("delete from node_moves")
    mrows = []
    for n in moved:
        if math.hypot(*(pos[n] - orig[n])) < 1:
            continue
        kind = "cs" if n in cs_nodes else ("junction" if deg.get(n, 0) >= 3 else "snap")
        mrows.append((n, orig[n][0], orig[n][1], pos[n][0], pos[n][1], kind,
                      ";".join(sorted(flags.get(n, ()))) or None))
    con.executemany("insert or replace into node_moves(node_id,old_x,old_y,new_x,"
                    "new_y,kind,flag) values(?,?,?,?,?,?,?)", mrows)
    con.commit()

    budget = int(P["budget_frac"] * len(pos))
    pm_cov = {p: (c or 0.0) for p, c in
              con.execute("select pipe_id, cov from pipe_match")}
    plan = []
    n_nocov = 0
    for pid, lid in pm.items():
        if pm_cov.get(pid, 0.0) < P["insert_min_cov"]:
            n_nocov += 1
            continue
        a, b, lkm = pipes[pid]
        L = lines[lid]
        ia = int(np.argmin(np.hypot(L[:, 0] - pos[a][0], L[:, 1] - pos[a][1])))
        ib = int(np.argmin(np.hypot(L[:, 0] - pos[b][0], L[:, 1] - pos[b][1])))
        if abs(ia - ib) < 3:
            continue
        if ia > ib:
            L = L[::-1]
            ia, ib = len(L) - 1 - ia, len(L) - 1 - ib
        sub = _resample(L[ia:ib + 1], 1000)
        eps = P["eps_flag_m"] if lflag.get(lid, 0) > 0.3 else P["eps_clean_m"]
        keep = _dp(sub, eps)
        if len(keep) <= 2:
            continue
        maxdev = float(_poly_d(sub, sub[keep]).max())
        plan.append(((maxdev - eps) * (lkm or 1), pid, sub, keep))
    plan.sort(key=lambda x: -x[0])
    con.execute("delete from inserts")
    ins_rows = []
    granted = 0
    for prio, pid, sub, keep in plan:
        k = len(keep) - 2
        if granted + k > budget:
            break
        for s, idx in enumerate(keep[1:-1], start=1):
            ins_rows.append((pid, s, float(sub[idx][0]), float(sub[idx][1])))
        granted += k
    con.executemany("insert into inserts(pipe_id,seq,x,y,new_node_id,new_elem_id) "
                    "values(?,?,?,?,null,null)", ins_rows)
    con.commit()
    nrej = sum(1 for s in flags.values() if "snap_rejected" in s)
    print(f"nodes moved: {len(mrows)}  inserts planned: {granted} / budget {budget} "
          f"(parents straight: {n_nocov} cov<{P['insert_min_cov']}) "
          f"snap_rejected: {nrej}  ({time.time()-t0:.0f}s)")


# --------------------------------------------------------------- step: write

def step_write(con):
    t0 = time.time()
    tree = ET.parse(C.CH4_XML)
    root = tree.getroot()
    node_el, elem_el = {}, {}
    for el in root.find("NODES"):
        if el.get("id"):
            node_el[int(el.get("id"))] = el
    for el in root.find("ELEMENTS"):
        if el.get("id"):
            elem_el[int(el.get("id"))] = el
    topo, pos, _ = _topo_nodes()
    facs = []
    for eid, a, b, lkm in topo.execute(
            "select id, a_node, b_node, length_km from elements "
            "where topology='CH4' and type='pipe' and a_node is not null "
            "and b_node is not null and length_km is not null limit 400"):
        if a in pos and b in pos and lkm and eid in elem_el:
            d = math.dist(pos[a], pos[b])
            attr = float(elem_el[eid].get("length") or 0)
            if d > 1:
                facs.append(attr / d)
    fac = float(np.median(facs))
    print(f"length attr per meter: {fac:.4f}")

    log = []
    moves = {r[0]: r for r in con.execute(
        "select node_id, old_x, old_y, new_x, new_y, kind, flag from node_moves")}
    for nid, (_, ox, oy, nx, ny, kind, flag) in moves.items():
        el = node_el.get(nid)
        if el is None:
            continue
        el.set("x", f"{nx:.6f}")
        el.set("y", f"{ny:.6f}")
        log.append(("NODE", nid, "x,y", f"{ox:.1f},{oy:.1f}", f"{nx:.1f},{ny:.1f}",
                    "osm pull 2026-11-12", "fit", kind + (f"|{flag}" if flag else "")))

    # split pipes at planned inserts
    ins = defaultdict(list)
    for pid, s, x, y in con.execute(
            "select pipe_id, seq, x, y from inserts order by pipe_id, seq"):
        ins[pid].append((s, x, y))
    nid_c = P["new_node_id0"]
    eid_c = P["new_elem_id0"]
    ins_store = []
    for pid, lst in ins.items():
        el = elem_el.get(pid)
        if el is None:
            continue
        kids = el.findall("NODE")
        if len(kids) != 2:
            continue
        a_id, b_id = int(kids[0].get("id")), int(kids[1].get("id"))
        seq_ids = [a_id]
        coords = {a_id: (moves[a_id][3] if a_id in moves else pos[a_id][0],
                         moves[a_id][4] if a_id in moves else pos[a_id][1])}
        for s, x, y in sorted(lst):
            nid_c += 1
            ET.SubElement(root.find("NODES"), "NODE", {"alias": "osm_fit@2026-11-12",
                                         "height": "0.0", "x": f"{x:.6f}",
                                         "y": f"{y:.6f}", "name": f"OSMN{nid_c}",
                                         "id": str(nid_c)})
            seq_ids.append(nid_c)
            coords[nid_c] = (x, y)
        seq_ids.append(b_id)
        coords[b_id] = (moves[b_id][3] if b_id in moves else pos[b_id][0],
                        moves[b_id][4] if b_id in moves else pos[b_id][1])
        kids[1].set("id", str(seq_ids[1]))
        for i in range(1, len(seq_ids) - 1):
            eid_c += 1
            nel = ET.SubElement(root.find("ELEMENTS"), "ELEMENT", dict(el.attrib))
            nel.set("id", str(eid_c))
            ET.SubElement(nel, "NODE", {"id": str(seq_ids[i])})
            ET.SubElement(nel, "NODE", {"id": str(seq_ids[i + 1])})
            elem_el[eid_c] = nel
            ins_store.append((pid, i, coords[seq_ids[i]][0], coords[seq_ids[i]][1],
                              seq_ids[i], eid_c))
            log.append(("ELEMENT", eid_c, "create", None,
                        f"piece {i+1} of pipe {pid}", "osm_fit",
                        f"{seq_ids[i]}->{seq_ids[i+1]}", "inserted node split"))
    # recompute lengths for every two-end element (endpoints may have moved)
    nlen = 0
    for el in root.iter("ELEMENT"):
        kids = el.findall("NODE")
        if len(kids) != 2:
            continue
        try:
            a, b = int(kids[0].get("id")), int(kids[1].get("id"))
        except (TypeError, ValueError):
            continue
        if a not in node_el or b not in node_el:
            continue
        pa = (float(node_el[a].get("x")), float(node_el[a].get("y")))
        pb = (float(node_el[b].get("x")), float(node_el[b].get("y")))
        el.set("length", f"{math.dist(pa, pb) * fac:.6f}")
        nlen += 1

    tree.write(OUT_XML, encoding="ISO-8859-1", xml_declaration=True)
    con.execute("delete from inserts where new_node_id is null")
    con.executemany("insert into inserts(pipe_id,seq,x,y,new_node_id,new_elem_id) "
                    "values(?,?,?,?,?,?)", ins_store)
    con.commit()
    with open(CHANGELOG, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["obj_type", "obj_id", "attr", "alt", "neu", "quelle",
                    "fundstelle", "begruendung"])
        w.writerows(log)
    print(f"wrote {OUT_XML} ({OUT_XML.stat().st_size/1e6:.1f} MB); "
          f"lengths updated: {nlen}; changelog rows {len(log)} "
          f"({time.time()-t0:.0f}s)")


# ------------------------------------------------------------ step: collapse

COLLAPSE_LOG = C.WORK / "osm_collapse_changelog.csv"


def step_collapse(con, src=None, dst=None):
    """merge the nodes the fit collapsed and drop the pipes between them.

    step_write pulls nodes onto the OSM line. When the two ends of a short
    connector land on the same point, the pipe between them has no length left
    and SimEdit refuses the file. Two nodes at one point are one junction, so
    every such pair is merged and the degenerate pipe removed; a node pair that
    carries a valve, control valve or compressor station is never merged, since
    that would delete the element instead of the artifact. Lengths are then
    recomputed from the new coordinates with the same factor step_write used.
    """
    src = src or OUT_XML
    dst = dst or src
    t0 = time.time()
    tree = ET.parse(src)
    root = tree.getroot()
    ncont, econt = root.find("NODES"), root.find("ELEMENTS")
    nel, pos = {}, {}
    for el in ncont.findall("NODE"):
        i = el.get("id")
        if not i:
            continue
        nel[i] = el
        try:
            pos[i] = (float(el.get("x")), float(el.get("y")))
        except (TypeError, ValueError):
            pass
    els = [e for e in econt.findall("ELEMENT") if e.get("id")]

    def ends(el):
        k = el.findall("NODE")
        return (k[0].get("id"), k[1].get("id")) if len(k) == 2 else None

    linked = defaultdict(set)        # ends of a non-pipe element: stay apart
    for el in els:
        e = ends(el)
        if e and el.get("type") != "pipe" and e[0] != e[1]:
            linked[e[0]].add(e[1])
            linked[e[1]].add(e[0])

    par = {i: i for i in nel}
    grp = {i: {i} for i in nel}

    def find(i):
        while par[i] != i:
            par[i] = par[par[i]]
            i = par[i]
        return i

    merged = kept_apart = 0

    def merge(a, b):
        """join two node groups unless a non-pipe element spans them"""
        nonlocal merged, kept_apart
        ra, rb = find(a), find(b)
        if ra == rb:
            return
        if any(y in linked[x] for x in grp[ra] for y in grp[rb]):
            kept_apart += 1
            return
        if len(grp[ra]) < len(grp[rb]):
            ra, rb = rb, ra
        grp[ra] |= grp[rb]
        for m in grp[rb]:
            par[m] = ra
        del grp[rb]
        merged += 1

    def flat(el):
        """length the file would store for this element, 0 if unmeasurable"""
        e = ends(el)
        if not e or e[0] not in pos or e[1] not in pos:
            return None
        return round(math.dist(pos[e[0]], pos[e[1]]) * fac, 6)

    fac = 1.0
    for _ in range(5):
        # factor of the file we are editing: length attribute per coordinate
        # unit, the same median step_write used
        s = [float(el.get("length")) / math.dist(pos[e[0]], pos[e[1]])
             for el in els for e in [ends(el)]
             if e and el.get("type") == "pipe" and e[0] in pos and e[1] in pos
             and float(el.get("length") or 0) > 0
             and math.dist(pos[e[0]], pos[e[1]]) > 1e-9]
        fac = float(np.median(s)) if s else 1.0
        before = merged
        for el in els:
            e = ends(el)
            if not e or el.get("type") != "pipe" or e[0] not in pos \
                    or e[1] not in pos or e[0] == e[1]:
                continue
            if pos[e[0]] == pos[e[1]] or (float(el.get("length") or 0) <= 0
                                          and flat(el) == 0):
                merge(e[0], e[1])
        for i, p in pos.items():
            r = find(i)
            if r != i:
                pos[i] = pos[r]
        if merged == before:
            break

    keep = {}
    for g in grp.values():
        if len(g) < 2:
            continue
        low = min(g, key=lambda i: (len(i), i))
        for m in g:
            if m != low:
                keep[m] = low
    for el in els:
        for kid in el.findall("NODE"):
            t = keep.get(kid.get("id"))
            if t:
                kid.set("id", t)

    log = [(m, "NODE", "merge", f"merged into {keep[m]}",
            "osm fit collapsed both ends of a pipe onto one point")
           for m in sorted(keep)]
    for m in keep:
        ncont.remove(nel[m])
    pipes = valves = other = 0
    for el in list(econt.findall("ELEMENT")):
        e = ends(el)
        if e and e[0] == e[1]:
            econt.remove(el)
            ty = el.get("type")
            pipes += ty == "pipe"
            valves += ty in NET_TYPES
            other += ty != "pipe" and ty not in NET_TYPES
            log.append((el.get("id"), "ELEMENT", "delete",
                        f"degenerate {ty} at node {e[0]}",
                        "its two nodes are the same junction now"))

    still = 0
    for el in econt.findall("ELEMENT"):
        e = ends(el)
        if not e or e[0] not in pos or e[1] not in pos:
            continue
        v = round(math.dist(pos[e[0]], pos[e[1]]) * fac, 6)
        if v <= 0 and el.get("type") == "pipe":
            still += 1
            econt.remove(el)
            log.append((el.get("id"), "ELEMENT", "delete",
                        "zero length after recompute",
                        "its two nodes are the same point now"))
            continue
        el.set("length", f"{v:.6f}")

    tree.write(dst, encoding="ISO-8859-1", xml_declaration=True)
    with open(COLLAPSE_LOG, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["obj_id", "obj_type", "action", "detail", "begruendung"])
        w.writerows(log)
    print(f"collapse: {merged} node pairs merged ({kept_apart} kept apart by a "
          f"non-pipe element), {len(keep)} nodes and {pipes} pipes removed "
          f"({valves} valves, {other} other elements went with them), "
          f"{still} further zero-length pipe(s) dropped, "
          f"length factor {fac:.4f} -> {dst} ({time.time()-t0:.0f}s)")


# -------------------------------------------------------------- step: verify

def step_verify(con):
    t0 = time.time()
    ok = True
    nn = ne = 0
    node_xy, elem_ends = {}, {}
    for ev, el in ET.iterparse(OUT_XML):
        if ev != "end":
            continue
        if el.tag == "NODE" and el.get("id") and el.get("x") is not None:
            nn += 1
            node_xy[int(el.get("id"))] = (float(el.get("x")), float(el.get("y")))
        elif el.tag == "ELEMENT" and el.get("id"):
            ne += 1
            ks = [int(k.get("id")) for k in el.findall("NODE") if k.get("id")]
            if len(ks) == 2:
                elem_ends[int(el.get("id"))] = ks
            el.clear()
    bad = [e for ks in elem_ends.values() for e in ks if e not in node_xy]
    topo, pos, _ = _topo_nodes()
    n0 = len(pos)
    e0 = topo.execute("select count(*) from elements where topology='CH4'").fetchone()[0]
    ni = con.execute("select count(*) from inserts").fetchone()[0]
    # step_collapse merges coincident nodes and drops the pipes between them,
    # so the expected file is smaller than the source by exactly its changelog
    merged = dele = 0
    if COLLAPSE_LOG.exists():
        with open(COLLAPSE_LOG, newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                merged += r["action"] == "merge" and r["obj_type"] == "NODE"
                dele += r["action"] == "delete" and r["obj_type"] == "ELEMENT"
    print(f"reparse: nodes {n0}->{nn} (planned +{ni} -{merged} merged), "
          f"elements {e0}->{ne} (+{ni} -{dele} degenerate), "
          f"dangling ends: {len(bad)}")
    ok &= not bad and nn >= n0 + ni - merged and ne >= e0 + ni - dele
    # reversibility: node_moves.old_x/old_y must equal ORIGINAL XML values
    orig_xy = {}
    want = {r[0] for r in con.execute("select node_id from node_moves")}
    for ev, el in ET.iterparse(C.CH4_XML):
        if ev == "end" and el.tag == "NODE" and el.get("id") and \
                el.get("x") is not None and int(el.get("id")) in want:
            orig_xy[int(el.get("id"))] = (float(el.get("x")), float(el.get("y")))
            el.clear()
    bad_rt = 0
    for nid, ox, oy in con.execute("select node_id, old_x, old_y from node_moves"):
        if nid not in orig_xy or math.dist(orig_xy[nid], (ox, oy)) > 0.01:
            bad_rt += 1
    print(f"reversibility: {len(want)-bad_rt}/{len(want)} move rows match "
          f"original XML (inverse restores exactly)")
    ok &= bad_rt == 0
    # independent deviation check on sampled matched segments
    pm = dict(con.execute(
        "select pm.pipe_id, pm.line_id from pipe_match pm "
        "where pm.status='matched' or (pm.status='loose' and exists "
        "(select 1 from seg_pipes sp join segments s on s.seg_id=sp.seg_id "
        "where sp.pipe_id=pm.pipe_id and s.status='loose_ok'))"))
    lines = {r[0]: _unblob(r[1]) for r in con.execute(
        "select line_id, pts from lines")}
    devs = []
    segs = [r[0] for r in con.execute("select seg_id from segments "
              "where status in ('matched','loose_ok') order by len_km desc limit 40")]
    for sid in segs:
        for pid, in con.execute("select pipe_id from seg_pipes where seg_id=?", (sid,)):
            lid = pm.get(pid)
            if lid is None or pid not in elem_ends:
                continue
            L = lines[lid]
            for k in elem_ends[pid]:
                if k in node_xy:
                    devs.append(float(np.hypot(L[:, 0] - node_xy[k][0],
                                               L[:, 1] - node_xy[k][1]).min()) / 1000)
    if devs:
        print(f"verify sample ({len(devs)} endpoints of 40 longest segments): "
              f"median dev to OSM line {np.median(devs):.2f} km, "
              f"p90 {np.percentile(devs, 90):.2f} km")
    print(f"verify ({time.time()-t0:.0f}s): {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


# ---------------------------------------------------------------- step: report

def step_report(con):
    lines_n = con.execute("select count(*), round(sum(len_km)) from lines").fetchone()
    topo, _, _ = _topo_nodes()
    lkm = dict(topo.execute("select id, length_km from elements "
                            "where topology='CH4'"))
    agg = defaultdict(lambda: [0, 0.0])
    tier_agg = defaultdict(lambda: [0, 0.0])
    amb_n = [0, 0.0]
    fit_km = 0.0
    tot_km = cov_km = 0.0
    acc_loose = {r[0] for r in con.execute(
        "select sp.pipe_id from seg_pipes sp join segments s "
        "on s.seg_id=sp.seg_id where s.status='loose_ok'")}
    for pid, tt, stt in con.execute("select pipe_id, tier, status from pipe_match"):
        a = agg[stt]
        a[0] += 1
        a[1] += lkm.get(pid) or 0
        tot_km += lkm.get(pid) or 0
        if stt == "matched":
            cov_km += lkm.get(pid) or 0
            fit_km += lkm.get(pid) or 0
            tier_agg[0][0] += 1
            tier_agg[0][1] += lkm.get(pid) or 0
        elif stt == "loose":
            cov_km += lkm.get(pid) or 0
            tier_agg[tt if tt is not None else 1][0] += 1
            tier_agg[tt if tt is not None else 1][1] += lkm.get(pid) or 0
            if pid in acc_loose:
                fit_km += lkm.get(pid) or 0
        elif stt == "ambiguous":
            cov_km += lkm.get(pid) or 0
            amb_n[0] += 1
            amb_n[1] += lkm.get(pid) or 0
    st = sorted(((k, v[0], round(v[1])) for k, v in agg.items()),
                key=lambda x: -x[2])
    seg = con.execute("select status, count(*), round(sum(len_km)) from segments "
                      "group by 1 order by 3 desc").fetchall()
    opcov = con.execute("select count(*), sum(operator is not null) from segments "
                        "where status in ('matched','loose_ok')").fetchone()
    mv = con.execute("select count(*) from node_moves").fetchone()[0]
    ins = con.execute("select count(*) from inserts").fetchone()[0]
    txt = ["# OSM rebuild report " + time.strftime("(%Y-%m-%d %H:%M)"), ""]
    txt.append(f"## Corridors (Phase 0)\n- {lines_n[0]} corridor objects, "
               f"{lines_n[1] or 0} km (TSO + UNKNOWN + OTHER ways, DSO excluded)\n")
    txt.append("## Pipe correspondence (Phase 1)")
    txt.append(f"- SEGMENT CORRESPONDENCE COVERAGE (matched + loose + ambiguous): "
               f"{cov_km:.0f} / {tot_km:.0f} km = {100 * cov_km / max(tot_km, 1):.1f}%")
    txt.append(f"- of which spatially fit-validated (matched + loose_ok): "
               f"{fit_km:.0f} km = {100 * fit_km / max(tot_km, 1):.1f}%")
    txt += [f"- tier {t}: {v[0]} pipes, {v[1]:.0f} km"
            for t, v in sorted(tier_agg.items())]
    txt.append(f"- ambiguous (corridor known, identity contested): "
               f"{amb_n[0]} pipes, {amb_n[1]:.0f} km")
    txt += [f"- {s}: {n} pipes, {km or 0} km" for s, n, km in st]
    txt.append("\n## Segments (Phase 2)")
    txt += [f"- {s}: {n} segments, {km or 0} km" for s, n, km in seg]
    txt.append(f"- matched segments with operator: {opcov[1] or 0} / {opcov[0] or 0}")
    txt.append(f"\n## Spatial fit (Phase 3)\n- nodes moved: {mv}; "
               f"nodes inserted: {ins}")
    txt.append("- flags recorded in changelog: snap_far, snap_rejected, "
               "junc_conflict, cs_no_move, loose_snapped")
    txt.append("\n## Products\n- new XML: work/EU_BASE_11_OSM1.XML "
               "(analysis product; NOT a simulation drop-in)\n- changelog: "
               "work/osm_rebuild_changelog.csv\n- sidecar: work/osm_topo.db "
               "(segments carry operator + OSM provenance)")
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text("\n".join(txt) + "\n")
    print("\n".join(txt))


# ------------------------------------------------------------------ step: viz

def _seg_color(s):
    import colorsys
    import zlib
    h = (zlib.crc32(s.encode()) * 137.508) % 360 / 360
    r, g, b = colorsys.hsv_to_rgb(h, 0.72, 0.88)
    return "#%02x%02x%02x" % (round(r * 255), round(g * 255), round(b * 255))


def _xml_pipes(path):
    node, pipes = {}, {}
    for ev, el in ET.iterparse(path):
        if ev != "end":
            continue
        if el.tag == "NODE" and el.get("id") and el.get("x") is not None:
            node[int(el.get("id"))] = (float(el.get("x")), float(el.get("y")))
        elif el.tag == "ELEMENT" and el.get("id"):
            ks = [int(k.get("id")) for k in el.findall("NODE") if k.get("id")]
            if len(ks) == 2:
                pipes[int(el.get("id"))] = ks
        if el.tag == "ELEMENT":
            el.clear()
    return node, pipes


def step_viz(con):
    t0 = time.time()
    pm = {r[0]: r for r in con.execute(
        "select pipe_id, status, tier, line_id, d_bar, cov, theta "
        "from pipe_match")}
    segof = dict(con.execute("select pipe_id, seg_id from seg_pipes"))
    segs = {r[0]: r for r in con.execute(
        "select seg_id, status, operator, country, line_id from segments")}
    lns = {r[0]: r for r in con.execute(
        "select line_id, name, operator, coalesce(cls,'TSO') from lines")}
    piece = dict(con.execute("select new_elem_id, pipe_id from inserts "
                             "where new_elem_id is not null"))
    topo, _, _ = _topo_nodes()
    info, typ = {}, {}
    for r in topo.execute("select id, country, length_km, type from elements "
                          "where topology='CH4'"):
        typ[r[0]] = r[3]
        if r[3] == "pipe":
            info[r[0]] = (r[1], r[2])
    inv = lambda x, y: [round(v, 5) for v in  # noqa: E731
                        T35.transform(x, y, direction="INVERSE")]
    onode, opipes = _xml_pipes(C.CH4_XML)
    nnode, npipes = _xml_pipes(OUT_XML)

    old_f = []
    for eid, (a, b) in opipes.items():
        if a not in onode or b not in onode:
            continue
        if eid in info:
            cc, lk = info.get(eid, (None, None))
            r = pm.get(eid)
            old_f.append({"type": "Feature", "id": eid, "geometry": {
                "type": "LineString",
                "coordinates": [inv(*onode[a]), inv(*onode[b])]},
                "properties": {"p": eid, "lk": round(lk, 1) if lk else None,
                               "cc": cc, "st": r[1] if r else None,
                               "sg": segof.get(eid)}})
        elif typ.get(eid) in NET_TYPES:
            old_f.append({"type": "Feature", "id": eid, "geometry": {
                "type": "LineString",
                "coordinates": [inv(*onode[a]), inv(*onode[b])]},
                "properties": {"p": eid, "ty": typ[eid]}})
    new_f = []
    for eid, (a, b) in npipes.items():
        if a not in nnode or b not in nnode:
            continue
        if eid not in piece and typ.get(eid) in NET_TYPES:
            new_f.append({"type": "Feature", "id": eid, "geometry": {
                "type": "LineString",
                "coordinates": [inv(*nnode[a]), inv(*nnode[b])]},
                "properties": {"p": eid, "ty": typ[eid]}})
            continue
        pid = piece.get(eid, eid)
        if pid not in info:
            continue
        r = pm.get(pid)
        st, ti, lid, dbar, cov, th = (r[1], r[2], r[3], r[4], r[5], r[6]) \
            if r else (None,) * 6
        sg = segof.get(pid)
        sinfo = segs.get(sg)
        lid2 = lid or (sinfo[4] if sinfo else None)
        ln = lns.get(lid2)
        cc, lk = info.get(pid, (None, None))
        mv = max((math.dist(nnode[n], onode[n]) if n in onode else 0
                  for n in (a, b)), default=0) / 1000
        new_f.append({"type": "Feature", "id": eid, "geometry": {
            "type": "LineString",
            "coordinates": [inv(*nnode[a]), inv(*nnode[b])]},
            "properties": {
                "p": pid, "st": st, "ti": ti, "sg": sg,
                "sgs": sinfo[1] if sinfo else None,
                "op": (sinfo[2] if sinfo else None) or (ln[1] if ln else None),
                "ln": ln[0] if ln else None, "lo": ln[1] if ln else None,
                "lc": ln[2] if ln else None,
                "db": round(dbar, 1) if dbar is not None else None,
                "cv": round(cov, 2) if cov is not None else None,
                "th": round(th) if th is not None else None,
                "lk": round(lk, 1) if lk else None, "cc": cc,
                "mv": round(mv, 2),
                "col": _seg_color(sg) if sg else "#9e9e9e"}})

    osm_f = []
    for w in json.load(gzip.open(OSM_GZ))["elements"]:
        g = w.get("geometry") or []
        if len(g) < 2:
            continue
        t = w.get("tags") or {}
        op = t.get("operator") or t.get("owner") or ""
        kmw = sum(math.hypot((b["lon"] - a["lon"]) * 70,
                             (b["lat"] - a["lat"]) * 111)
                  for a, b in zip(g, g[1:]))
        props = {"w": w["id"], "col": _seg_color(op) if op else "#bdbdbd"}
        if kmw < 0.1:
            props["tiny"] = 1
        for k in ("operator", "owner", "name", "ref", "pipeline", "country",
                  "start_date", "note"):
            if t.get(k):
                props[k] = t[k]
        osm_f.append({"type": "Feature", "id": w["id"], "geometry": {
            "type": "LineString",
            "coordinates": [[round(p["lon"], 5), round(p["lat"], 5)]
                            for p in g]},
            "properties": props})

    js = json.dumps
    VIZ_OLD.parent.mkdir(parents=True, exist_ok=True)
    VIZ_OLD.write_text(VIZ_OLD_TMPL.replace("__TITLE__", "EU gas topo: original")
                       .replace("__DATA__",
                                js(old_f, separators=(",", ":"))))
    vs = sorted(int(d[1:]) for d in os.listdir(C.TOPOLOGIES)
                if re.fullmatch(r"v\d{4}", d)) if C.TOPOLOGIES.exists() else []
    vdir = C.TOPOLOGIES / f"v{max(vs, default=0):04d}"
    vdir.mkdir(parents=True, exist_ok=True)
    viz_new = vdir / "map_new_topo.html"
    viz_new.write_text(VIZ_NEW_TMPL
                       .replace("__TITLE__", "EU gas topo: OSM-fitted")
                       .replace("__DATA__",
                                js(new_f, separators=(",", ":"))))
    viz_osm = C.ROOT / "map_osm_raw.html"
    viz_osm.write_text(VIZ_OSM_TMPL
                       .replace("__TITLE__", "OSM raw gas pipelines")
                       .replace("__DATA__", js(osm_f, separators=(",", ":"))))
    print(f"wrote {VIZ_OLD} ({VIZ_OLD.stat().st_size/1e6:.1f} MB, "
          f"{len(old_f)} features), {viz_new} "
          f"({viz_new.stat().st_size/1e6:.1f} MB, {len(new_f)} pipes) and "
          f"{viz_osm} ({viz_osm.stat().st_size/1e6:.1f} MB, "
          f"{len(osm_f)} OSM ways) ({time.time()-t0:.0f}s)")


VIZ_HEAD = r"""<!DOCTYPE html>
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
 .leaflet-tooltip{font:11px/1.4 monospace}
 .leaflet-tooltip td{padding:0 6px 0 0}
 .info{position:absolute;top:10px;left:56px;z-index:1000;background:#fff;
   padding:6px 10px;border-radius:6px;box-shadow:0 1px 4px rgba(0,0,0,.4);
   font:12px monospace}
</style></head><body><div id="map"></div>
<div class="info" id="info"></div>
<script>
const D=__DATA__;
const map=L.map('map',{preferCanvas:true}).setView([49.5,12],5);
L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png',
 {maxZoom:18,attribution:'&copy; OpenStreetMap'}).addTo(map);
const canvas=L.canvas({padding:0.4});
const SC={matched:'#009e3b',loose:'#e8a020',ambiguous:'#8e44ad',
 no_match:'#d7191c',stub:'#c8c8c8',cs_internal:'#5b8dd9'};
function row(k,v){return v==null||v===''?'':'<tr><td>'+k+
 '</td><td><b>'+v+'</b></td></tr>';}
"""

VIZ_OLD_TMPL = VIZ_HEAD + r"""
const PIPES=D.filter(f=>!f.properties.ty);
const NET=D.filter(f=>f.properties.ty);
function tip(f){const p=f.properties;
 if(p.ty)return '<table>'+row('element',p.p)+row('type',p.ty)+'</table>';
 return '<table>'+row('pipe',p.p)+row('length km',p.lk)+
 row('country',p.cc)+row('match status',p.st)+row('segment',p.sg)+
 '</table>';}
const g=L.geoJSON(PIPES,{renderer:canvas,style:{color:'#444',weight:1,
 opacity:0.55},onEachFeature:(f,l)=>l.bindTooltip(tip(f),
 {sticky:true,direction:'top'})});
const gN=L.geoJSON(NET,{renderer:canvas,style:{color:'#c0392b',weight:1.4,
 opacity:0.7},onEachFeature:(f,l)=>l.bindTooltip(tip(f),
 {sticky:true,direction:'top'})});
g.addTo(map); gN.addTo(map);
L.control.layers(null,{'pipes':g,'network elements':gN},
 {collapsed:false}).addTo(map);
const leg=L.control({position:'bottomleft'});
leg.onAdd=function(){const d=L.DomUtil.create('div','legend');
 d.innerHTML='<b>original topology</b><br><i style="background:#444"></i>'+
 'pipes<br><i style="background:#c0392b"></i>valves / compressor stations'+
 '<br>hover: id, length, country, match status';
 return d;};
leg.addTo(map);
document.getElementById('info').innerHTML=PIPES.length+' pipes + '+
 NET.length+' network elements';
</script></body></html>
"""

VIZ_NEW_TMPL = VIZ_HEAD + r"""
const PIPES=D.filter(f=>!f.properties.ty);
const NET=D.filter(f=>f.properties.ty);
const segLayers={};
function tip(f){const p=f.properties;
 if(p.ty)return '<table>'+row('element',p.p)+row('type',p.ty)+
 row('node shift km',p.mv)+'</table>';
 return '<table>'+row('pipe',p.p)+
 row('status',p.st+(p.ti!=null?' t'+p.ti:''))+row('segment',p.sg)+
 row('segment status',p.sgs)+
 row(p.st==='ambiguous'?'corridor operator (contested)':
     p.st==='loose'?'corridor operator':'operator',p.op)+
 row('OSM line',p.ln)+
 row('OSM operator',p.lo)+row('OSM class',p.lc)+row('d&#772; km',p.db)+
 row('coverage',p.cv)+row('theta&deg;',p.th)+row('length km',p.lk)+
 row('country',p.cc)+row('node shift km',p.mv)+'</table>';}
function bind(f,l){
 l.bindTooltip(tip(f),{sticky:true,direction:'top'});
 const sg=f.properties.sg;
 if(!sg)return;
 (segLayers[sg]=segLayers[sg]||[]).push(l);
 l.on('mouseover',()=>{for(const x of segLayers[sg])
   {x.setStyle({weight:5,opacity:1});x.bringToFront();}});
 l.on('mouseout',()=>{for(const x of segLayers[sg])
   x.setStyle({weight:cur(x.feature)});});
 l.on('click',()=>map.fitBounds(L.featureGroup(segLayers[sg])
   .getBounds().pad(0.25)));}
let mode='seg';
function cur(f){const p=f.properties;
 return mode==='seg'?(p.sg?2.4:1):1.8;}
function styleSeg(f){const p=f.properties;
 return {color:p.col,weight:cur(f),
  opacity:p.st==='no_match'||!p.sg?0.3:0.9};}
function styleStatus(f){const p=f.properties;
 return {color:SC[p.st]||'#9e9e9e',weight:p.st==='stub'?0.8:1.8,
  opacity:p.st==='stub'?0.4:0.85};}
const gSeg=L.geoJSON(PIPES,{renderer:canvas,style:styleSeg,
 onEachFeature:bind});
const gSt=L.geoJSON(PIPES,{renderer:canvas,style:styleStatus,
 onEachFeature:bind});
const gN=L.geoJSON(NET,{renderer:canvas,style:{color:'#c0392b',weight:1.4,
 opacity:0.7},onEachFeature:(f,l)=>l.bindTooltip(tip(f),
 {sticky:true,direction:'top'})});
gSeg.addTo(map); gN.addTo(map);
L.control.layers(null,{'by segment id':gSeg,'by match status':gSt,
 'network elements':gN},{collapsed:false}).addTo(map);
map.on('overlayadd',e=>{if(e.layer===gSt||e.layer===gSeg)
 mode=e.layer===gSt?'status':'seg';});
const leg=L.control({position:'bottomleft'});
leg.onAdd=function(){const d=L.DomUtil.create('div','legend');
 d.innerHTML='<b>match status</b><br>'+Object.entries(SC).map(
  ([k,v])=>'<i style="background:'+v+'"></i>'+k+'<br>').join('')+
 '<b>segment id</b> = hue<br><i style="background:#c0392b"></i>'+
 'valves / compressor stations<br>hover highlights the whole segment,<br>'+
 'click zooms to it';
 return d;};
leg.addTo(map);
const tot=PIPES.reduce((s,f)=>s+(f.properties.lk||0),0);
const cov=PIPES.reduce((s,f)=>s+(['matched','loose','ambiguous'].includes(
 f.properties.st)?f.properties.lk||0:0),0);
document.getElementById('info').innerHTML=PIPES.length+' pipes + '+
 NET.length+' network elements &middot; '+(tot/1000).toFixed(1)+
 'k km &middot; '+(100*cov/tot).toFixed(1)+'% correspondence';
</script></body></html>
"""

VIZ_OSM_TMPL = VIZ_HEAD + r"""
const OP=D.filter(f=>(f.properties.operator||f.properties.owner)
  &&!f.properties.tiny);
const NO=D.filter(f=>!(f.properties.operator||f.properties.owner)
  &&!f.properties.tiny);
const TNY=D.filter(f=>f.properties.tiny);
function tip(f){const p=f.properties;
 let h='<table>'+row('way',p.w);
 for(const k in p) if(k!=='w'&&k!=='col') h+=row(k,p[k]);
 return h+'</table>';}
const gO=L.geoJSON(OP,{renderer:canvas,style:f=>({color:f.properties.col,
 weight:1.2,opacity:0.8}),onEachFeature:(f,l)=>l.bindTooltip(tip(f),
 {sticky:true,direction:'top'})});
const gN=L.geoJSON(NO,{renderer:canvas,style:{color:'#bdbdbd',weight:1,
 opacity:0.6},onEachFeature:(f,l)=>l.bindTooltip(tip(f),
 {sticky:true,direction:'top'})});
const gT=L.geoJSON(TNY,{pointToLayer:(f,ll)=>L.circleMarker(ll,
  {radius:3,color:'#333',weight:1,fillColor:f.properties.col,
   fillOpacity:0.95}),onEachFeature:(f,l)=>l.bindTooltip(tip(f),
  {sticky:true,direction:'top'})});
gO.addTo(map); gN.addTo(map); gT.addTo(map);
L.control.layers(null,{'with operator':gO,'no operator':gN,
  'micro ways <100 m':gT},{collapsed:false}).addTo(map);
const leg=L.control({position:'bottomleft'});
leg.onAdd=function(){const d=L.DomUtil.create('div','legend');
 d.innerHTML='<b>raw OSM extraction</b><br>hue = operator identity<br>'+
  '<i style="background:#bdbdbd"></i>no operator tag<br>'+
  '&#9679; micro ways &lt;100 m drawn as dots<br>hover: way id + tags';
 return d;};
leg.addTo(map);
document.getElementById('info').innerHTML=D.length+' OSM ways';
</script></body></html>
"""


def run(step):
    C.WORK.mkdir(parents=True, exist_ok=True)
    con = con_db()
    steps = ["lines", "match", "segment", "fit", "write", "verify"] \
        if step == "all" else [step]
    for s in steps:
        print(f"== osm-topo {s} ==")
        {"lines": step_lines, "match": step_match, "segment": step_segment,
         "fit": step_fit, "write": step_write, "verify": step_verify,
         "collapse": step_collapse,
         "report": step_report, "viz": step_viz}[s](con)
