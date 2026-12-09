"""Deterministic claim -> candidate-project matching.

Scores every project (projects_dedup) against every claim using kind,
country, name similarity and geographic proximity to the project's
footprint (feats whose name matches the project). Result table:
proj_cand(claim_id, pid, ...) in joins.db, consumed by retrieve.py.
"""
import difflib
import json
import math
import re
import sqlite3

from tqdm import tqdm

from . import config as C

KIND_MAP = {
    "pipe": ("ch4_pipe", "h2_pipe"),
    "ic": ("ch4_pipe", "h2_pipe"),
    "compressor_station": ("cs",),
    "storage": ("ugs",),
    "lng": ("lng",),
    "tpp": ("tpp",),
}

GENERIC = {
    "project", "projects", "pipeline", "pipelines", "gas", "the", "and",
    "new", "section", "sections", "system", "network", "stage", "phase",
    "construction", "extension", "upgrade", "reinforcement", "terminal",
    "terminals", "storage", "underground", "compressor", "station",
    "h2", "ch4", "hydrogen", "natural", "corridor", "link", "line",
    "unit", "units", "plant", "building", "installation", "development",
    "connection", "interconnection", "interconnector", "capacity",
    "increase", "security", "supply", "market", "year", "list", "annex",
    "table", "page", "info", "main", "detail", "map", "type", "with",
    "from", "via", "north", "south", "east", "west", "national",
    "regional", "european", "tyndp", "projectcode",
}


def _tokens(name):
    return {t for t in re.findall(r"[a-z0-9]{4,}", (name or "").lower())
            if t not in GENERIC}


def _km(lon1, lat1, lon2, lat2):
    dx = (lon2 - lon1) * 111.32 * math.cos(math.radians((lat1 + lat2) / 2))
    dy = (lat2 - lat1) * 110.57
    return math.hypot(dx, dy)


def _ns(a, b):
    return difflib.SequenceMatcher(None, (a or "").lower(),
                                   (b or "").lower()).ratio()


def _has_tok(s, t):
    return re.search(r"(?<![a-z0-9])" + re.escape(t), s) is not None


