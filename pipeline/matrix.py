"""country data-availability matrix: reports/matrix.html + matrix.csv

Reads claims/joins/text-index/registry read-only and summarizes, per country:
corpus coverage, claims, overlay matches and gate-eligible evidence, so a
human reviewer can see where verification data exists and where it is thin.
"""
import csv
import html
import json
import sqlite3

from . import config as C

CELLS = [("CH4", b) for b in ("dn", "cs", "ugs", "lng", "tpp", "ic")] + \
        [("H2", b) for b in ("dn", "project_attribution", "new_vs_repurposed")]
LABEL = {"dn": "dn", "cs": "cs", "ugs": "ugs", "lng": "lng", "tpp": "tpp",
         "ic": "ic", "project_attribution": "attrib",
         "new_vs_repurposed": "repurp"}
KINDS = ("cs", "ugs", "lng", "tpp", "ic")
CLAIM_ALIAS = {"EL": "GR"}


def _claim_codes(cc):
    out = [cc]
    for k, v in CLAIM_ALIAS.items():
        if v == cc:
            out.append(k)
    return out


def _ro(path):
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True)


def _cc_list(s):
    try:
        v = json.loads(s or "[]")
        return v if isinstance(v, list) else []
    except (ValueError, TypeError):
        return []


def _countries():
    tm = C.REPORTS / "synth" / "tracking_matrix.csv"
    codes = []
    if tm.exists():
        for row in csv.DictReader(open(tm, encoding="utf-8")):
            c = (row.get("country") or "").strip()
            if c and c not in codes:
                codes.append(c)
    if not codes:
        codes = sorted(C.COUNTRIES)
    return codes


def _key(carrier, bucket):
    if carrier == "CH4":
        return ("CH4", bucket)
    return ("H2", bucket)


def collect():
    cl = _ro(C.CLAIMS_DB)
    cl.execute(f"ATTACH 'file:{C.JOINS_DB}?mode=ro' AS j")
    cl.execute(f"ATTACH 'file:{C.TEXT_IDX_DB}?mode=ro' AS t")
    reg = _ro(C.REGISTRY_DB)
    tier, km = C.NUMERIC_MAX_TIER, C.NUMERIC_MATCH_KM
    elig = f"tier <= {tier} AND prov != 'imputed' AND dist_km <= {km}"

    data = {cc: {"claims": {}, "matched": {}, "eligible": {},
                 "docs": 0, "blocks": 0, "best_tier": None}
            for cc in _countries()}

    for cc, topo, bucket, n in cl.execute(
            "SELECT country, topology, bucket, COUNT(*) "
            "FROM claims GROUP BY 1,2,3"):
        d = data.get(CLAIM_ALIAS.get(cc, cc))
        if d:
            d["claims"][_key(topo, bucket)] = n

    for cc, topo, m, e in cl.execute(
            f"SELECT c.country, c.topology, COUNT(DISTINCT r.obj), "
            f"COUNT(DISTINCT CASE WHEN {elig} THEN r.obj END) "
            f"FROM j.route_feats r JOIN claims c "
            f"ON r.obj = c.topology || ':' || c.obj_id GROUP BY 1,2"):
        d = data.get(CLAIM_ALIAS.get(cc, cc))
        if d:
            d["matched"][("CH4" if topo == "CH4" else "H2", "dn")] = m
            d["eligible"][("CH4" if topo == "CH4" else "H2", "dn")] = e

    for cc, kind, m, e in cl.execute(
            f"SELECT c.country, i.kind, COUNT(DISTINCT i.obj), "
            f"COUNT(DISTINCT CASE WHEN {elig} THEN i.obj END) "
            f"FROM j.infra_feats i JOIN claims c "
            f"ON i.obj = c.topology || ':' || c.obj_id GROUP BY 1,2"):
        d = data.get(CLAIM_ALIAS.get(cc, cc))
        if d and kind in KINDS:
            d["matched"][("CH4", kind)] = m
            d["eligible"][("CH4", kind)] = e

    for cc, m in cl.execute(
            "SELECT c.country, COUNT(DISTINCT m.obj) FROM j.h2_match m "
            "JOIN claims c ON m.obj = c.topology || ':' || c.obj_id "
            "GROUP BY 1"):
        d = data.get(CLAIM_ALIAS.get(cc, cc))
        if d:
            d["h2_bridge"] = m

    for cc, n in cl.execute(
            "SELECT c.country, COUNT(DISTINCT h.h2_id) FROM j.h2_corroborated h "
            "JOIN claims c ON c.topology = 'H2' AND c.obj_id = h.h2_id "
            "GROUP BY 1"):
        d = data.get(CLAIM_ALIAS.get(cc, cc))
        if d:
            d["h2_corroborated"] = n

    for countries, has_text in reg.execute(
            "SELECT countries, has_text FROM files"):
        for cc in set(_cc_list(countries)):
            d = data.get(cc)
            if d is not None and has_text:
                d["docs"] += 1

    for cc_json, tier_v, n in cl.execute(
            "SELECT cc, tier, COUNT(*) FROM t.blocks GROUP BY 1,2"):
        for cc in set(_cc_list(cc_json)):
            d = data.get(cc)
            if d is None:
                continue
            d["blocks"] += n
            if d["best_tier"] is None or (tier_v is not None
                                          and tier_v < d["best_tier"]):
                d["best_tier"] = tier_v

    cl.close()
    reg.close()
    return data


