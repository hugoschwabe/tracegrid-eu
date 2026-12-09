import csv
import io
import json
import os
import re
import sqlite3
import subprocess
import zipfile
import xml.etree.ElementTree as ET
from html.parser import HTMLParser

from . import config as C
from .geo import wkb_parse
from .util import sha256_file, sha256_bytes, now_iso

try:
    from tqdm import tqdm
except ImportError:
    def tqdm(x, **k):
        return x

TEXT_EXT = {".txt", ".md", ".xml", ".prj", ".cpg", ".sld", ".qml", ".py"}
SKIP_EXT = {".ds_store", ".qgz", ".qpj", ".aux.xml", ".png", ".jpg", ".jpeg",
            ".gif", ".tif", ".tiff", ".gdbtablx", ".gdbindexes", ".gdbtable",
            ".sbn", ".sbx", ".shx", ".mxi"}


def detect_tier(rel):
    ov = C.SOURCES / ".tier_overrides.json"
    if ov.exists():
        for pref, t in json.load(open(ov)).items():
            if rel.startswith(pref):
                return t
    low = "/" + rel.lower()
    for tier, keys in C.TIER_RULES:
        for k in keys:
            k = k.lower().strip()
            if re.search(r"(?<![a-z0-9])" + re.escape(k) + r"(?![a-z0-9])",
                         low):
                return tier
    return 5


def detect_countries(text_head, rel):
    hay = (rel + "\n" + text_head).lower()
    hits = []
    for cc, names in C.COUNTRIES.items():
        if cc in ("EU",):
            continue
        for nm in names.split("|"):
            if re.search(r"(?<![a-z])" + re.escape(nm.lower()) + r"(?![a-z])", hay):
                hits.append(cc)
                break
    return hits


OBJ_KEYS = {
    "compressor": ["compressor", "verdichter", "compresor", "compression"],
    "storage": ["storage", "speicher", "almacen", "ugs", "storagegeoregister"],
    "lng": ["lng"],
    "pipeline": ["pipeline", "gasoduct", "fernleitung", "netzbetreiber", "network"],
    "tpp": ["gaskraftwerk", "power plant", "centrale", "electricity"],
    "h2": ["wasserstoff", "hydrogen", "h2"],
    "biomethane": ["biomethan", "biometano", "bio-gas", "biogas"],
    "interconnector": ["interconnector", "grenzpunkt", "interkonnektor"],
}


def detect_objtypes(text_head, rel):
    hay = (rel + "\n" + text_head).lower()
    return [k for k, keys in OBJ_KEYS.items() if any(x in hay for x in keys)]


# ---------------- adapters ----------------

def mark(locator, body):
    return f"@@LOC {locator}@@\n{body}\n"


def a_pdf(path):
    try:
        out = subprocess.run(["pdftotext", "-layout", str(path), "-"],
                             capture_output=True, timeout=180)
        if out.returncode != 0:
            return None
        txt = out.stdout.decode("utf-8", "replace")
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return None
    if not txt.strip():
        return None
    parts = txt.split("\f")
    chunks = []
    for i, p in enumerate(parts, 1):
        if p.strip():
            chunks.append(mark(f"page:{i}", p.strip("\n")))
    return "".join(chunks)


def a_csv(path):
    out = []
    try:
        with open(path, newline="", encoding="utf-8", errors="replace") as f:
            for i, row in enumerate(csv.reader(f), 1):
                if not any(c.strip() for c in row):
                    continue
                line = ";".join(row)
                rh = sha256_bytes(line.encode())[:8]
                out.append(mark(f"row:{i}#{rh}", line))
    except Exception:
        return None
    return "".join(out) if out else None


def _xlsx_rows(path):
    import re as _re
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    shared = []
    with zipfile.ZipFile(path) as z:
        if "xl/sharedStrings.xml" in z.namelist():
            root = ET.fromstring(z.read("xl/sharedStrings.xml"))
            for si in root.findall("m:si", ns):
                shared.append("".join(t.text or "" for t in si.iter("{%s}t" % ns["m"])))
        sheets = sorted(n for n in z.namelist()
                        if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
        for sh in sheets[:5]:
            root = ET.fromstring(z.read(sh))
            for row in root.iter("{%s}row" % ns["m"]):
                cells = []
                for c in row.iter("{%s}c" % ns["m"]):
                    v = c.find("m:v", ns)
                    if v is None:
                        t = c.find("m:is/m:t", ns)
                        cells.append(t.text if t is not None else "")
                    elif c.get("t") == "s":
                        cells.append(shared[int(v.text)] if v.text else "")
                    else:
                        cells.append(v.text or "")
                yield sh.split("/")[-1], cells


def a_xlsx(path):
    out = []
    try:
        for sheet, cells in _xlsx_rows(path):
            line = ";".join(cells)
            if line.strip(";"):
                rh = sha256_bytes(line.encode())[:8]
                out.append(mark(f"{sheet}#row:{rh}", line))
    except Exception:
        return None
    return "".join(out) if out else None


def _geom_centroid(geom):
    pts = []
    def walk(o):
        if isinstance(o, (list, tuple)):
            if len(o) >= 2 and all(isinstance(v, (int, float)) for v in o[:2]):
                pts.append((o[0], o[1]))
            else:
                for x in o:
                    walk(x)
    walk(geom.get("coordinates") if isinstance(geom, dict) else None)
    if not pts:
        return None
    return (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))