def build(force=False):
    jdb = sqlite3.connect(C.JOINS_DB)
    cdb = sqlite3.connect(C.CLAIMS_DB)
    jdb.execute("create table if not exists proj_cand(claim_id text, "
                "pid integer, score real, name_score real, dist_km real, "
                "cc integer, primary key(claim_id, pid))")
    if not force and jdb.execute("select count(*) from proj_cand").fetchone()[0]:
        print("proj_cand exists; use force=True")
        return
    proj = {}
    for r in jdb.execute(
            "select pid, kind, name, operator, countries, dn_mm, "
            "pressure_bar, length_km, year, new_rep, status, tier, norm "
            "from projects_dedup").fetchall():
        proj[r[0]] = {"kind": r[1], "name": r[2], "operator": r[3],
                      "cc": {c for c in (r[4] or "").split(",") if c},
                      "dn": r[5], "mop": r[6], "km": r[7], "year": r[8],
                      "new_rep": r[9], "status": r[10], "tier": r[11],
                      "tok": _tokens(r[2]) | _tokens(r[3])}
    # --- footprints: feats whose name matches the project name ---
    postings = {}
    feats = jdb.execute("select fid, kind, name, lon, lat from feats "
                        "where kind in ('pipe','cs','ugs','lng','tpp') "
                        "and lon is not null and name is not null").fetchall()
    for fid, kind, name, lon, lat in feats:
        for t in _tokens(name):
            postings.setdefault(t, []).append(fid)
    fid_geo = {f[0]: (f[3], f[4], f[2], f[1]) for f in feats}
    cell = 1.0  # degrees
    for p in tqdm(proj.values(), desc="footprints"):
        cand = set()
        for t in p["tok"]:
            pl = postings.get(t, ())
            if len(pl) <= 1500:
                cand.update(pl)
        pts = set()
        for fid in cand:
            lon, lat, fname, fkind = fid_geo[fid]
            if fkind != p["kind"] and not (
                    fkind == "pipe" and p["kind"] in ("ch4_pipe", "h2_pipe")):
                continue
            if _ns(p["name"], fname) >= 0.55 or _tokens(p["name"]) & _tokens(fname):
                pts.add((round(lon, 4), round(lat, 4)))
        p["pts"] = list(pts)[:400]
    grid = {}
    for pid, p in proj.items():
        for lon, lat in p["pts"]:
            grid.setdefault((int(lon // cell), int(lat // cell)), []).append(
                (lon, lat, pid))

    def near_pts(lon, lat, rkm):
        out = []
        r = rkm / 111.0
        for i in range(int((lon - r) // cell), int((lon + r) // cell) + 1):
            for j in range(int((lat - r) // cell),
                           int((lat + r) // cell) + 1):
                out.extend(grid.get((i, j), ()))
        return out

    # --- object geometry ---
    tdb = sqlite3.connect(C.TOPOLOGY_DB)
    geo = {}
    for topo, tid, lon, lat in tdb.execute(
            "select topology, id, lon, lat from nodes"):
        geo[(topo, str(tid))] = (lon, lat)
    for topo, tid, lon, lat in tdb.execute(
            "select topology, id, mid_lon, mid_lat from elements"):
        geo[(topo, str(tid))] = (lon, lat)

    by_kind = {}
    for pid, p in proj.items():
        for k in (p["kind"],):
            by_kind.setdefault(k, []).append(pid)

    claims = cdb.execute(
        "select claim_id, topology, obj_id, obj_name, country, objtype, "
        "s0_result from claims where objtype in "
        "('pipe','ic','compressor_station','storage','lng','tpp')").fetchall()
    jdb.execute("delete from proj_cand")
    n = 0
    for claim_id, topo, obj_id, obj_name, ctry, objtype, s0 in tqdm(
            claims, desc="claims"):
        kinds = KIND_MAP.get(objtype)
        if not kinds:
            continue
        pt = geo.get((topo, str(obj_id)))
        cands = {}
        for k in kinds:
            for pid in by_kind.get(k, ()):
                p = proj[pid]
                cc = 1 if ctry in p["cc"] else (
                    0.5 if not p["cc"] or "EU" in p["cc"] else 0)
                if cc:
                    cands[pid] = [cc, None]
        if pt and pt[0] is not None:
            for lon, lat, pid in near_pts(pt[0], pt[1], 150):
                if pid in cands or proj[pid]["kind"] in kinds:
                    d = _km(pt[0], pt[1], lon, lat)
                    cur = cands.setdefault(pid, [
                        1 if ctry in proj[pid]["cc"] else (
                            0.5 if not proj[pid]["cc"] or "EU" in proj[pid]["cc"]
                            else 0), None])
                    if cur[1] is None or d < cur[1]:
                        cur[1] = d
        on = (obj_name or "").lower()
        scored = []
        for pid, (cc, d) in cands.items():
            p = proj[pid]
            ns = _ns(obj_name, p["name"])
            if any(_has_tok(on, t) for t in p["tok"]):
                ns = max(ns, 0.85)
            if s0:
                for t in p["tok"]:
                    if len(t) >= 6 and _has_tok(s0.lower(), t):
                        ns = max(ns, 0.6)
            g = 1.0 if d is not None and d <= 25 else (
                0.6 if d is not None and d <= 100 else (
                    0.3 if d is not None else 0.0))
            score = 0.45 * ns + 0.35 * g + 0.2 * cc
            if score >= 0.45 and (ns >= 0.5 or (d is not None and d <= 100)):
                scored.append((score, pid, ns, d, cc))
        scored.sort(reverse=True)
        for score, pid, ns, d, cc in scored[:6]:
            jdb.execute("insert or replace into proj_cand values(?,?,?,?,?,?)",
                        (claim_id, pid, round(score, 3), round(ns, 3),
                         round(d, 2) if d is not None else None, cc))
            n += 1
    jdb.commit()
    cov = jdb.execute("select count(distinct claim_id) from proj_cand").fetchone()[0]
    print(f"proj_cand: {n} rows, {cov}/{len(claims)} claims with candidates")


if __name__ == "__main__":
    build(force=True)