def _status(claims, matched, eligible):
    if claims == 0:
        return "none"
    if eligible:
        return "ok"
    if matched:
        return "warn"
    return "miss"


def _corpus_status(d):
    if d["docs"] == 0:
        return "miss"
    if d["best_tier"] is not None and d["best_tier"] <= C.NUMERIC_MAX_TIER:
        return "ok"
    return "warn"


CSS = """
body{font-family:system-ui,sans-serif;margin:24px;color:#1a202c}
h1{font-size:20px} h2{font-size:15px;margin-top:28px}
table{border-collapse:collapse;font-size:12px}
th,td{border:1px solid #cbd5e0;padding:3px 7px;text-align:center}
th{background:#edf2f7;position:sticky;top:0}
td.cc{text-align:left;font-weight:600;white-space:nowrap}
.ok{background:#c6f6d5}.warn{background:#fefcbf}.miss{background:#fed7d7}
.none{background:#f1f5f9;color:#a0aec0}
.legend span{display:inline-block;padding:2px 8px;margin-right:6px;
border:1px solid #cbd5e0;font-size:12px}
details{margin-top:10px} summary{cursor:pointer;font-size:13px;
font-weight:600;margin-top:4px}
details table{margin:6px 0 14px 12px}
details td{max-width:420px;overflow:hidden;text-overflow:ellipsis;
white-space:nowrap}
.note{font-size:12px;color:#4a5568;max-width:900px}
.chip{font-size:11px;color:#4a5568;font-weight:400}
"""


def _cell(d, key):
    n = d["claims"].get(key, 0)
    m = d["matched"].get(key, 0)
    e = d["eligible"].get(key, 0)
    st = _status(n, m, e)
    if st == "none":
        return '<td class="none">&ndash;</td>'
    return (f'<td class="{st}" title="claims={n} matched={m} '
            f'eligible={e}">{m}/{e}</td>')


def _esc(v):
    return html.escape(str(v if v is not None else ""))


