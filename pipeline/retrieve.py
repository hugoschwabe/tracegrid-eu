import json
import os
import re
import sqlite3

from . import config as C

ATTR_TERMS = {
    "dn": ["DN", "Durchmesser", "diameter", "diametre", "diametro", "Nennweite",
           "mm", "pipe", "gasoducto", "gasleitung"],
    "project_attribution": ["hydrogen", "wasserstoff", "H2", "project", "Projekt"],
    "new_vs_repurposed": ["repurposed", "repurposed", "umgestellt", "new build",
                          "Neubau", "hydrogen", "H2"],
    "cs": ["compressor", "Verdichter", "compresion", "estacion", "compression",
           "station", "MW"],
    "ugs": ["storage", "Speicher", "almacenamiento", "underground", "GSF",
            "working gas"],
    "lng": ["LNG", "terminal", "regasification", "Floating"],
    "tpp": ["power plant", "Kraftwerk", "gas-fired", "CCGT", "capacity", "MW"],
    "ic": ["interconnector", "Grenzkopplung", "border", "connection"],
}


MARK = b"@@LOC "


def _blocks(path):
    data = path.read_bytes()
    n = len(data)
    out = []
    idx = data.find(MARK)
    if idx < 0:
        return [("@", data.decode("utf-8", "replace"), 0, n)] if data.strip() else []
    if idx > 0 and data[:idx].strip():
        out.append(("@", data[:idx].decode("utf-8", "replace"), 0, idx))
    while idx >= 0:
        nl = data.find(b"\n", idx)
        if nl < 0:
            break
        loc = data[idx + len(MARK):nl].decode("utf-8", "replace").strip()
        nxt = data.find(MARK, nl)
        end = nxt if nxt >= 0 else n
        body = data[nl + 1:end]
        if body.strip():
            out.append((loc, body.decode("utf-8", "replace"), nl + 1, len(body)))
        idx = nxt
    return out


def build(force=False):
    reg = sqlite3.connect(C.REGISTRY_DB)
    idx = sqlite3.connect(C.TEXT_IDX_DB)
    idx.execute("create table if not exists meta(key text primary key, value text)")
    done = idx.execute("select value from meta where key='built'").fetchone()
    if done and not force:
        return idx
    idx.execute("drop table if exists blocks")
    idx.execute("drop table if exists blocks_fts")
    idx.execute("""create table blocks(id integer primary key, rel text, sha text,
        locator text, tier int, cc text, start int, len int)""")
    idx.execute("""create virtual table blocks_fts using fts5(
        terms, tokenize='unicode61')""")
    n = nb = 0
    for rel, sha, tier, ccs in reg.execute(
            "select rel_path, sha256, tier, countries from files where has_text=1"):
        p = C.TEXT / (sha + ".md")
        if not p.exists():
            continue
        nb += 1
        for loc, txt, bstart, blen in _blocks(p):
            cur = idx.execute(
                "insert into blocks(rel,sha,locator,tier,cc,start,len) "
                "values(?,?,?,?,?,?,?)",
                (rel, sha, loc, tier, ccs, bstart, blen))
            idx.execute("insert into blocks_fts(rowid, terms) values(?,?)",
                        (cur.lastrowid, txt))
            n += 1
        if nb % 50 == 0:
            print(f"fts: {nb} docs, {n} blocks")
            idx.commit()
    idx.execute("insert or replace into meta values('built','1')")
    idx.commit()
    print(f"fts built: {nb} docs, {n} blocks")
    return idx


def _esc(term):
    t = re.sub(r"[^A-Za-z0-9_\-^./ ]", " ", str(term)).strip()
    t = re.sub(r"\s+", " ", t)
    return '"' + t + '"' if t else None


def _query(claims, country):
    terms = []
    for cl in claims:
        for src in (cl["obj_name"], cl["current_value"], cl["s0_result"]):
            for tok in re.findall(r"[A-Za-z][A-Za-z0-9\-_.^/]{3,}", str(src) or ""):
                if tok.upper() not in ("NONE", "PIPE", "NODE", "ELEMENT", "CH4:",
                                       "H2:", "ALIAS", "PARAMS"):
                    terms.append(tok)
        for m in re.finditer(r"->\s*(.+?)(?:\s*\[|\s*,|$)", str(cl["s0_result"]) or ""):
            terms.append(m.group(1).strip())
    for w in re.split(r"\|", C.COUNTRIES.get(country, "")):
        if len(w) > 2:
            terms.append(w)
    terms += ATTR_TERMS.get(claims[0]["bucket"], [])
    seen, uniq = set(), []
    for t in terms:
        e = _esc(t)
        if e and e not in seen:
            seen.add(e)
            uniq.append(e)
    return uniq


