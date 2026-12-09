"""Structured feature catalog: one normalized, citable row per feature/record
of every geospatial or tabular corpus source (gpkg / geojson / csv / xlsx).

Locators are computed exactly like ingest.py's adapters so every feat can be
resolved back to its ingested block (doc_hash + verbatim quote -> G1 gates).
"""
import csv
import json
import os
import re
import sqlite3

from . import config as C
from .geo import wkb_parse, to_wgs
from .util import sha256_bytes

try:
    from tqdm import tqdm
except ImportError:
    def tqdm(x, **k):
        return x

# ---------------- column aliases (normalized: lower, stripped) ----------------

DN_MM = ("dn", "dnnum", "diametermm", "durchmesser_mm", "durchmesser (mm)",
         "dn [mm]", "nominal diameter (mm)", "diameter_mm", "diameter")
DN_INCH = ("durchmesser [inch]", "ppldimension")
PRESS = ("mop", "mopnum", "maximaldruck [bar]", "maximaler betriebsdruck (bar)",
         "maximalewerkdruk", "druckniveau_bar", "arbeitdruckniveau_bar",
         "arbeitsdruck_bar", "druckbereich_bar", "mx_op_pres", "pressure",
         "max_pressure_bar", "druck", "max operating pressure (bar)")
POWER = ("power [mw]", "leistung_mw", "leistung_el_mw", "compressor power (mw)",
         "capacity_mw")
YEAR = ("startyear1", "in_service_date", "jahr", "year_commissioned",
         "start_date", "commissioning year", "inbetriebnahme",
         "commissioning_year")
NAME = ("id_name", "name", "name_p", "name_g", "pipelinename", "pplname",
        "fclname", "terminal", "sitename", "label_en", "bezeichnung")
COUNTRY = ("country", "land", "- land", "länderkürzel", "countrycode",
           "countries", "startcountry", "pays", "lieferstaat")
OPERATOR = ("operator", "betreiber", "naamexploitant", "owner", "promoter")
STATUS = ("status", "state", "betriebszustand", "statut", "pplcurrentphase")
LATC = ("lat", "latitude", "breitengrad", "breite", "lat_dd",
        "decimal latitude", "start_lat")
LONC = ("lon", "long", "longitude", "längengrad", "lon_dd",
        "decimal longitude", "start_lon")

SKIP_TABLES = ("virtuell", "catalogue", "nodes", "legend", "feedback")
SKIP_RELS = ("virtuelle", "pipeline_ende", "co2", "desktop.ini")

_CC_BY_NAME = {}
for _cc_, _names in C.COUNTRIES.items():
    _CC_BY_NAME[_cc_.lower()] = _cc_
    for _n in _names.split("|"):
        _CC_BY_NAME[_n.lower()] = _cc_


_CC_ISO3 = {"AUT": "AT", "BEL": "BE", "BGR": "BG", "BIH": "BA", "BLR": "BY",
            "CHE": "CH", "CYP": "CY", "CZE": "CZ", "DEU": "DE", "DNK": "DK",
            "ESP": "ES", "EST": "EE", "FIN": "FI", "FRA": "FR", "GBR": "GB",
            "GRC": "GR", "HRV": "HR", "HUN": "HU", "IRL": "IE", "ISL": "IS",
            "ITA": "IT", "LTU": "LT", "LUX": "LU", "LVA": "LV", "MDA": "MD",
            "MKD": "MK", "MLT": "MT", "NLD": "NL", "NOR": "NO", "POL": "PL",
            "PRT": "PT", "ROU": "RO", "RUS": "RU", "SRB": "RS", "SVK": "SK",
            "SVN": "SI", "SWE": "SE", "UKR": "UA", "XKX": "XK"}


def _cc(v):
    if v is None:
        return None
    s = str(v).strip()
    if re.fullmatch(r"[A-Za-z]{2}", s) and s.upper() in C.COUNTRIES:
        return s.upper()
    if re.fullmatch(r"[A-Za-z]{3}", s) and s.upper() in _CC_ISO3:
        return _CC_ISO3[s.upper()]
    first = re.split(r"[;,/]", s)[0].strip().lower()
    return _CC_BY_NAME.get(first)


