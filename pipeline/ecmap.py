"""Ingest EC H2 infrastructure map layers (new_sources folium HTML).

Deterministic: HTML -> GeoJSON -> registry -> h2_corr corridors (ES/PT bbox
features only). No LLM. Re-run safe (replaces prior EC-* rows).
"""
import datetime
import hashlib
import math
import json
import re
import shutil
import sqlite3

from . import config as C

HTML_NAME = "h2_infrastructure_map_commission_layers.html"
HTML_REL = "in/" + HTML_NAME
GEO_REL = "in/ec_h2_map_layers.geojson"
BBOX = (-9.5, 35.5, 3.5, 43.8)


def _parts(g):
    if not g:
        return []
    if g["type"] == "LineString":
        return [g["coordinates"]]
    if g["type"] == "MultiLineString":
        return [p for p in g["coordinates"] if len(p) >= 2]
    return []


def _in_bbox(f):
    return any(BBOX[0] < c[0] < BBOX[2] and BBOX[1] < c[1] < BBOX[3]
               for p in _parts(f.get("geometry") or {}) for c in p)


def extract():
    src = C.ROOT / "new_sources" / HTML_NAME
    s = src.read_text(encoding="utf-8", errors="replace")
    dec = json.JSONDecoder()
    feats = []
    for m in re.finditer(r"(geo_json_\w+)_add\(\{", s):
        obj, _ = dec.raw_decode(s, m.end() - 1)
        for i, f in enumerate(obj.get("features", [])):
            p = f.setdefault("properties", {})
            p["_layer"], p["_idx"] = m.group(1), i
            feats.append(f)
    if len(feats) < 100:
        raise SystemExit(f"ecmap: only {len(feats)} features extracted")
    return feats


def _sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def register():
    reg = sqlite3.connect(C.REGISTRY_DB)
    now = datetime.datetime.now(datetime.timezone.utc) \
        .strftime("%Y-%m-%dT%H:%M:%SZ")
    for rel, fmt, cc in ((HTML_REL, "html", '["EU"]'),
                         (GEO_REL, "geojson", '["ES","PT","EU"]')):
        reg.execute("insert or replace into files values(?,?,?,?,?,?,?,?,?,?)",
                    (rel, _sha(C.SOURCES / rel), fmt, 5,
                     (C.SOURCES / rel).stat().st_size, cc, '["h2"]', 0,
                     now, "EC H2 infrastructure map layers (folium export)"))
    reg.commit()
    reg.close()


def _new_rep(ty):
    t = (ty or "").lower()
    if "convers" in t or "repurp" in t:
        return "repurposed"
    if "mix" in t:
        return "mixed"
    return "new"


def _norm_name(s):
    s = re.sub(r"\(.*?\)", "", s or "")
    return re.sub(r"\s+", " ", s).strip().lower()


def _d(a, b):
    return math.hypot((a[0] - b[0]) * 70.0, (a[1] - b[1]) * 111.0)


def _plen(part):
    return sum(_d(a, b) for a, b in zip(part, part[1:]))


def _pt_seg(p, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    if dx == dy == 0:
        return _d(p, a)
    t = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy)
                     / (dx * dx + dy * dy)))
    return _d(p, (a[0] + t * dx, a[1] + t * dy))


def _simplify(part, step=5.0):
    out = [part[0]]
    for c in part[1:]:
        if _d(c, out[-1]) >= step:
            out.append(c)
    if len(out) >= 2 and _d(out[-1], part[-1]) > 1:
        out.append(part[-1])
    return out


_RANK = {"through": 0, "2031": 1, "2041": 2}


def _kept_by_project(jc):
    """EC corridors already in the register: project -> its segments and ends,
    plus the highest pid in use."""
    runs, names, mx = {}, {}, 0
    for pid, nm in jc.execute("select pid, name from h2_corr_meta "
                              "where pid like 'EC-%'"):
        names[pid] = nm
    for pid, seq, lo, la in jc.execute(
            "select pid, seq, lon, lat from h2_corr where pid like 'EC-%' "
            "order by pid, seq"):
        runs.setdefault(pid, []).append((lo, la))
        mx = max(mx, int(pid[3:]))
    kept = {}
    for pid, pts in runs.items():
        e = kept.setdefault(_norm_name(names[pid]), [[], []])
        e[0] += list(zip(pts, pts[1:]))
        if len(pts) >= 2:
            e[1].append((pts[0], pts[-1], _plen(pts)))
    return kept, mx