_GENERIC = {
    "mm", "dn", "pipe", "pipes", "h2", "ch4", "mw", "km", "bar", "gas",
    "none", "element", "alias", "params", "node", "nodes", "project",
    "projekt", "hydrogen", "wasserstoff", "pipeline", "pipelines",
    "diameter", "durchmesser", "diametre", "diametro", "nennweite",
    "compressor", "verdichter", "compression", "station", "storage",
    "speicher", "terminal", "interconnector", "border", "connection",
    "capacity", "power", "plant", "new", "build", "neubau", "mm/dn",
}


def _specific_terms(claims):
    """Object-identifying terms only: endpoint ids/names, geo filenames,
    tokens after '->' in s0_result. Generic bucket vocabulary never qualifies."""
    terms, seen = [], set()

    def add(t):
        e = _esc(t)
        if not e:
            return
        core = e.strip('"').lower()
        if core in _GENERIC or e in seen:
            return
        seen.add(e)
        terms.append(e)

    for cl in claims:
        name = str(cl["obj_name"] or "")
        for part in re.split(r"[^A-Za-z0-9\-_.]+", name):
            if len(part) >= 4 and not part.isdigit():
                add(part)
        s0 = str(cl["s0_result"] or "")
        for m in re.finditer(r"->\s*(.+?)(?:\s*\[|\s*,|$)", s0):
            add(m.group(1).strip())
        for m in re.finditer(r"[\w.\-^/ ]{6,}\.(?:geojson|csv|shp|xlsx?|pdf|json)",
                             s0, re.I):
            path = m.group(0)
            base = path.rsplit("/", 1)[-1]
            add(base)
            for stem in re.split(r"[^A-Za-z0-9]+", base.rsplit(".", 1)[0]):
                if len(stem) >= 5:
                    add(stem)
    return terms[:40]


_ATTR_KEYS = ("diameter_mm", "max_pressure_bar", "length_km", "end_year",
              "is_H_gas")


def _topo_of(cl):
    return str(cl.get("claim_id", "")).split("-")[1]


def _block_text(idx, rel, locator):
    """Original ingested block (hash + text) so citations pass the verbatim /
    manifest gates; returns (sha, tier, text) or None."""
    if idx is None:
        return None
    r = idx.execute("select sha, tier, start, len from blocks where rel=? and "
                    "locator=?", (rel, locator + "@@")).fetchone()
    if not r:
        return None
    sha, tier, start, blen = r
    try:
        with open(C.TEXT / (sha + ".md"), "rb") as f:
            f.seek(start)
            return sha, (tier or 4), f.read(blen).decode("utf-8", "replace")
    except OSError:
        return None