def a_geojson(path):
    try:
        d = json.load(open(path, encoding="utf-8", errors="replace"))
    except Exception:
        return None
    out = []
    for feat in d.get("features", []):
        props = feat.get("properties", {}) or {}
        fid = props.get("id") or props.get("name") or str(len(out))
        geom = feat.get("geometry") or {}
        body = [f"name={props.get('name')}", f"country={props.get('country_code')}"]
        params = props.get("param")
        if isinstance(params, dict) and isinstance(props.get("method"), dict):
            meth = props["method"]
            raw, imp = [], []
            for k, v in params.items():
                if v is None:
                    continue
                m = str(meth.get(k, ""))
                (raw if m == "raw" else imp).append(f"{k}={v}")
            body.append("attrs(raw): " + "; ".join(raw))
            if imp:
                body.append("attrs(imputed, NOT citable evidence): " + "; ".join(imp))
        else:
            body.append(json.dumps(props, ensure_ascii=False)[:4000])
        body.append(f"geometry_type={geom.get('type')}")
        c = _geom_centroid(geom)
        if c:
            body.append(f"centroid=({c[0]:.5f},{c[1]:.5f})")
        out.append(mark(f"feature:{fid}", "\n".join(str(b) for b in body)))
    if not d.get("features") and isinstance(d, dict):
        out.append(mark("doc", json.dumps(d, ensure_ascii=False)[:20000]))
    return "".join(out) if out else None


def a_gpkg(path):
    import sqlite3 as s3
    try:
        con = s3.connect(f"file:{path}?mode=ro", uri=True)
        cur = con.cursor()
        tables = [r[0] for r in cur.execute(
            "select table_name from gpkg_contents where data_type='features'")]
        out = []
        for t in tables:
            cols = [r[1] for r in cur.execute(f'PRAGMA table_info("{t}")')]
            gcol = next((c for c in cols if c.lower() == "geom"), None)
            for row in cur.execute(f'SELECT * FROM "{t}" LIMIT 20000'):
                d = dict(zip(cols, row))
                g = d.pop(gcol, None)
                base, coords = (wkb_parse(bytes(g)) if g else (None, []))
                attrs = "; ".join(f"{k}={v}" for k, v in d.items()
                                  if v is not None and k != "id")[:3000]
                cen = ""
                if coords:
                    cx = sum(p[0] for p in coords) / len(coords)
                    cy = sum(p[1] for p in coords) / len(coords)
                    cen = f" centroid=({cx:.5f},{cy:.5f})"
                fid = d.get("id", len(out))
                out.append(mark(f"{t}#feature:{fid}",
                                f"table={t} geom={base}{cen} {attrs}"))
        con.close()
        return "".join(out) if out else None
    except Exception:
        return None


def a_shp(path):
    dbf = path.with_suffix(".dbf")
    if not dbf.exists():
        return None
    from .geo import read_dbf
    try:
        recs = read_dbf(dbf)
        out = []
        for i, r in enumerate(recs):
            line = "; ".join(f"{k}={v}" for k, v in r.items() if v not in (None, ""))[:3000]
            out.append(mark(f"feature:{i}", line))
        return "".join(out) if out else None
    except Exception:
        return None


class _Strip(HTMLParser):
    def __init__(self):
        super().__init__()
        self.buf = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self.skip:
            self.skip -= 1

    def handle_data(self, d):
        if not self.skip and d.strip():
            self.buf.append(d.strip())


def a_html(path):
    try:
        p = _Strip()
        p.feed(path.read_text(encoding="utf-8", errors="replace"))
        txt = "\n".join(p.buf)
        return mark("doc", txt[:400000]) if txt.strip() else None
    except Exception:
        return None


def a_docx(path):
    try:
        with zipfile.ZipFile(path) as z:
            xmlb = z.read("word/document.xml")
        txt = " ".join(re.findall(rb"<w:t[^>]*>([^<]*)</w:t>", xmlb))
        txt = txt.decode("utf-8", "replace")
        out = []
        paras = [p for p in txt.split(". ") if p.strip()]
        for i in range(0, len(paras), 10):
            out.append(mark(f"para:{i}", ". ".join(paras[i:i + 10])))
        return "".join(out) if out else None
    except Exception:
        return None