def _details(cl, reg, cc):
    codes = _claim_codes(cc)
    ph = ",".join("?" * len(codes))
    out = [f"<details><summary>{_esc(cc)} <span class=\"chip\">"
           f"top matches</span></summary>"]
    for topo in ("CH4", "H2"):
        rows = cl.execute(
            "SELECT c.obj_id, c.obj_name, r.ref_file, r.ref_id, r.dist_km, "
            "r.tier, r.prov, r.locator FROM j.route_feats r JOIN claims c "
            "ON r.obj = c.topology || ':' || c.obj_id "
            f"WHERE c.country IN ({ph}) AND c.topology = ? "
            "AND c.bucket = 'dn' ORDER BY r.tier, r.dist_km LIMIT 10",
            (*codes, topo)).fetchall()
        if not rows:
            continue
        out.append(f"<h4>{topo} route overlay (top 10)</h4><table><tr>"
                   "<th>obj</th><th>name</th><th>source</th><th>ref</th>"
                   "<th>km</th><th>tier</th><th>prov</th><th>locator</th></tr>")
        for r in rows:
            out.append("<tr>" + "".join(f"<td>{_esc(v)}</td>" for v in r)
                       + "</tr>")
        out.append("</table>")
    rows = cl.execute(
        "SELECT i.kind, c.obj_name, i.name, i.ref_file, i.ref_id, "
        "i.dist_km, i.tier, i.locator FROM j.infra_feats i JOIN claims c "
        f"ON i.obj = c.topology || ':' || c.obj_id "
        f"WHERE c.country IN ({ph}) ORDER BY i.kind, i.tier, i.dist_km "
        "LIMIT 30", (*codes,)).fetchall()
    if rows:
        out.append("<h4>facility matches</h4><table><tr><th>kind</th>"
                   "<th>claim</th><th>name</th><th>source</th><th>ref</th>"
                   "<th>km</th><th>tier</th><th>locator</th></tr>")
        for r in rows:
            out.append("<tr>" + "".join(f"<td>{_esc(v)}</td>" for v in r)
                       + "</tr>")
        out.append("</table>")
    rows = cl.execute(
        "SELECT c.obj_name, m.code, m.dn_mm, m.method, m.rel "
        "FROM j.h2_match m JOIN claims c "
        f"ON m.obj = c.topology || ':' || c.obj_id "
        f"WHERE c.country IN ({ph}) LIMIT 10", (*codes,)).fetchall()
    if rows:
        out.append("<h4>H2 TYNDP bridge</h4><table><tr><th>claim</th>"
                   "<th>code</th><th>dn_mm</th><th>method</th>"
                   "<th>source</th></tr>")
        for r in rows:
            out.append("<tr>" + "".join(f"<td>{_esc(v)}</td>" for v in r)
                       + "</tr>")
        out.append("</table>")
    like = f'%"{cc}"%'
    rows = reg.execute(
        "SELECT rel_path, tier, format FROM files WHERE has_text = 1 "
        "AND countries LIKE ? ORDER BY tier, rel_path LIMIT 15",
        (like,)).fetchall()
    if rows:
        out.append("<h4>corpus documents (first 15)</h4><table><tr>"
                   "<th>file</th><th>tier</th><th>fmt</th></tr>")
        for r in rows:
            out.append("<tr>" + "".join(f"<td>{_esc(v)}</td>" for v in r)
                       + "</tr>")
        out.append("</table>")
    out.append("</details>")
    return out