def _structured(jc, claims, idx=None):
    """Deterministic evidence rows from the join tables. Every row is served
    with its real ingested block (doc_hash + verbatim text) so citations can
    pass the G1 gates; rows whose block cannot be resolved are skipped."""
    out = []
    if jc is None or not claims:
        return out

    def serve(rel, locator, txt, dist=None, prov="raw", matched="structured",
              mop=None):
        blk = _block_text(idx, rel, locator)
        if not blk:
            return
        out.append({"source_id": rel, "doc_hash": blk[0], "tier": blk[1],
                    "locator": locator, "text": txt, "_matched": [matched],
                    "_structured": True, "_dist": dist, "_prov": prov,
                    "_mop": mop, "_full": blk[2]})

    bucket = claims[0].get("bucket")
    if bucket == "dn":
        for cl in claims:
            topo = _topo_of(cl)
            obj = f"{topo}:{cl['object_id']}"
            if topo == "H2":
                for r in jc.execute(
                        "select h.code, h.section, h.project, h.dn_mm, "
                        "h.pressure_bar, h.year, h.new_rep, h.maturity, "
                        "h.score, h.method, h.rel, t.locator from h2_match h "
                        "left join tyndp_sec t on t.code = h.code and "
                        "t.section = h.section where h.obj = ? and "
                        "h.method != 'spanish_map' "
                        "order by h.score desc limit 3", (obj,)):
                    code, sec, proj, dn, pr, year, nr, mat, score, m, rel, loc = r
                    if not loc:
                        continue
                    txt = (f"H2 route matched TYNDP 2024 section '{sec}' of "
                           f"project '{proj}' [{code}] (bridge {m}, score "
                           f"{score}). Nominal Diameter (mm)={dn}; Max "
                           f"Operating Pressure (bar)={pr}; Commissioning "
                           f"Year={year}; New/Repurposed={nr}; Maturity={mat}")
                    serve(rel, loc, txt, matched="tyndp-bridge")
            rows = jc.execute(
                "select ref_file, locator, dist_km, prov, attrs from "
                "route_feats where obj = ? order by dist_km limit 3",
                (obj,)).fetchall()
            seen = {r[0] for r in rows}
            low = jc.execute(
                "select ref_file, locator, dist_km, prov, attrs from "
                "route_feats where obj = ? and tier <= ? and prov != "
                "'imputed' and dist_km <= ? and json_extract(attrs,"
                "'$.pressure_bar') >= ? order by tier, dist_km limit 1",
                (obj, C.NUMERIC_MAX_TIER, C.NUMERIC_MATCH_KM,
                 C.NUMERIC_MIN_MOP)).fetchone()
            if low and low[0] not in seen:
                rows.append(low)
            for ref_file, loc, dist, prov, attrs in rows:
                a = json.loads(attrs or "{}")
                txt = (f"Object {cl['object_id']} (current value "
                       f"{cl.get('current_value')}): reference GIS segment via "
                       f"route overlay, {dist} km from midpoint. "
                       f"name={a.get('name')}, diameter_mm={a.get('dn_mm')}, "
                       f"pressure_bar={a.get('pressure_bar')}")
                serve(ref_file, loc, txt, dist=dist, prov=prov or "raw",
                      matched="route-overlay", mop=a.get("pressure_bar"))
    elif bucket in ("project_attribution", "new_vs_repurposed"):
        for cl in claims:
            obj = f"{_topo_of(cl)}:{cl['object_id']}"
            for r in jc.execute(
                    "select h.code, h.section, h.project, h.year, h.new_rep, "
                    "h.maturity, h.score, h.method, h.rel, t.locator, "
                    "t.promoter from h2_match h left join tyndp_sec t "
                    "on t.code = h.code and t.section = h.section "
                    "where h.obj = ? and h.method != 'spanish_map' "
                    "order by h.score desc limit 3", (obj,)):
                code, sec, proj, year, nr, mat, score, m, rel, loc, prom = r
                if not loc:
                    continue
                txt = (f"H2 object {cl['object_id']} matched TYNDP 2024 "
                       f"project '{proj}' [{code}], section '{sec}' (bridge "
                       f"{m}, score {score}). New/Repurposed={nr}; "
                       f"Maturity={mat}; Promoter={prom}; Commissioning "
                       f"Year={year}")
                serve(rel, loc, txt, matched="tyndp-bridge")
    elif bucket in ("cs", "ugs", "lng", "ic", "tpp"):
        for cl in claims:
            obj = f"{_topo_of(cl)}:{cl['object_id']}"
            for r in jc.execute(
                    "select ref_file, locator, name, dist_km, name_score, "
                    "prov, attrs from infra_feats where kind = ? and obj = ? "
                    "order by dist_km limit 3", (bucket, obj)):
                ref_file, loc, name, dist, ns, prov, attrs = r
                txt = (f"Reference-register candidate for object "
                       f"{cl['object_id']} (current value "
                       f"{cl.get('current_value')}): '{name}' at {dist} km, "
                       f"name_score {ns}, attrs={attrs}")
                serve(ref_file, loc, txt, dist=dist, prov=prov or "raw",
                      matched="register-overlay")
    _project_cands(jc, claims, serve)
    return out