def a_pptx(path):
    try:
        out = []
        with zipfile.ZipFile(path) as z:
            slides = sorted(n for n in z.namelist()
                            if re.match(r"ppt/slides/slide\d+\.xml$", n))
            for s in slides:
                txt = " ".join(re.findall(rb"<a:t>([^<]*)</a:t>", z.read(s)))
                txt = txt.decode("utf-8", "replace")
                if txt.strip():
                    out.append(mark(s.split("/")[-1], txt))
        return "".join(out) if out else None
    except Exception:
        return None


def a_text(path):
    try:
        t = path.read_text(encoding="utf-8", errors="replace")
        return mark("doc", t[:400000]) if t.strip() else None
    except Exception:
        return None


def a_zip(path):
    out = []
    try:
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
            out.append(mark("manifest", "\n".join(names[:2000])))
            for n in names:
                if n.endswith((".csv", ".txt", ".md")) and z.getinfo(n).file_size < 2_000_000:
                    try:
                        body = z.read(n).decode("utf-8", "replace")
                        for i, ln in enumerate(body.splitlines()[:500]):
                            if ln.strip():
                                out.append(mark(f"zip!{n}#row:{i}", ln))
                    except Exception:
                        pass
    except Exception:
        return None
    return "".join(out) if out else None


ADAPTERS = {
    ".pdf": a_pdf, ".csv": a_csv, ".tsv": a_csv, ".xlsx": a_xlsx, ".xls": None,
    ".geojson": a_geojson, ".json": a_geojson, ".gpkg": a_gpkg, ".shp": a_shp,
    ".html": a_html, ".htm": a_html, ".docx": a_docx, ".pptx": a_pptx,
    ".zip": a_zip,
}


def adapter_for(ext):
    if ext in ADAPTERS:
        return ADAPTERS[ext]
    if ext in TEXT_EXT:
        return a_text
    return None


def run(force=False):
    C.WORK.mkdir(parents=True, exist_ok=True)
    C.TEXT.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(C.REGISTRY_DB)
    con.execute("""create table if not exists files(
        rel_path text primary key, sha256 text, format text, tier int,
        size int, countries text, objtypes text, has_text int,
        ingest_date text, notes text)""")
    con.execute("create table if not exists meta(k text primary key, v text)")
    n_new = n_txt = 0
    manifest = []
    todo = []
    for root, dirs, fnames in os.walk(C.SOURCES):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for fn in fnames:
            if fn.startswith("."):
                continue
            p = C.Path(root) / fn
            rel = str(p.relative_to(C.SOURCES))
            ext = p.suffix.lower()
            if ext in SKIP_EXT or p.stat().st_size > 80 << 20:
                continue
            todo.append((p, rel, ext))
    for p, rel, ext in tqdm(todo, desc="ingest", unit="file"):
            h = sha256_file(p)
            tpath = C.TEXT / (h + ".md")
            row = con.execute("select sha256, has_text from files where rel_path=?", (rel,)).fetchone()
            if row and row[0] == h and not force and not (row[1] and not tpath.exists()):
                manifest.append({"rel_path": rel, "sha256": h,
                                 "tier": con.execute("select tier from files where rel_path=?", (rel,)).fetchone()[0]})
                continue
            has_text = tpath.exists()
            head = ""
            if not has_text:
                ad = adapter_for(ext)
                body = ad(p) if ad else None
                if body:
                    tpath.write_text(body, encoding="utf-8")
                    has_text = True
                    n_txt += 1
            if has_text:
                head = tpath.read_text(encoding="utf-8", errors="replace")[:4000]
            tier = detect_tier(rel)
            cc = detect_countries(head, rel)
            ot = detect_objtypes(head, rel)
            con.execute("insert or replace into files values(?,?,?,?,?,?,?,?,?,?)",
                        (rel, h, ext.lstrip("."), tier, p.stat().st_size,
                         json.dumps(cc), json.dumps(ot), int(has_text), now_iso(), ""))
            manifest.append({"rel_path": rel, "sha256": h, "tier": tier})
            n_new += 1
    manifest.sort(key=lambda m: m["rel_path"])
    C.MANIFEST.write_text(json.dumps(manifest, indent=0), encoding="utf-8")
    mh = sha256_file(C.MANIFEST)
    con.execute("insert or replace into meta values('manifest_hash',?)", (mh,))
    con.commit()
    print(f"ingest: {len(manifest)} files registered ({n_new} (re)processed, "
          f"{n_txt} texts extracted), manifest_hash={mh[:16]}")

if __name__ == "__main__":
    run()