def _num(v):
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip()
    try:
        return float(s)
    except ValueError:
        pass
    m = re.search(r"-?\d+(?:[.,]\d+)?", s)
    if not m:
        return None
    return float(m.group(0).replace(",", "."))


def _norm_cols(d):
    return {str(k).strip().lower(): v for k, v in d.items()}


def _pick(nc, keys):
    for k in keys:
        v = nc.get(k)
        if v not in (None, "", "None", "NULL", "-"):
            return v
    return None


def _dn_from(nc):
    """Nominal diameter in mm with unit resolution; None if implausible."""
    v = nc.get("diameterunits")
    for k in DN_INCH:
        x = _num(nc.get(k))
        if x:
            dn = x * 25.4
            return round(dn, 1) if 40 <= dn <= 2000 else None
    for k in DN_MM:
        x = _num(nc.get(k))
        if x is None:
            continue
        if v and "inch" in str(v).lower():
            x *= 25.4
        return round(x, 1) if 40 <= x <= 2000 else None
    return None


def _press_from(nc):
    for k in PRESS:
        x = _num(nc.get(k))
        if x is not None:
            return round(x, 1) if 1 <= x <= 250 else None
    return None


def _latlon(nc):
    """Return (lon, lat) from lat/lon columns, undoing x1000 scaling."""
    la, lo = _num(_pick(nc, LATC)), _num(_pick(nc, LONC))
    if la is None or lo is None:
        return None, None
    if abs(la) > 90 or abs(lo) > 180:
        la, lo = la / 1000.0, lo / 1000.0
    if not (-90 <= la <= 90 and -180 <= lo <= 180):
        return None, None
    return lo, la


def classify(tbl, rel):
    s = ((tbl or "") + " " + rel).lower()
    t = (tbl or "").lower()
    if any(k in s for k in SKIP_TABLES) or any(k in rel.lower() for k in SKIP_RELS):
        return "skip"
    for toks, kind in (
            (("compressor", "verdichter", "kompressor"), "cs"),
            (("lng",), "lng"),
            (("gasspeicher", "speicher", "ugs", "storage"), "ugs"),
            (("interkonnektor", "interconnector", "import_point", "grenzpunkt"), "ic"),
            (("gaskraftwerk", "kraftwerk", "tpp", "planttracker", "power plant",
              "power_plant"), "tpp"),
            (("pipeline", "pipesegment", "transmission", "pl_benelux", "fn_",
              "vn_", "buisleitung", "ziellayer", "gasleitung", "gasoduc"), "pipe"),
            (("knoten", "junction", "mr_stationen", "einspeisung", "dso_connection",
              "ausspeis", "biogas", "biomethan", "industrie"), "node"),
    ):
        if any(k in s for k in toks):
            return kind
    return "other"


def _fuel(tbl, rel, nc):
    s = ((tbl or "") + " " + rel).lower()
    if re.search(r"\bh2\b|wasserstoff|hydrogen", s):
        return "h2"
    f = nc.get("fuel") or nc.get("primary_fuel")
    if f:
        fl = str(f).lower()
        if "natural gas" in fl or fl in ("gas", "ngd"):
            return "gas"
        if "hydrogen" in fl:
            return "h2"
        return "other"
    med = nc.get("transportmedium")
    if med:
        ml = str(med).lower()
        if "h2" in ml or "wasserstoff" in ml:
            return "h2"
        if "gas" in ml:
            return "gas"
    if "ch4" in s or "erdgas" in s or "natural gas" in s:
        return "gas"
    return None


def _row_feats(kind, rel, tier, locator, d, geo=None, extra_keys=(), fid=""):
    """Build one feats tuple from a raw attribute dict (+ optional geometry)."""
    nc = _norm_cols(d)
    name = _pick(nc, NAME)
    dn = _dn_from(nc)
    pr = _press_from(nc)
    pw = _num(_pick(nc, POWER))
    if kind in ("node", "other", "skip") and not (dn or pr or pw):
        return None
    lon, lat = _latlon(nc)
    if geo is not None and geo[1]:
        lon = sum(p[0] for p in geo[1]) / len(geo[1])
        lat = sum(p[1] for p in geo[1]) / len(geo[1])
    cc = _cc(_pick(nc, COUNTRY))
    extras = {k: nc[k] for k in extra_keys if nc.get(k) not in (None, "")}
    if kind == "pipe" and not name:
        name = _pick(nc, ("segment", "id_number", "buisleidingidentificatie",
                          "identificatie", "ref"))
    length = _num(_pick(nc, ("länge [km]", "length_km", "length [km]")))
    if length is None:
        m = _num(_pick(nc, ("laenge_m", "länge (m)", "length (m)")))
        length = round(m / 1000.0, 2) if m else None
    return (kind, rel, locator, str(fid), str(name or "").strip()[:200],
            cc, _fuel(None, rel, nc), dn, pr, pw, length,
            str(_pick(nc, YEAR) or "")[:16], str(_pick(nc, OPERATOR) or "")[:120],
            str(_pick(nc, STATUS) or "")[:60], "raw",
            lon, lat, tier, json.dumps(extras, ensure_ascii=False, default=str)[:400])


