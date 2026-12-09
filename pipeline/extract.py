"""Project/asset extraction: corpus docs -> LLM entities -> joins.db `projects`.

Every kept entity carries a verbatim quote (whitespace-normalized substring of
the chunk) and a deterministic locator (the @@LOC unit containing the quote).
Resumable via `proj_jobs`. Rendering: `projlist` -> reports/projects.csv +
reports/projects/<CC>.md.
"""
import argparse
import csv
import json
import re
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from tqdm import tqdm

from . import agent, config as C
from .util import now_iso, sha256_file

KINDS = {"ch4_pipe", "h2_pipe", "cs", "ugs", "lng", "tpp", "other"}
RANGES = {"dn_mm": (40, 2000), "pressure_bar": (1, 250),
          "length_km": (0.5, 5000), "year": (1950, 2050)}
MAX_CHUNK = 40000
MAX_CHUNKS_PER_DOC = 12

SCHEMA = """
create table if not exists projects(
  pid integer primary key, kind text, name text, operator text,
  countries text, dn_mm real, pressure_bar real, length_km real,
  year integer, new_rep text, status text, route_desc text,
  src_rel text, locator text, tier integer, quote text, norm text, ts text);
create index if not exists projects_norm on projects(norm);
create index if not exists projects_kind on projects(kind);
create table if not exists proj_jobs(
  rel text primary key, sha text, status text,
  n_kept integer, n_drop integer, ts text);
create table if not exists projects_dedup(
  pid integer primary key, kind text, name text, operator text,
  countries text, dn_mm real, pressure_bar real, length_km real,
  year integer, new_rep text, status text, route_desc text,
  src_rel text, locator text, tier integer, quote text,
  n_src integer, srcs_json text, norm text, ts text);
"""

_lock = threading.Lock()
_stop = threading.Event()


def ensure_schema(db=None):
    con = sqlite3.connect(db or C.JOINS_DB)
    con.executescript(SCHEMA)
    con.commit()
    con.close()


def _norm_ws(s):
    return re.sub(r"\s+", " ", s or "").strip()


_UNIT_RE = re.compile(r"^@@LOC (\S+)@@\n", re.M)


def chunk_doc(text, max_chars=MAX_CHUNK):
    """Split @@LOC-marked text into (locator, text) units, pack into chunks."""
    units, marks = [], list(_UNIT_RE.finditer(text))
    if not marks:
        units = [("", text)]
    else:
        if marks[0].start() > 0:
            units.append(("", text[:marks[0].start()]))
        for i, m in enumerate(marks):
            end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
            units.append((m.group(1), text[m.end():end]))
    chunks, cur, cur_loc = [], [], None
    cur_len = 0
    for loc, body in units:
        if len(body) > max_chars:
            body = body[:max_chars]
        if cur and cur_len + len(body) > max_chars:
            chunks.append((cur_loc, "\n".join(cur)))
            cur, cur_len = [], 0
        if cur_loc is None or cur == []:
            cur_loc = loc
        cur.append(body)
        cur_len += len(body)
    if cur:
        chunks.append((cur_loc, "\n".join(cur)))
    # re-derive per-chunk unit map for locator resolution
    return units, chunks


def _resolve_locator(units, quote_norm):
    for loc, body in units:
        if quote_norm and quote_norm in _norm_ws(body):
            return loc
    return ""


def _num(val, lo, hi, integer=False):
    try:
        x = float(str(val).replace(",", ""))
    except (TypeError, ValueError):
        return None
    if not (lo <= x <= hi):
        return None
    return int(x) if integer else x


def _countries(val, doc_cc):
    out = []
    if isinstance(val, str):
        val = re.split(r"[^A-Za-z]+", val)
    for x in val or []:
        x = str(x).strip().upper()
        if x == "GB":
            x = "UK"
        if x in C.COUNTRIES and x not in out:
            out.append(x)
    if not out:
        out = [c for c in (doc_cc or []) if c in C.COUNTRIES]
    return out