def _html(data, countries):
    import datetime
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    p = [f"<!doctype html><html><head><meta charset='utf-8'>"
         f"<title>Country data matrix</title><style>{CSS}</style></head>"
         f"<body><h1>Country data-availability matrix</h1>"
         f"<p class='note'>generated {stamp} from work/*.db (read-only). "
         f"Route/facility cells "
         f"show <i>matched / gate-eligible</i> claims; eligible = tier &le; "
         f"{C.NUMERIC_MAX_TIER}, prov &ne; imputed, match &le; "
         f"{C.NUMERIC_MATCH_KM:g} km. Corpus: country-tagged docs with text; "
         f"t = best tier of country-tagged blocks (EU-wide blocks without "
         f"country tag are not attributed).</p>"
         f"<div class='legend'><span class='ok'>eligible evidence</span>"
         f"<span class='warn'>matches, none eligible</span>"
         f"<span class='miss'>claims, no match</span>"
         f"<span class='none'>no claims</span></div>"]
    head = ["<table><tr><th rowspan='2'>country</th>"
            "<th colspan='2'>corpus</th>"
            "<th colspan='6'>CH4</th><th colspan='3'>H2</th>"
            "<th colspan='2'>H2 extra</th></tr><tr><th>docs</th>"
            "<th>blocks&nbsp;/&nbsp;t</th>"]
    for car in ("CH4", "H2"):
        for cb in CELLS:
            if cb[0] == car:
                head.append(f"<th>{LABEL[cb[1]]}</th>")
    head.append("<th>bridge</th><th>corrob.</th></tr>")
    p.append("".join(head))
    for cc in countries:
        d = data[cc]
        cs = _corpus_status(d)
        bt = d["best_tier"] if d["best_tier"] is not None else "&ndash;"
        p.append(f"<tr><td class='cc'>{_esc(cc)}</td>"
                 f"<td class='{cs}'>{d['docs']}</td>"
                 f"<td class='{cs}'>{d['blocks']}&nbsp;/&nbsp;{bt}</td>")
        for key in CELLS:
            p.append(_cell(d, key))
        br = d.get("h2_bridge", 0)
        co = d.get("h2_corroborated", 0)
        brst = _status(d["claims"].get(("H2", "dn"), 0), br, br)
        p.append(f"<td class='{brst}'>{br}</td><td>{co}</td></tr>")
    p.append("</table><h2>Per-country detail</h2>")

    cl = _ro(C.CLAIMS_DB)
    cl.execute(f"ATTACH 'file:{C.JOINS_DB}?mode=ro' AS j")
    reg = _ro(C.REGISTRY_DB)
    for cc in countries:
        p.extend(_details(cl, reg, cc))
    cl.close()
    reg.close()
    p.append("</body></html>")
    return "".join(p)


def _csv(data, countries):
    cols = ["country", "docs", "blocks", "best_tier"]
    for key in CELLS:
        pre = f"{key[0]}_{LABEL[key[1]]}"
        cols += [f"{pre}_claims", f"{pre}_matched", f"{pre}_eligible"]
    cols += ["h2_bridge", "h2_corroborated"]
    with open(C.REPORTS / "matrix.csv", "w", newline="",
              encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(cols)
        for cc in countries:
            d = data[cc]
            row = [cc, d["docs"], d["blocks"], d["best_tier"] or ""]
            for key in CELLS:
                row += [d["claims"].get(key, 0), d["matched"].get(key, 0),
                        d["eligible"].get(key, 0)]
            row += [d.get("h2_bridge", 0), d.get("h2_corroborated", 0)]
            w.writerow(row)


def _tracking(data, countries):
    tm = C.REPORTS / "synth" / "tracking_matrix.csv"
    if not tm.exists():
        return
    rows = list(csv.DictReader(open(tm, encoding="utf-8")))
    fields = list(rows[0].keys()) if rows else \
        ["country", "goal", "status", "best_tier_in_corpus"]
    for row in rows:
        d = data.get(row["country"])
        if not d:
            continue
        key = ("CH4", "dn")
        n, m = d["claims"].get(key, 0), d["matched"].get(key, 0)
        e = d["eligible"].get(key, 0)
        row["status"] = ("improved" if e else "partial" if m
                         else "none" if n else "not-processed")
        row["best_tier_in_corpus"] = d["best_tier"] or ""
    with open(tm, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


def run():
    data = collect()
    countries = _countries()
    (C.REPORTS).mkdir(parents=True, exist_ok=True)
    out = C.REPORTS / "matrix.html"
    out.write_text(_html(data, countries), encoding="utf-8")
    _csv(data, countries)
    _tracking(data, countries)
    ok = sum(1 for cc in countries
             if data[cc]["eligible"].get(("CH4", "dn"), 0))
    print(f"matrix -> {out} ({len(countries)} countries, "
          f"{ok} with gate-eligible CH4 dn evidence)")