# ---------------- gpkg ----------------

def _scan_gpkg_all(rel, tier):
    """Return [(feats_tuple, geo)] for all feature tables of a gpkg,
    reproducing ingest a_gpkg locator semantics."""
    p = C.SOURCES / rel
    con = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
    tables = [r[0] for r in con.execute(
        "select table_name from gpkg_contents where data_type='features'")]
    feats = []
    out_n = 0
    for t in tables:
        kind = classify(t, rel)
        cols = [r[1] for r in con.execute(f'PRAGMA table_info("{t}")')]
        gcol = next((c for c in cols if c.lower() in ("geom", "geometry")), None)
        idcol = "id" if "id" in cols else None
        srid = 4326
        if gcol:
            row = con.execute("select srs_id from gpkg_geometry_columns "
                              "where table_name=?", (t,)).fetchone()
            srid = row[0] if row else 4326
        if kind == "skip":
            out_n += con.execute(f'select count(*) from "{t}"').fetchone()[0]
            continue
        for row in con.execute(f'SELECT * FROM "{t}" LIMIT 20000'):
            d = dict(zip(cols, row))
            g = d.pop(gcol, None) if gcol else None
            fid = d.get(idcol) if idcol else out_n
            out_n += 1
            geo = None
            if g:
                rng = {4326: (-180, 180, -90, 90),
                       3035: (2e6, 5.6e6, 1.3e6, 5.6e6)}.get(srid)
                base, coords = wkb_parse(bytes(g), rng)
                if srid == 3035 and coords:
                    coords = [to_wgs(x, y) for x, y in coords]
                geo = (base, coords)
            extra = ("segmentname", "startlocation", "endlocation", "routeaccuracy",
                     "projectid", "fuel") if "gem" in t.lower() else ()
            f = _row_feats(kind, rel, tier, f"{t}#feature:{fid}", d, geo, extra, fid)
            if f:
                feats.append((f, geo))
    con.close()
    return feats


# ---------------- geojson ----------------

def _scan_geojson_all(rel, tier):
    d = json.load(open(C.SOURCES / rel, encoding="utf-8", errors="replace"))
    kind = classify("", rel)
    feats = []
    out_n = 0
    for feat in d.get("features", []):
        props = feat.get("properties", {}) or {}
        fid = props.get("id") or props.get("name") or str(out_n)
        out_n += 1
        geom = feat.get("geometry") or {}
        coords = []

        def walk(o):
            if isinstance(o, (list, tuple)):
                if len(o) >= 2 and all(isinstance(v, (int, float)) for v in o[:2]):
                    coords.append((o[0], o[1]))
                else:
                    for x in o:
                        walk(x)
        walk(geom.get("coordinates"))
        geo = (2 if len(coords) > 1 else 1, coords) if coords else None
        params, meth = props.get("param"), props.get("method")
        if isinstance(params, dict) and isinstance(meth, dict):
            dd = dict(params)
            dd["name"] = props.get("name")
            dd["country"] = props.get("country_code")
            f = _row_feats(kind or "pipe", rel, tier, f"feature:{fid}", dd, geo)
            if f:
                prov = str(meth.get("diameter_mm", "raw"))
                f = f[:14] + ("raw" if prov == "raw" else "imputed",) + f[15:]
                if params.get("is_H_gas") == 1:
                    f = f[:6] + ("gas",) + f[7:]
                feats.append((f, geo))
            continue
        f = _row_feats(kind, rel, tier, f"feature:{fid}", props, geo)
        if f:
            feats.append((f, geo))
    return feats


