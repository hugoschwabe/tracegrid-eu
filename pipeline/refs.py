"""First-hand source references for the corpus datasets used as evidence.

Citation chain: pipe -> dataset file (route_match/h2_gas_match/h2_im_match/
...) -> primary source (publisher, title, url, version). Confidence:
  A  official export itself, or embedded/structural evidence in the corpus
  B  curated mapping backed by external knowledge (no corpus evidence)
  C  no first-hand reference found - thesis remains the only citation
"""
import csv
import json
import re
import sqlite3
from . import config as C

SIDECARS = ("README", "AUTHORS", "THANKS", "LICENSE", "COPYING")

CURATED = [
    ("iggielgn", dict(title="SciGRID_gas IGGIELGN - Initiative Gas gas "
                      "infrastructure and network model",
                      domains=["opengasinfrastructure.net", "entsog.eu"],
                      publisher="Diettrich et al. / DLR, opengasinfrastructure"
                      ".net (based on ENTSOG Transparency Map)",
                      url="https://opengasinfrastructure.net", version="2020",
                      conf="A")),
    ("scigrid", dict(title="SciGRID_gas IGGIELGN", publisher="Diettrich et al."
                     " / DLR, opengasinfrastructure.net",
                     url="https://opengasinfrastructure.net", version="2020",
                     conf="A")),
    ("gem-ggit", dict(title="Global Gas Infrastructure Tracker (GGIT)",
                      domains=["gem.wiki"],
                      publisher="Global Energy Monitor",
                      url="https://globalenergymonitor.org/projects/"
                      "global-gas-infrastructure-tracker/",
                      version="2025-11", conf="A")),
    ("eu_gem_pipelines", dict(title="Global Gas Infrastructure Tracker "
                              "(extract)", publisher="Global Energy Monitor",
                              domains=["gem.wiki"],
                              url="https://globalenergymonitor.org/projects/"
                              "global-gas-infrastructure-tracker/",
                              version="2025", conf="B")),
    ("natran", dict(title="NaTran reseau de transport (open data)",
                    publisher="NaTran (ex-TIGF)", url="https://www.natran.com",
                    conf="B")),
    ("trega", dict(title="Terega reseau de transport (open data)",
                   publisher="Teréga", url="https://www.terega.fr",
                   conf="B")),
    ("teréga", dict(title="Terega reseau de transport (open data)",
                    publisher="Teréga", url="https://www.terega.fr",
                    conf="B")),
    ("osm", dict(title="OpenStreetMap (extract)",
                 publisher="OpenStreetMap contributors (ODbL)",
                 url="https://www.openstreetmap.org", conf="A", self=True)),
    ("netzwerktopologie", dict(title="OpenStreetMap (processed extract)",
                               publisher="OpenStreetMap contributors (ODbL)",
                               url="https://www.openstreetmap.org",
                               conf="B")),
    ("liander", dict(title="Liander netkaart (open data)",
                     publisher="Liander", url="https://www.liander.nl",
                     conf="B")),
    ("stedin", dict(title="Stedin netkaart (open data)", publisher="Stedin",
                    url="https://www.stedin.net", conf="B")),
    ("enduris", dict(title="Stedin/Enduris netkaart (open data)",
                     publisher="Stedin", url="https://www.stedin.net",
                     conf="B")),
    ("westlandinfra", dict(title="Westland Infra netkaart",
                           publisher="Westland Infra", conf="B")),
    ("fluxys", dict(title="Fluxys infrastructure map (open data)",
                    publisher="Fluxys", url="https://data.fluxys.com",
                    conf="B")),
    ("geobe", dict(title="geobe - National Geographic Company Belgium",
                   publisher="geobe nv", conf="B")),
    ("schultz/estland", dict(title="Gas transmission network Estonia",
                             publisher="Elering", url="https://elering.ee",
                             domains=["elering.ee"], conf="B")),
    ("schultz/litauen", dict(title="Gas transmission network Lithuania",
                             publisher="Amber Grid",
                             url="https://www.ambergrid.lt", conf="B")),
    ("schultz/lettland", dict(title="Gas transmission network Latvia",
                              publisher="Conexus", url="https://www.conexus.lv",
                              conf="B")),
    ("npd", dict(title="FactPages - field infrastructure",
                 publisher="Norwegian Petroleum Directorate (Sodir)",
                 url="https://factpages.sodir.no", conf="A")),
    ("datawcs", dict(title="DataWCS - Danish energy infrastructure data",
                     publisher="DataWCS", url="https://datawcs.dk",
                     conf="B")),
    ("spanish_h2_pipes", dict(title="EU Hydrogen Infrastructure Map "
                              "(Spain extract)",
                              publisher="European Commission", conf="B")),
    ("pl_benelux", dict(title="Niederlaendisch-belgisches Gasnetz "
                        "(these digitized from DSO GIS data)",
                        publisher="Stedin, Liander, Westland Infra, Fluxys, "
                        "geobe (DSO open data)",
                        url="https://www.stedin.net/zakelijk/open-data/"
                        "gasvervangingsdata", conf="B",
                        ev_rel="Abschlussarbeiten/Eisenhardt/"
                        "Abschlussarbeit_472381.pdf", ev_loc="page:89@@",
                        ev_quote="Waehrend der Recherche wurden fuer drei "
                        "verschiedene VNBs in den Niederlanden "
                        "GIS-Pipelinedatensaetze gefunden ... "
                        "Stedin_DSO_Netz_Nl.gpkg, Stedin_Enduris_DSO_Netz_Nl."
                        "gpkg, Liander_DSO_Netz_Nl.gpkg, Westlandinfra_DSO_"
                        "Netz_Nl.gpkg")),
    ("slowakei_tschechien_ungarn1", dict(
                        title="Gasnetz Slowakei/Tschechien/Ungarn (these "
                        "digitized from Geoportal-Karten)",
                        publisher="Rix - eigene Digitalisierung auf Basis "
                        "nationaler Geoportale (data.slovensko.sk, "
                        "geoportal.gov.cz, kozadatportal.hu)",
                        url="https://data.slovensko.sk", conf="B",
                        ev_rel="Abschlussarbeiten/Rix/Rix.pdf",
                        ev_loc="page:18@@",
                        ev_quote="Ziel dieser Arbeit ist die Erstellung "
                        "eines eigenstaendigen, GIS-basierten Datensatzes "
                        "zur Abbildung der bestehenden Gasinfrastruktur in "
                        "Ungarn, der Tschechischen Republik und der "
                        "Slowakei")),
    ("pipeline polen", dict(title="Polnisches Gasnetz (digitized from "
                            "GAZ-SYSTEM infrastructure map)",
                            publisher="Gaz-System S.A.",
                            url="https://www.gaz-system.pl", conf="B",
                            ev_rel="Abschlussarbeiten/Schultz/"
                            "Benedikt_Schultz_469944.pdf", ev_loc="page:11@@",
                            ev_quote="Transmissionssystem Karte von "
                            "GAZ-SYSTEM S.A. ... ueber andere Karten wie "
                            "OpenStreetMap und Google Maps oder Google "
                            "Earth wurden die genauen Koordinaten ermittelt")),
    ("ec_h2_map_layers", dict(title="EU hydrogen infrastructure map - "
                              "commission layers (through 2030 / 2031-2040 / "
                              "2041+)", publisher="European Commission",
                              conf="A", self=True)),
    ("tyndp", dict(title="TYNDP 2024 Annex A - List of Projects",
                   publisher="ENTSOG", url="https://www.entsog.eu",
                   conf="A", self=True)),
    ("h2inframap", dict(title="Hydrogen Infrastructure Map 2025Q4 - project "
                        "corridors and facilities (ArcGIS feature service)",
                        publisher="ENTSOG / Top Energy Infrastructure Map "
                                  "(h2inframap.eu)",
                        url="https://www.h2inframap.eu/#map",
                        version="2025Q4", conf="B", self=True)),
    ("wri_gppd", dict(title="Global Power Plant Database v1.3",
                      publisher="World Resources Institute",
                      url="http://datasets.wri.org/dataset/"
                      "globalpowerplantdatabase", version="2021", conf="A")),
]