def gate_entity(ent, chunk_norm, units, doc_rel, tier, doc_cc):
    """Return row dict or None. Deterministic checks only."""
    if not isinstance(ent, dict):
        return None
    name = _norm_ws(ent.get("name"))
    if len(name) < 3:
        return None
    quote = _norm_ws(ent.get("quote"))
    if len(quote) < 20 or quote.lower() not in chunk_norm:
        return None
    kind = ent.get("kind")
    kind = kind if kind in KINDS else "other"
    row = {
        "kind": kind, "name": name[:300],
        "operator": _norm_ws(ent.get("operator"))[:200] or None,
        "countries": _countries(ent.get("countries"), doc_cc),
        "dn_mm": _num(ent.get("dn_mm"), *RANGES["dn_mm"]),
        "pressure_bar": _num(ent.get("pressure_bar"), *RANGES["pressure_bar"]),
        "length_km": _num(ent.get("length_km"), *RANGES["length_km"]),
        "year": _num(ent.get("year"), *RANGES["year"], integer=True),
        "new_rep": (_norm_ws(ent.get("new_rep")).lower() or None),
        "status": _norm_ws(ent.get("status"))[:120] or None,
        "route_desc": _norm_ws(ent.get("route_desc"))[:500] or None,
        "quote": quote[:900],
        "locator": _resolve_locator(units, quote),
        "src_rel": doc_rel, "tier": tier,
        "norm": re.sub(r"[^a-z0-9]+", "", name.lower()),
    }
    return row


def seed_tyndp(db=None, force=False):
    """Aggregate tyndp_sec rows into projects (no LLM; quotes from blocks)."""
    ensure_schema(db)
    jdb = sqlite3.connect(db or C.JOINS_DB)
    tdb = sqlite3.connect(C.TEXT_IDX_DB)
    rdb = sqlite3.connect(C.REGISTRY_DB)
    sha_of = dict(rdb.execute("select rel_path, sha256 from files"))
    have = jdb.execute("select count(*) from projects where src_rel like 'TYNDP%'").fetchone()[0]
    if have and not force:
        print(f"tyndp seed already present ({have} rows); --force to reseed")
        return
    rows = jdb.execute(
        "select kind,code,project,section,promoter,maturity,new_rep,dn_mm,"
        "pressure_bar,year,rel,locator from tyndp_sec "
        "where project is not null and project != ''").fetchall()
    n = 0
    for kind, code, proj, sec, prom, mat, new_rep, dn, bar, yr, rel, loc in rows:
        q = tdb.execute("select sha,start,len from blocks where rel=? and locator=? "
                        "limit 1", (rel, loc)).fetchone()
        quote = ""
        if q and q[0]:
            try:
                quote = (C.TEXT / (q[0] + ".md")).read_text(
                    errors="ignore")[q[1]:q[1] + min(q[2], 800)]
            except OSError:
                quote = ""
        k = "h2_pipe" if kind == "H2T" else "other"
        nm = _norm_ws(f"{proj} {sec}").strip()
        jdb.execute(
            "insert into projects(kind,name,operator,countries,dn_mm,"
            "pressure_bar,year,new_rep,status,src_rel,locator,tier,quote,"
            "norm,ts) values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (k, nm[:300], _norm_ws(prom)[:200] or None, "EU", dn, bar, yr,
             new_rep, mat, rel, loc, 3,
             _norm_ws(quote.replace("@@LOC", ""))[:900],
             re.sub(r"[^a-z0-9]+", "", nm.lower()), now_iso()))
        n += 1
    jdb.commit()
    print(f"tyndp seed: {n} rows")


def _cc_from_text(s):
    out = []
    if not s:
        return out
    for tok in re.findall(r"\b[A-Z]{2}\b", s):
        cc = "UK" if tok == "GB" else tok
        if cc in C.COUNTRIES and cc != "EU" and cc not in out:
            out.append(cc)
    low = s.lower()
    for cc, pat in sorted(C.COUNTRIES.items(),
                          key=lambda kv: -max(len(p) for p in kv[1].split("|"))):
        if cc in ("GB", "EU"):
            continue
        for nm in pat.split("|"):
            if nm.lower() in low and cc not in out:
                out.append(cc)
                break
    return out