# ---------------- csv / xlsx ----------------

def _table_rows(rel):
    """Yield (locator, row_dict_or_None, raw_line) for csv/xlsx, mimicking
    ingest adapters (same encoding, same skip rules, same hash)."""
    p = C.SOURCES / rel
    ext = p.suffix.lower()
    if ext in (".csv", ".tsv"):
        with open(p, newline="", encoding="utf-8", errors="replace") as f:
            for i, row in enumerate(csv.reader(f), 1):
                if not any(c.strip() for c in row):
                    continue
                line = ";".join(row)
                yield f"row:{i}#{sha256_bytes(line.encode())[:8]}", row
    elif ext == ".xlsx":
        from .ingest import _xlsx_rows
        for sheet, cells in _xlsx_rows(p):
            line = ";".join(cells)
            if line.strip(";"):
                yield (f"{sheet}#row:{sha256_bytes(line.encode())[:8]}", cells)


def _scan_tabular_all(rel, tier):
    kind = classify("", rel)
    rows = list(_table_rows(rel))
    hdr_i, hdr = None, None
    for i, (loc, cells) in enumerate(rows):
        nc = {str(c).strip().lstrip("\ufeff").lower() for c in cells}
        if nc & set(LATC) and nc & set(LONC):
            hdr_i, hdr = i, [str(c).strip() for c in cells]
            break
    if hdr is None:
        return []
    feats = []
    for loc, cells in rows[hdr_i + 1:]:
        d = {hdr[j]: cells[j] for j in range(min(len(hdr), len(cells)))}
        if not any(str(v).strip() for v in d.values()):
            continue
        f = _row_feats(kind, rel, tier, loc, d)
        if f:
            feats.append((f, None))
    return feats


# ---------------- TYNDP ----------------

TYNDP_KINDS = {"H2T", "H2S", "H2E", "H2L", "H2M", "TRA", "UGS", "LNG", "RET",
               "OTH", "BIO", "Enhancers", "Enablers"}


def tyndp_sections():
    """Yield (kind, code, project, section, promoter, maturity, new_rep,
    dn_mm, press, power_mw, year, rel, locator)."""
    tdir = C.SOURCES / "TYNDP_2024_Annex_A_-_List_of_projects"
    if not tdir.exists():
        return
    for fn in sorted(os.listdir(tdir)):
        stem = fn.rsplit(".", 1)[0]
        if not fn.endswith(".csv") or stem not in TYNDP_KINDS:
            continue
        rel = f"TYNDP_2024_Annex_A_-_List_of_projects/{fn}"
        hdr, hdr_i = None, -1
        for i, (loc, cells) in enumerate(_table_rows(rel)):
            low = [str(c).strip().lstrip("\ufeff").lower() for c in cells]
            if "code" in low:
                hdr, hdr_i = low, i
                break
        if hdr is None:
            continue

        def col(cells, *names):
            for n in names:
                for j, h in enumerate(hdr):
                    if h == n and j < len(cells):
                        s = str(cells[j]).strip()
                        if s:
                            return s
            return None
        for i, (loc, cells) in enumerate(_table_rows(rel)):
            if i <= hdr_i:
                continue
            code = col(cells, "code")
            if not code or not re.match(r"^[A-Z0-9]{2,4}-[A-Z]-\d{3}$", code):
                continue
            yield (stem, code, col(cells, "project name"),
                   col(cells, "section name"), col(cells, "promoter"),
                   col(cells, "maturity status"), col(cells, "new/repurposed"),
                   _num(col(cells, "nominal diameter (mm)")),
                   _num(col(cells, "max operating pressure (bar)")),
                   _num(col(cells, "compressor power (mw)")),
                   col(cells, "commissioning year"), rel, loc)


# ---------------- build ----------------

FEAT_COLS = ("kind, rel, locator, fid, name, country, fuel, dn_mm, pressure_bar,"
             " power_mw, length_km, year, operator, status, prov, lon, lat, tier,"
             " attrs")