OSM_RE = re.compile(r"osm|openstreetmap", re.I)


def _curated(rel):
    low = rel.lower()
    for token, ent in CURATED:
        if token in low:
            return ent
    if OSM_RE.search(low):
        return dict(title="OpenStreetMap (extract)",
                    publisher="OpenStreetMap contributors (ODbL)",
                    url="https://www.openstreetmap.org", conf="A")
    if "/niemann/" in low and re.search(r"_dk|dk_|danemark|denmark", low):
        return dict(title="DataWCS - Danish energy infrastructure data",
                    publisher="DataWCS", url="https://datawcs.dk", conf="B")
    if "/niemann/" in low and re.search(r"_no|norway|norge", low):
        return dict(title="FactPages - field infrastructure",
                    publisher="Norwegian Petroleum Directorate (Sodir)",
                    url="https://factpages.sodir.no", conf="A")
    return None


def _sidecar(rel):
    """P-A: README/AUTHORS/... next to the dataset -> (rel, quote)."""
    d = (C.SOURCES / rel).parent
    if not d.is_dir():  # sources that are not a file in the corpus (a web
        return None, None  # service such as h2inframap.eu)
    for p in sorted(d.iterdir()):
        if p.is_file() and p.name.upper().startswith(SIDECARS):
            try:
                txt = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            return p.relative_to(C.SOURCES).as_posix(), txt[:400].strip()
    return None, None