def _project_cands(jc, claims, serve):
    """Project-directory candidates (proj_cand + projects_dedup) served with
    their extracted verbatim quote for every bucket."""
    for cl in claims:
        for r in jc.execute(
                "select p.pid, p.kind, p.name, p.operator, p.countries, "
                "p.dn_mm, p.pressure_bar, p.length_km, p.year, p.new_rep, "
                "p.status, p.quote, p.src_rel, p.locator, pc.score, "
                "pc.dist_km, pc.name_score, p.n_src "
                "from proj_cand pc join projects_dedup p using (pid) "
                "where pc.claim_id = ? order by pc.score desc limit 3",
                (cl.get("claim_id"),)).fetchall():
            (pid, kind, name, op, cc, dn, bar, km, year, nr, st, quote,
             rel, loc, score, dist, ns, nsrc) = r
            if not quote or not rel:
                continue
            attrs = ", ".join(f"{k}={v}" for k, v in (
                ("DN mm", dn), ("MOP bar", bar), ("length km", km),
                ("year", year), ("new/repurposed", nr), ("status", st))
                if v not in (None, ""))
            txt = (f"Project-directory candidate for object "
                   f"{cl['object_id']} (country {cl.get('country')}): "
                   f"'{name}' [{kind}, countries={cc}, promoter={op}, "
                   f"{attrs}, match score {score}"
                   + (f", {dist} km away" if dist is not None else "")
                   + (f", {nsrc} sources" if (nsrc or 0) > 1 else "")
                   + f"]. Quote: {quote[:400]}")
            serve(rel, loc, txt, dist=dist, matched="project-cand")


def _numeric_eligible(s):
    return (s.get("_structured") and (s.get("tier") or 9) <= C.NUMERIC_MAX_TIER
            and s.get("_prov") not in (None, "imputed")
            and s.get("_dist") is not None
            and s["_dist"] <= C.NUMERIC_MATCH_KM
            and (s.get("_mop") is None or s["_mop"] >= C.NUMERIC_MIN_MOP))


def retrieve(idx, claims, country, k=None, jc=None):
    """Gate-eligible structured rows are always served first, then the rest of
    the structured rows, then per-specific-term FTS narrative fills the
    budget (never at the expense of eligible rows)."""
    k = k or C.RETRIEVAL_K
    for cl in claims:
        cl.setdefault("country", country)
    struct = _structured(jc, claims, idx)
    elig = [s for s in struct if _numeric_eligible(s)]
    rest = [s for s in struct if not _numeric_eligible(s)]
    fts = _fts(idx, claims, country, k=max(0, k - len(struct)))
    return (elig + rest + fts)[:k]


def _fts(idx, claims, country, k=None):
    """Per-specific-term FTS queries, country-pool ranked (blocks.cc). A
    snippet is served only if it matches >=1 object-identifying term."""
    k = k or C.RETRIEVAL_K
    terms = _specific_terms(claims)
    agg = {}
    if terms:
        # pool 0: country-tagged; pool 1: untagged; pool 2: other-country
        # (kept last - cc tags are heuristic and sometimes wrong, but a match
        # on an object-identifying term is still a strong signal)
        pools = [(0, "b.cc like ?", f'%"{country}"%'),
                 (1, "b.cc = ''", None),
                 (2, "1=1", None)]
        for e in terms:
            for prank, cond, extra in pools:
                sql = ("select b.id, b.rel, b.sha, b.locator, b.tier, b.start, "
                       "b.len, bm25(blocks_fts) from blocks_fts "
                       "join blocks b on b.id = blocks_fts.rowid "
                       "where blocks_fts match ? and " + cond +
                       " order by bm25(blocks_fts) limit 10")
                args = [e] + ([extra] if extra else [])
                try:
                    rows = idx.execute(sql, args).fetchall()
                except sqlite3.OperationalError:
                    rows = []
                for bid, rel, sha, loc, tier, bstart, blen, score in rows:
                    if tier and tier > 4:
                        continue
                    a = agg.get(bid)
                    if a is None:
                        agg[bid] = a = {"tier": tier or 9, "score": score, "n": 0,
                                        "pool": prank, "matched": set(),
                                        "rel": rel, "sha": sha,
                                        "loc": loc, "start": bstart, "len": blen}
                    a["n"] += 1
                    a["pool"] = min(a["pool"], prank)
                    a["score"] = min(a["score"], score)
                    a["matched"].add(e.strip('"'))
        ranked = sorted(agg.values(),
                        key=lambda a: (-a["n"], a["pool"], a["tier"], a["score"]))
    else:
        ranked = _fallback(idx, claims, country, k)
    out = []
    for a in ranked[:k]:
        try:
            with open(C.TEXT / (a["sha"] + ".md"), "rb") as f:
                f.seek(a["start"])
                full = f.read(a["len"]).decode("utf-8", "replace")
        except OSError:
            continue
        if not full.strip():
            continue
        out.append({"source_id": a["rel"], "doc_hash": a["sha"],
                    "locator": a["loc"], "tier": a["tier"],
                    "text": full[:C.SNIPPET_MAX_CHARS],
                    "_matched": sorted(a["matched"]), "_full": full})
    return out