def build(force=False):
    con = sqlite3.connect(C.JOINS_DB)
    have = con.execute("select count(*) from sqlite_master where name='meta_cat'").fetchone()[0]
    if have and not force:
        if con.execute("select v from meta_cat where k='built'").fetchone():
            return con
    con.execute("drop table if exists feats")
    con.execute("drop table if exists feat_pts")
    con.execute("drop table if exists tyndp_sec")
    con.execute("drop table if exists meta_cat")
    con.execute("""create table feats(id integer primary key, kind text, rel text,
        locator text, fid text, name text, country text, fuel text, dn_mm real,
        pressure_bar real, power_mw real, length_km real, year text, operator text,
        status text, prov text, lon real, lat real, tier int, attrs text)""")
    con.execute("create table feat_pts(feat int, lon real, lat real)")
    con.execute("""create table tyndp_sec(kind text, code text, project text,
        section text, promoter text, maturity text, new_rep text, dn_mm real,
        pressure_bar real, power_mw real, year text, rel text, locator text,
        primary key(kind, code, section))""")
    con.execute("create table meta_cat(k text primary key, v text)")
    reg = sqlite3.connect(C.REGISTRY_DB)
    n = npts = 0
    rows = reg.execute(
        "select rel_path, format, tier from files where has_text=1 and "
        "format in ('gpkg','geojson','csv','xlsx') order by rel_path").fetchall()
    for rel, fmt, tier in tqdm(rows, desc="catalog", unit="file"):
        try:
            if fmt == "gpkg":
                got = _scan_gpkg_all(rel, tier)
            elif fmt == "geojson":
                got = _scan_geojson_all(rel, tier)
            else:
                got = _scan_tabular_all(rel, tier)
        except Exception as e:
            tqdm.write(f"catalog skip {rel}: {type(e).__name__} {e}")
            continue
        for f, geo in got:
            cur = con.execute(f"insert into feats({FEAT_COLS}) values("
                              + ",".join("?" * 19) + ")", f)
            if geo and geo[0] in (2, 3, 5, 6) and len(geo[1]) > 1:
                step = max(1, len(geo[1]) // 12)
                pts = geo[1][::step]
                con.executemany("insert into feat_pts values(?,?,?)",
                                [(cur.lastrowid, x, y) for x, y in pts])
                npts += len(pts)
            n += 1
        con.commit()
        tqdm.write(f"catalog: {rel[:70]} -> {len(got)} feats (total {n})")
    nty = 0
    for r in tyndp_sections():
        con.execute("insert or replace into tyndp_sec values("
                    + ",".join("?" * 13) + ")", r)
        nty += 1
    con.execute("insert or replace into meta_cat values('built','1')")
    con.commit()
    print(f"catalog: {n} feats ({npts} pts), {nty} TYNDP sections")
    return con


def hitrate():
    """Per-source report: feats, dn coverage, overlay coverage of CH4/H2 pipes."""
    from .geo import Grid
    con = sqlite3.connect(C.JOINS_DB)
    topo = sqlite3.connect(C.TOPOLOGY_DB)
    g = {"gas": Grid(cell_km=5), "h2": Grid(cell_km=5)}
    for fid, lon, lat, fuel in con.execute(
            "select p.feat, p.lon, p.lat, f.fuel from feat_pts p join feats f "
            "on f.id=p.feat where f.kind='pipe'"):
        g["h2" if fuel == "h2" else "gas"].add(lon, lat, fid)
    hit = {}
    for topo_name, pool in (("CH4", "gas"), ("H2", "h2")):
        tot = cov = 0
        for eid, lon, lat in topo.execute(
                "select id, mid_lon, mid_lat from elements where topology=? "
                "and type='pipe' and mid_lon is not null", (topo_name,)):
            tot += 1
            d, fid = g[pool].near(lon, lat, 5)
            if fid:
                cov += 1
        print(f"{topo_name}: {cov}/{tot} pipes within 5 km of a catalog line")
    print(f"{'source':72s} {'feats':>7s} {'dn':>6s} {'press':>6s}")
    for rel, nf, dn, pr in con.execute(
            "select rel, count(*), sum(dn_mm is not null), "
            "sum(pressure_bar is not null) from feats group by rel "
            "order by 2 desc limit 40"):
        print(f"{rel[:72]:72s} {nf:7d} {dn or 0:6d} {pr or 0:6d}")


if __name__ == "__main__":
    import os
    import sys
    if "--hitrate" in sys.argv:
        hitrate()
    else:
        build(force="--force" in sys.argv)