def _urls_in(rel, cap=3000):
    """P-B/P-A: dataset-internal URLs or NPD id columns -> (locator, quote)."""
    p = C.SOURCES / rel
    if not p.exists():
        return None, None
    try:
        if p.suffix.lower() == ".gpkg":
            con = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
            tabs = [r[0] for r in con.execute(
                "select table_name from gpkg_contents")]
            for t in tabs:
                cols = [r[1] for r in con.execute(f'pragma table_info("{t}")')]
                hit = [c for c in cols if "npdid" in c.lower()]
                if hit:
                    con.close()
                    return (f"column {hit[0]}",
                            f"table {t} has NPD id column {hit[0]}")
                for c in cols:
                    try:
                        q = con.execute(
                            f'select "{c}" from "{t}" where "{c}" like '
                            f"'http%' limit 3").fetchall()
                    except sqlite3.OperationalError:
                        continue
                    if q:
                        con.close()
                        return (f"column {c}", str(q[0][0])[:200])
            con.close()
        elif p.suffix.lower() == ".geojson":
            d = json.loads(p.read_text(encoding="utf-8", errors="replace"))
            for f in d.get("features", [])[:cap]:
                for k, v in (f.get("properties") or {}).items():
                    s = str(v)
                    if "http" in s:
                        return f"property {k}", s[:200]
        elif p.suffix.lower() == ".csv":
            with open(p, newline="", encoding="utf-8",
                      errors="replace") as fh:
                rd = csv.DictReader(fh)
                for k in rd.fieldnames or []:
                    if re.search(r"url|source|quelle|wiki", k, re.I):
                        for row in rd:
                            if "http" in str(row.get(k, "")):
                                return f"column {k}", str(row[k])[:200]
    except Exception:
        return None, None
    return None, None