def _fallback(idx, claims, country, k):
    """No object-identifying terms: only serve blocks explicitly tagged with
    the claim country and matching bucket vocabulary."""
    terms = _query(claims, country)
    chunks = [terms[i:i + 24] for i in range(0, min(len(terms), 72), 24)] or [[]]
    out = []
    for chunk in chunks:
        if not chunk:
            continue
        q = " OR ".join(chunk)
        try:
            rows = idx.execute(
                "select b.id, b.rel, b.sha, b.locator, b.tier, b.start, b.len, "
                "bm25(blocks_fts) from blocks_fts "
                "join blocks b on b.id = blocks_fts.rowid "
                "where blocks_fts match ? and b.cc like ? "
                "order by bm25(blocks_fts) limit ?",
                (q, f'%"{country}"%', k)).fetchall()
        except sqlite3.OperationalError:
            rows = []
        for bid, rel, sha, loc, tier, bstart, blen, score in rows:
            if tier and tier > 4:
                continue
            out.append({"tier": tier or 9, "score": score, "n": 0,
                        "matched": set(), "rel": rel, "sha": sha, "loc": loc,
                        "start": bstart, "len": blen})
    return out


def test(shard, n=3):
    """Dry-run retrieval for a shard ('CH4/DK/dn'): show what evidence WOULD be
    served per job, without any LLM calls."""
    parts = (shard or "").split("/")
    cols = ["topology", "country", "attr_bucket"]
    where, args = [], []
    for col, val in zip(cols, parts):
        if val:
            where.append(f"{col}=?")
            args.append(val)
    filt = ("where " + " and ".join(where)) if where else ""
    cc = sqlite3.connect(C.CLAIMS_DB)
    idx = sqlite3.connect(str(C.TEXT_IDX_DB))
    jc = sqlite3.connect(C.JOINS_DB)
    qq = sqlite3.connect(C.QUEUE_DB)
    rows = qq.execute(f"select job_id, topology, country, objtype, attr_bucket, "
                      f"object_ids from jobs {filt} order by priority, job_id "
                      f"limit ?", args + [n]).fetchall()
    if not rows:
        print(f"no jobs match shard {shard!r}")
        return
    keys = ["claim_id", "object_id", "obj_kind", "obj_name", "attr",
            "current_value", "s0_join", "s0_result", "bucket"]
    for job_id, topology, country, objtype, bucket, obj_ids in rows:
        obj_ids = json.loads(obj_ids)
        q = ("select claim_id, obj_id, obj_kind, obj_name, attr, current_value, "
             "s0_join, s0_result, bucket from claims where topology=? and "
             "country=? and objtype=? and bucket=? and obj_id in (%s)" %
             ",".join("?" * len(obj_ids)))
        claims = [dict(zip(keys, r)) for r in
                  cc.execute(q, [topology, country, objtype, bucket] + obj_ids)]
        snips = retrieve(idx, claims, country, jc=jc)
        terms = _specific_terms(claims)
        ns = sum(1 for s in snips if s.get("_structured"))
        print(f"\n=== {job_id} {topology}/{country}/{bucket} "
              f"claims={len(claims)} specific_terms={len(terms)} "
              f"snippets={len(snips)} (structured={ns}, narrative={len(snips)-ns})")
        print("  terms:", ", ".join(t.strip('"') for t in terms[:12]) or "-")
        for s in snips[:10]:
            kind = "S" if s.get("_structured") else "F"
            dist = f" d{s['_dist']}km" if s.get("_dist") is not None else ""
            prov = f" {s['_prov']}" if s.get("_prov") else ""
            print(f"  [{kind} t{s['tier']}{dist}{prov}] {s['source_id']} "
                  f"@{s['locator']} matched={s['_matched']}")
            print("      " + s["text"][:200].replace("\n", " "))
        if not snips:
            print("  (no evidence served - no join hit and object ids absent "
                  "from corpus)")


if __name__ == "__main__":
    build(force=True)