def backfill_countries(db=None):
    """Set projects.countries from TYNDP Annex A 'Country' field (seeds)
    and registry doc countries (extracted rows)."""
    import glob
    import openpyxl
    code_cc = {}
    for xp in glob.glob(str(C.SOURCES / "api_tyndp202*annexA*" / "*.xlsx")):
        wb = openpyxl.load_workbook(xp, read_only=True)
        if "Project Main Info" not in wb.sheetnames:
            wb.close()
            continue
        ws = wb["Project Main Info"]
        ci = ni = None
        for row in ws.iter_rows(values_only=True):
            vals = [str(v).strip() if v is not None else "" for v in row]
            if ci is None:
                if "Code" in vals and "Country" in vals:
                    ci, ni = vals.index("Code"), vals.index("Country")
                continue
            code = vals[ci] if ci < len(vals) else ""
            if code and re.match(r"^[A-Z0-9]+-[A-Z]-\d+$", code):
                ccs = _cc_from_text(vals[ni] if ni < len(vals) else "")
                if ccs:
                    code_cc[code] = ccs
        wb.close()
    jdb = sqlite3.connect(db or C.JOINS_DB)
    sec_cc = {}
    for loc, rel, code in jdb.execute("select locator, rel, code from tyndp_sec"):
        if code in code_cc:
            sec_cc[(rel, loc)] = code_cc[code]
    n_seed = 0
    for pid, rel, loc in jdb.execute(
            "select pid, src_rel, locator from projects "
            "where src_rel like 'TYNDP%'").fetchall():
        ccs = sec_cc.get((rel, loc))
        if ccs:
            jdb.execute("update projects set countries=? where pid=?",
                        (",".join(ccs), pid))
            n_seed += 1
    rdb = sqlite3.connect(C.REGISTRY_DB)
    doc_cc = {r: json.loads(c or "[]") for r, c in rdb.execute(
        "select rel_path, countries from files")}
    n_ext = 0
    for pid, rel in jdb.execute(
            "select pid, src_rel from projects "
            "where countries='' or countries is null").fetchall():
        ccs = [c for c in doc_cc.get(rel, []) if c in C.COUNTRIES and c != "EU"]
        if ccs:
            jdb.execute("update projects set countries=? where pid=?",
                        (",".join(ccs), pid))
            n_ext += 1
    jdb.commit()
    left = jdb.execute("select count(*) from projects "
                       "where countries='' or countries is null").fetchone()[0]
    eu = jdb.execute("select count(*) from projects where countries='EU'").fetchone()[0]
    print(f"backfill: seed {n_seed}, extracted {n_ext}; still EU {eu}, "
          f"empty {left}")


def pick_docs(tier_max=3, limit=0, force=False, match=None):
    rdb = sqlite3.connect(C.REGISTRY_DB)
    jdb = sqlite3.connect(C.JOINS_DB)
    done = {r[0] for r in jdb.execute(
        "select rel from proj_jobs where status='ok'")}
    rows = rdb.execute(
        "select rel_path, sha256, tier, countries from files "
        "where has_text=1 and tier<=? order by tier, length(rel_path) ",
        (tier_max,)).fetchall()
    docs, seen_sha = [], set()
    for rel, sha, tier, cc in rows:
        if rel in done and not force:
            continue
        if sha in seen_sha:
            continue
        seen_sha.add(sha)
        if not (C.TEXT / (sha + ".md")).exists():
            continue
        if rel.endswith(("meta.json", "index.html", "assets.json")):
            continue
        if match and match.lower() not in rel.lower():
            continue
        docs.append((rel, sha, tier, json.loads(cc or "[]")))
    return docs[:limit] if limit else docs


def process_doc(rel, sha, tier, doc_cc, run_dir, model=None):
    try:
        text = (C.TEXT / (sha + ".md")).read_text(errors="ignore")
    except OSError:
        return rel, "err", 0, 0
    units, chunks = chunk_doc(text)
    chunks = chunks[:MAX_CHUNKS_PER_DOC]
    kept = dropped = failed = 0
    sandbox = str(run_dir / "sandbox" / re.sub(r"[^A-Za-z0-9]+", "_", rel)[:80])
    for ci, (_loc, chunk) in enumerate(chunks):
        prompt = agent.render("extract_projects.md", {"CHUNK": chunk})
        raw, parsed = agent.call(prompt, sandbox=sandbox,
                                 required=("entities",), model=model)
        ents = (parsed or {}).get("entities") if isinstance(parsed, dict) else None
        if not isinstance(ents, list):
            ents = []
            dropped += 1
            if parsed is None:
                failed += 1
        chunk_norm = _norm_ws(chunk).lower()
        seen = set()
        for ent in ents or []:
            row = gate_entity(ent, chunk_norm, units, rel, tier, doc_cc)
            if row is None:
                dropped += 1
                continue
            key = (row["kind"], row["norm"])
            if key in seen:
                continue
            seen.add(key)
            kept += 1
            with _lock:
                con = sqlite3.connect(C.JOINS_DB)
                con.execute(
                    "insert into projects(kind,name,operator,countries,dn_mm,"
                    "pressure_bar,length_km,year,new_rep,status,route_desc,"
                    "src_rel,locator,tier,quote,norm,ts) "
                    "values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (row["kind"], row["name"], row["operator"],
                     ",".join(row["countries"]), row["dn_mm"],
                     row["pressure_bar"], row["length_km"], row["year"],
                     row["new_rep"], row["status"], row["route_desc"],
                     row["src_rel"], row["locator"], row["tier"],
                     row["quote"], row["norm"], now_iso()))
                con.commit()
                con.close()
        (run_dir / "raw").mkdir(parents=True, exist_ok=True)
        (run_dir / "raw" / f"{re.sub(r'[^A-Za-z0-9]+', '_', rel)[:80]}__c{ci}.json"
         ).write_text(raw if isinstance(raw, str) else json.dumps(raw),
                      encoding="utf-8")
    if chunks and failed == len(chunks):
        return rel, "err", kept, dropped
    return rel, "ok", kept, dropped