def used_rels(jc):
    rels = {}
    q = ("select ref_file, count(distinct obj) from route_match group by 1")
    for r, n in jc.execute(q):
        rels[r] = rels.get(r, 0) + n
    for r, n in jc.execute("select ref_file, count(*) from h2_gas_match "
                           "group by 1"):
        rels[r] = rels.get(r, 0) + n
    for r, n in jc.execute("select ref_file, count(*) from pipe_continuation "
                           "group by 1"):
        rels[r] = rels.get(r, 0) + n
    try:  # the ENTSOG hydrogen map corroborates pipes without being a file
        n = jc.execute("select count(*) from h2_im_match").fetchone()[0]
    except sqlite3.OperationalError:
        n = 0
    if n:
        from .joins import H2IM_REL
        rels[H2IM_REL] = rels.get(H2IM_REL, 0) + n
    for r, n in jc.execute("select rel, count(*) from h2_match group by 1"):
        rels[r] = rels.get(r, 0) + n
    for r, n in jc.execute("select m.src_rel, count(*) from h2_patch p "
                           "join h2_corr_meta m using (pid) "
                           "where p.score >= 0.6 group by 1"):
        if r:
            rels[r] = rels.get(r, 0) + n
    return rels


def build():
    jc = sqlite3.connect(C.WORK / "joins.db")
    jc.execute("create table if not exists ref_source(rel text primary key,"
               " title text, publisher text, url text, version text,"
               " accessed text, confidence text, evidence_rel text,"
               " evidence_locator text, quote text, n_pipes integer)")
    rels = used_rels(jc)
    stats = {"A": 0, "B": 0, "C": 0}
    for rel, n in sorted(rels.items()):
        ent = _curated(rel) or {}
        if ent.get("ev_rel"):
            stats[ent["conf"]] += 1
            jc.execute("insert or replace into ref_source values(?,?,?,?,?,"
                       "?,?,?,?,?,?)",
                       (rel, ent["title"], ent["publisher"], ent.get("url"),
                        ent.get("version"), "2026-11-16", ent["conf"],
                        ent["ev_rel"], ent["ev_loc"], ent["ev_quote"][:400],
                        rels[rel]))
            continue
        ev_rel, ev_txt = _sidecar(rel)
        loc, quote = _urls_in(rel)
        npd = bool(loc and "npdid" in loc.lower())
        dom = bool(quote and any(
            d in quote.lower() for d in ent.get("domains", [])))
        if npd and not ent.get("publisher"):
            ent = dict(title="FactPages - field infrastructure",
                       publisher="Norwegian Petroleum Directorate (Sodir)",
                       url="https://factpages.sodir.no", conf="A")
        ev_ok = npd or bool(ev_txt) or dom or ent.get("self")
        ev_rel = ev_rel or (rel if loc else None)
        ev_loc = loc if loc else (f"file {ev_rel}" if ev_rel else None)
        quote = quote or ev_txt
        conf = "C" if not ent else (
            "A" if ent.get("conf") == "A" and (ev_ok or ent.get("self"))
            or (npd or dom) else "B")
        stats[conf] += 1
        jc.execute("insert or replace into ref_source values(?,?,?,?,?,?,?,?,?,?,"
                   "?)", (rel, ent.get("title") or rel.rsplit("/", 1)[-1],
                          ent.get("publisher"), ent.get("url"),
                          ent.get("version"), "2026-11-16", conf, ev_rel,
                          ev_loc, (quote or "")[:400], n))
    jc.commit()
    C.REPORTS.mkdir(exist_ok=True)
    out = C.REPORTS / "references.csv"
    with open(out, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["rel", "title", "publisher", "url", "version", "accessed",
                    "confidence", "evidence_rel", "evidence_locator",
                    "n_pipes"])
        for r in jc.execute("select rel,title,publisher,url,version,accessed,"
                            "confidence,evidence_rel,evidence_locator,n_pipes"
                            " from ref_source order by confidence, rel"):
            w.writerow(r)
    tot = sum(rels.values())
    ab = sum(n for r, n in rels.items() if jc.execute(
        "select confidence from ref_source where rel=?", (r,)).fetchone()[0]
        in ("A", "B"))
    print(f"refs: {len(rels)} datasets ({stats}) - A/B cover {ab}/{tot} "
          f"dataset-pipe links; wrote {out}")