def corridors(append=True):
    """Register the EC map corridor parts as h2_corr corridors.

    An existing EC-* pid keeps its number: inserted corridors are named
    H2KOR<pid>-..., so renumbering them would silently point an inserted pipe
    at another project.  By default this therefore only adds what the register
    does not cover yet (pass append=False for a fresh rebuild).
    Dedup runs per project, not across all of them - the same stretch
    published under two project names is evidence for both, and dropping it
    from the second one left that project with no corridor at all."""
    gj = json.loads((C.SOURCES / GEO_REL).read_text(encoding="utf-8"))
    groups = {}
    for f in gj["features"]:
        p = f["properties"]
        nm = _norm_name(p.get("Project_Na"))
        if not nm:
            continue
        for part in _parts(f["geometry"]):
            if len(part) >= 2:
                groups.setdefault(nm, []).append(
                    (_RANK.get(str(p.get("commission_period"))[:4], 9),
                     -_plen(part), _simplify(part), p))
    jc = sqlite3.connect(C.JOINS_DB)
    if append:
        kept, prev = _kept_by_project(jc)
        n = prev + 1
    else:
        jc.execute("delete from h2_corr where pid like 'EC-%'")
        jc.execute("delete from h2_corr_meta where pid like 'EC-%'")
        kept, n = {}, 0
    added = 0
    for nm, parts in sorted(groups.items(),
                            key=lambda kv: min(x[1] for x in kv[1])):
        parts.sort()
        kept_segs, kept_ends = kept.setdefault(nm, [[], []])
        for _, _, part, p in parts:
            ln = _plen(part)
            e0, e1 = part[0], part[-1]
            if any(min(_d(e0, a), _d(e0, b)) <= 25
                   and min(_d(e1, a), _d(e1, b)) <= 25
                   or min(_d(e0, a), _d(e0, b)) <= 25
                   and min(_d(e1, a), _d(e1, b)) <= 25
                   for a, b, cl in kept_ends if ln <= 1.5 * cl):
                continue
            runs, cur = [], []
            for c in part:
                if cur and any(_pt_seg(c, a, b) <= 10 for a, b in kept_segs):
                    if len(cur) >= 2:
                        runs.append(cur)
                    cur = []
                else:
                    cur.append(c)
            if len(cur) >= 2:
                runs.append(cur)
            for run in runs:
                # 15 km used to be the floor; it silently dropped whole small
                # projects (DHUNE, Celtic Cluster), and a short published
                # corridor is still evidence for the pipes under it
                if _plen(run) < 5:
                    continue
                pid = f"EC-{n:04d}"
                for i, c in enumerate(run):
                    jc.execute("insert into h2_corr values(?,?,?,?,?)",
                               (pid, i, c[0], c[1], p.get("Project_Na")))
                jc.execute(
                    "insert or replace into h2_corr_meta "
                    "values(?,?,?,?,?,?,?,?,?,?,?)",
                    (pid, p.get("Project_Na"), None,
                     _new_rep(p.get("Project_Ty")),
                     p.get("commission_period"), None, None, len(run),
                     GEO_REL,
                     f"layer={p.get('map_layer')} idx={p.get('_idx')}",
                     json.dumps({k: v for k, v in p.items()
                                 if not k.startswith("_")},
                                ensure_ascii=False)[:600]))
                kept_segs += list(zip(run, run[1:]))
                kept_ends.append((run[0], run[-1], _plen(run)))
                n += 1
                added += 1
    jc.commit()
    jc.close()
    print(f"ecmap: {added} new EC corridor parts "
          f"({len(kept)} projects, {n} pids in use)")


def run():
    dst_html = C.SOURCES / HTML_REL
    dst_html.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(C.ROOT / "new_sources" / HTML_NAME, dst_html)
    feats = extract()
    (C.SOURCES / GEO_REL).write_text(
        json.dumps({"type": "FeatureCollection", "features": feats},
                   ensure_ascii=False), encoding="utf-8")
    print(f"ecmap: {len(feats)} features -> {GEO_REL}")
    register()
    corridors()


if __name__ == "__main__":
    run()