def run(args):
    ensure_schema()
    if args.seed:
        seed_tyndp(force=args.force)
    docs = pick_docs(args.tier, args.limit, args.force, args.match)
    if not docs:
        print("nothing to extract")
        return
    run_dir = C.RUNS / f"extract-{time.strftime('%Y%m%d-%H%M%S')}"
    run_dir.mkdir(parents=True, exist_ok=True)
    print(f"extract: {len(docs)} docs -> {run_dir}")

    def work(d):
        rel, sha, tier, cc = d
        r, st, k, dr = process_doc(rel, sha, tier, cc, run_dir,
                                   model=getattr(args, "model", None) or None)
        with _lock:
            con = sqlite3.connect(C.JOINS_DB)
            con.execute("insert or replace into proj_jobs(rel,sha,status,"
                        "n_kept,n_drop,ts) values(?,?,?,?,?,?)",
                        (rel, sha, st, k, dr, now_iso()))
            con.commit()
            con.close()
        return r, st, k, dr

    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        for rel, st, k, dr in tqdm(ex.map(work, docs), total=len(docs)):
            tqdm.write(f"{st} kept={k} drop={dr} {rel[:70]}")


def _fold_cc(s):
    out = []
    for cc in (s or "").split(","):
        cc = cc.strip()
        if cc == "GB":
            cc = "UK"
        if cc and cc not in out:
            out.append(cc)
    return out


def _mode(vals, pick_min=False):
    vals = [v for v in vals if v not in (None, "")]
    if not vals:
        return None
    if pick_min:
        return min(vals)
    cnt = {}
    for v in vals:
        cnt[v] = cnt.get(v, 0) + 1
    best = max(cnt.values())
    return min(v for v, c in cnt.items() if c == best)


