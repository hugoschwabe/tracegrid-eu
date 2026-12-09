import csv
import json
import sqlite3
import xml.etree.ElementTree as ET

from . import config as C
from .geo import CountryIndex, NutsIndex, to_wgs


def _mid(a, b):
    return ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)


def _f(v, d=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return d


def parse_xml(topo, path, con, cidx, nidx):
    nodes = {}
    elements = []
    for ev, el in ET.iterparse(path):
        if ev != "end":
            continue
        if el.tag == "NODE":
            if el.get("id") and el.get("x") is not None:
                nodes[int(el.get("id"))] = (
                    el.get("name", ""), el.get("alias", ""),
                    _f(el.get("x")), _f(el.get("y")))
                el.clear()
        elif el.tag == "ELEMENT" and el.get("id"):
            ends = [int(n.get("id")) for n in el.findall("NODE") if n.get("id")]
            elements.append((
                int(el.get("id")), el.get("name", ""), el.get("alias", ""),
                el.get("type", ""), el.get("length"), el.get("diameter"),
                el.get("roughness"), el.get("subsystem"),
                ends[0] if len(ends) > 0 else None,
                ends[1] if len(ends) > 1 else None))
            el.clear()
    print(f"{topo}: {len(nodes)} nodes, {len(elements)} elements")
    con.executemany(
        "insert or replace into nodes(topology,id,name,alias,x,y,lon,lat) "
        "values(?,?,?,?,?,?,?,?)",
        [(topo, nid, n[0], n[1], n[2], n[3], None, None) for nid, n in nodes.items()])
    con.executemany(
        "insert or replace into elements(topology,id,name,alias,type,length_km,"
        "diameter_mm,roughness,subsystem,a_node,b_node) values(?,?,?,?,?,?,?,?,?,?,?)",
        [(topo,) + e for e in elements])
    # convert coords + assign country/nuts3
    upd = []
    for nid, (name, alias, x, y) in nodes.items():
        lon, lat = to_wgs(x, y)
        cc = cidx.country(lon, lat)
        n3 = nidx.nuts3(lon, lat, cc) if cc else None
        upd.append((lon, lat, cc, n3, topo, nid))
    con.executemany("update nodes set lon=?,lat=?,country=?,nuts3=? where topology=? and id=?", upd)
    eupd = []
    for e in elements:
        eid, name, alias, typ, ln, dia, rough, ss, a, b = e
        if a in nodes and b in nodes:
            mx, my = _mid((nodes[a][2], nodes[a][3]), (nodes[b][2], nodes[b][3]))
            lon, lat = to_wgs(mx, my)
            cc = cidx.country(lon, lat)
            n3 = nidx.nuts3(lon, lat, cc) if cc else None
        else:
            lon = lat = cc = n3 = None
        eupd.append((lon, lat, cc, n3, topo, eid))
    con.executemany("update elements set mid_lon=?,mid_lat=?,country=?,nuts3=?"
                    " where topology=? and id=?", eupd)
    con.commit()


def load_node_ctx(con):
    if not C.NODE_CTX_CSV.exists():
        return
    with open(C.NODE_CTX_CSV, newline="", encoding="utf-8", errors="replace") as f:
        rd = csv.DictReader(f)
        rows = []
        for r in rd:
            rows.append(("CH4", r.get("Name") or r.get("name"), json.dumps(r, ensure_ascii=False)))
    con.executemany("insert or replace into node_ctx(topology,name,raw) values(?,?,?)", rows)
    con.commit()
    print(f"node_ctx: {len(rows)} rows")


def run():
    C.WORK.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(C.TOPOLOGY_DB)
    con.execute("""create table if not exists nodes(
        topology text, id int, name text, alias text, x real, y real,
        lon real, lat real, country text, nuts3 text,
        primary key(topology,id))""")
    con.execute("""create table if not exists elements(
        topology text, id int, name text, alias text, type text,
        length_km real, diameter_mm real, roughness real, subsystem text,
        a_node int, b_node int, mid_lon real, mid_lat real,
        country text, nuts3 text, primary key(topology,id))""")
    con.execute("""create table if not exists node_ctx(
        topology text, name text, raw text, primary key(topology,name))""")
    # node table was created with 8 cols above; ensure new cols exist
    cols = [r[1] for r in con.execute("PRAGMA table_info(nodes)")]
    for c in ("country", "nuts3"):
        if c not in cols:
            con.execute(f"alter table nodes add column {c} text")
    print("loading NUTS indices...")
    cidx = CountryIndex(C.NUTS_SHP)
    nidx = NutsIndex(C.NUTS_SHP)
    parse_xml("CH4", C.CH4_XML, con, cidx, nidx)
    parse_xml("H2", C.H2_XML, con, cidx, nidx)
    load_node_ctx(con)
    print("type distribution:")
    for r in con.execute("select topology,type,count(*) from elements group by 1,2 order by 1,3 desc"):
        print(" ", r)
    print("country coverage (nodes):")
    for r in con.execute("select topology,country,count(*) from nodes group by 1,2 order by 3 desc limit 12"):
        print(" ", r)

if __name__ == "__main__":
    run()