def dedup_projects(db=None):
    """Merge duplicate project rows -> projects_dedup (raw table kept)."""
    con = sqlite3.connect(db or C.JOINS_DB)
    rows = con.execute(
        "select kind,name,operator,countries,dn_mm,pressure_bar,length_km,"
        "year,new_rep,status,route_desc,src_rel,locator,tier,quote,norm "
        "from projects").fetchall()
    clusters = {}
    for r in rows:
        nm = re.sub(r"(\s+None)+\s*$", "", r[1] or "").strip()
        nm = nm or r[1]
        nrm = re.sub(r"[^a-z0-9]+", "", nm.lower())
        clusters.setdefault((r[0], nrm), []).append(r[:1] + (nm,) + r[2:])
    # pass 2: containment merge (same kind, len(norm)>=12, countries overlap)
    by_kind = {}
    for (kind, norm), rs in clusters.items():
        by_kind.setdefault(kind, []).append((norm, rs))
    merged = {}
    for kind, items in by_kind.items():
        items.sort(key=lambda x: -len(x[0]))
        roots = []
        for norm, rs in items:
            ccs = set()
            for r in rs:
                ccs.update(_fold_cc(r[3]))
            tgt = None
            for rnorm, rccs in roots:
                if norm != rnorm and len(norm) >= 12 and norm in rnorm \
                        and (not ccs or not rccs or ccs & rccs):
                    tgt = rnorm
                    break
            if tgt is None:
                roots.append((norm, ccs))
                merged[(kind, norm)] = list(rs)
            else:
                merged[(kind, tgt)].extend(rs)
                merged[(kind, tgt)] = list(
                    {id(x): x for x in merged[(kind, tgt)]}.values())
    n_raw, n_p1, n_p2 = len(rows), len(clusters), len(merged)
    con.execute("delete from projects_dedup")
    try:
        con.execute("delete from sqlite_sequence where name='projects_dedup'")
    except sqlite3.OperationalError:
        pass
    for (kind, norm), rs in merged.items():
        best = sorted(rs, key=lambda r: (r[13], -len(r[14] or "")))[0]
        srcs = list(dict.fromkeys((r[11], r[12]) for r in rs))
        ccs = []
        for r in rs:
            for cc in _fold_cc(r[3]):
                if cc not in ccs:
                    ccs.append(cc)
        def num(i):
            cands = [(r[13], r[i]) for r in rs if r[i] is not None]
            if not cands:
                return None
            tmin = min(t for t, _ in cands)
            vals = sorted(v for t, v in cands if t == tmin)
            cnt = {}
            for v in vals:
                cnt[v] = cnt.get(v, 0) + 1
            top = max(cnt.values())
            return min(v for v, c in cnt.items() if c == top)
        con.execute(
            "insert into projects_dedup(kind,name,operator,countries,dn_mm,"
            "pressure_bar,length_km,year,new_rep,status,route_desc,src_rel,"
            "locator,tier,quote,n_src,srcs_json,norm,ts) "
            "values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (kind, _mode([r[1] for r in rs]), _mode([r[2] for r in rs]),
             ",".join(ccs), num(4), num(5), num(6), num(7),
             _mode([r[8] for r in rs]), _mode([r[9] for r in rs]),
             _mode([r[10] for r in rs], pick_min=False)
             or max((r[10] or "" for r in rs), key=len) or None,
             best[11], best[12], best[13], best[14], len(srcs),
             json.dumps(srcs), norm, now_iso()))
    con.commit()
    con.close()
    print(f"dedup: {n_raw} rows -> {n_p1} (kind,norm) -> {n_p2} after "
          f"containment merge")


def projlist(out_dir=None):
    con = sqlite3.connect(C.JOINS_DB)
    deduped = con.execute("select count(*) from projects_dedup").fetchone()[0]
    src_tbl = "projects_dedup" if deduped else "projects"
    rows = con.execute(
        "select kind,name,operator,countries,dn_mm,pressure_bar,length_km,"
        "year,new_rep,status,route_desc,src_rel,locator,tier,quote,"
        f"{'n_src' if deduped else 'null'} "
        f"from {src_tbl} order by name").fetchall()
    out = out_dir or (C.REPORTS / "projects")
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("*.md"):
        old.unlink()
    cols = ["kind", "name", "operator", "countries", "dn_mm", "pressure_bar",
            "length_km", "year", "new_rep", "status", "route_desc",
            "src_rel", "locator", "tier", "quote", "n_src"]
    with open(C.REPORTS / "projects.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(cols)
        w.writerows(rows)
    by_cc = {}
    for r in rows:
        for cc in _fold_cc(r[3]) or ["EU"]:
            by_cc.setdefault(cc, []).append(r)
    for cc, rs in sorted(by_cc.items()):
        lines = [f"# Project list — {cc} ({len(rs)})", ""]
        cur_kind = None
        for r in sorted(rs, key=lambda x: (x[0], x[1])):
            if r[0] != cur_kind:
                cur_kind = r[0]
                lines += [f"## {cur_kind}", ""]
            att = []
            if r[4]:
                att.append(f"DN {r[4]:.0f}")
            if r[5]:
                att.append(f"{r[5]:.0f} bar")
            if r[6]:
                att.append(f"{r[6]:.1f} km")
            if r[7]:
                att.append(f"year {r[7]}")
            if r[8]:
                att.append(r[8])
            if r[9]:
                att.append(r[9])
            lines.append(f"- **{r[1]}**" + (f" — {r[2]}" if r[2] else "") +
                         (" (" + ", ".join(str(a) for a in att) + ")" if att else ""))
            if r[10]:
                lines.append(f"  - {r[10]}")
            lines.append(f"  - src: `{r[11]}` {r[12]} (tier {r[13]}"
                         + (f", {r[15]} sources)" if r[15] and r[15] > 1 else ")"))
        (out / f"{cc}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"projlist: {len(rows)} rows, {len(by_cc)} country files -> {out}")
