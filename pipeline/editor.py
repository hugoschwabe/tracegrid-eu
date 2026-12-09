"""Visual topology editor: Leaflet UI + stdlib HTTP server.

    python -m pipeline edit [--port 8777] [--version 16] [--topo H2]

The browser holds the current topology in memory and sends a delta of edit
operations (move node, new pipe, reconnect end, attribute change, delete).
The server applies them to a *fresh parse* of the version file, so every
untouched section, attribute and id is preserved exactly - the export keeps
the shape of the input and stays loadable by SimEdit.

Writes go either back into the current version folder (previous XML is
backed up to work/ed_backups) or into a new vNNNN folder with a manifest.
Every export is validated before writing (node refs, duplicate ids, pipe
length/DN) and rejected if it would break the file.
"""
import gzip
import json
import math
import os
import re
import shutil
import sqlite3
import threading
import time
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from pyproj import Transformer

from . import config as C
from .util import sha256_file

_to_wgs = Transformer.from_crs("EPSG:3035", "EPSG:4326", always_xy=True)
_to_laea = Transformer.from_crs("EPSG:4326", "EPSG:3035", always_xy=True)

NEW_PREFIX = C.INSERTED_PREFIX
_BUILD = {"running": False, "log": [], "done": None, "ver": None}
_BUILD_LOCK = threading.Lock()


def _hav(a, b):
    """great-circle km between (lon, lat) tuples."""
    dl = math.radians(b[1] - a[1])
    dn = math.radians(b[0] - a[0])
    la = math.radians(a[1])
    h = (math.sin(dl / 2) ** 2
         + math.cos(la) * math.cos(math.radians(b[1])) * math.sin(dn / 2) ** 2)
    return 6371.0 * 2 * math.asin(min(1.0, math.sqrt(h)))


def _versions():
    if not C.TOPOLOGIES.exists():
        return []
    return sorted(int(d[1:]) for d in os.listdir(C.TOPOLOGIES)
                  if re.fullmatch(r"v\d{4}", d))


def _vnum(ver):
    """accept 16, "16", "v0016" or None."""
    if ver in (None, ""):
        return None
    return int(str(ver).lstrip("vV") or 0)


def _xml_path(topo, ver=None):
    from . import patch as P
    names = C.TOPO_NAMES[topo]
    n = _vnum(ver)
    if n:
        for name in names:
            p = C.TOPOLOGIES / f"v{n:04d}" / name
            if p.exists():
                return p
        return C.TOPOLOGIES / f"v{n:04d}" / names[0]
    for n in reversed(_versions()):
        for name in names:
            p = C.TOPOLOGIES / f"v{n:04d}" / name
            if p.exists():
                return p
    return P.FILES[topo]


def _next_ver():
    return (_versions() or [0])[-1] + 1


def _read_manifest(vdir):
    p = vdir / "manifest.json"
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


# ---------------------------------------------------------------- state

def _trim_info(i):
    if not i:
        return None
    return {k: i.get(k) for k in ("proj", "also", "code", "operator", "nr",
                                  "year", "dn", "bar", "how", "src", "psrc")
            if i.get(k)}


def state(topo, ver=None):
    """everything the browser needs to draw and edit one topology file."""
    from . import viz
    path = _xml_path(topo, ver)
    root = ET.parse(path).getroot()
    nodes, xy, eidx, elems = [], {}, {}, []
    for n in root.find("NODES").findall("NODE"):
        nid = n.get("id")
        if not nid:
            continue
        a = dict(n.attrib)
        if a.get("x") and a.get("y"):
            x, y = float(a["x"]), float(a["y"])
            lon, lat = _to_wgs.transform(x, y)
            xy[nid] = (x, y)
            nodes.append([nid, round(lon, 6), round(lat, 6), a])
        else:
            nodes.append([nid, None, None, a])
    for e in root.find("ELEMENTS"):
        refs = [c.attrib for c in e.findall("NODE")]
        if len(refs) != 2 or not all(r.get("id") for r in refs):
            continue
        eid = e.get("id")
        eidx[eid] = (e.get("type"), [r["id"] for r in refs], dict(e.attrib))
        elems.append([eid, e.get("type"), refs[0]["id"], refs[1]["id"],
                      refs[0], refs[1], dict(e.attrib)])
    cols, infos = {}, {}
    try:
        links = viz._link_ids()
        for f in viz._features(topo, xy, eidx, {}, viz._provenance(), links):
            cols[f["id"]] = f["properties"]["col"]
            i = _trim_info(f["properties"].get("i"))
            if i:
                infos[f["id"]] = i
    except Exception as exc:                       # evidence colours optional
        print(f"editor: provenance unavailable ({exc})")
    return {"version": path.parent.name, "file": path.name, "topo": topo,
            "sha": sha256_file(path), "prefix": list(NEW_PREFIX),
            "nodes": nodes,
            "elems": [[e[0], e[1], e[2], e[3], cols.get(e[0], "#9aa5b1"),
                       infos.get(e[0]), e[6], e[4], e[5]] for e in elems]}


# ---------------------------------------------------------------- apply

def apply_ops(path, ops):
    """apply an op delta to a fresh parse -> (root, stats, idmap, errors, warn).

    The editor sends its whole undo history on every save, so the same element
    can be created, deleted, restored and deleted again in one batch.  A target
    that is already gone therefore means "intent satisfied", not a failure:
    those cases are reported as warnings and skipped.  A node an element needs
    is put back even if the batch deleted it earlier (undo replays deletes in
    history order, not in dependency order), so nothing can end up referencing
    a node that is not in the file; every oddity is listed in `warn`.
    """
    tree = ET.parse(path)
    root = tree.getroot()
    ncont = root.find("NODES")
    econt = root.find("ELEMENTS")
    nidx = {n.get("id"): n for n in ncont.findall("NODE") if n.get("id")}
    eidx = {e.get("id"): e for e in econt if e.get("id")}
    tmpl = {}
    for e in econt:                                # attribute set per type
        t = e.get("type")
        if t and t not in tmpl:
            a = dict(e.attrib)
            a.pop("id", None)
            tmpl[t] = a
    ctr = {"n": max([int(k) for k in nidx] or [0]) + 1,
           "e": max([int(k) for k in eidx] or [0]) + 1}
    idmap, errs, warn, moved = {}, [], [], []
    ghost, touched = {}, []          # removed nodes / ids needing a length pass
    stats = {"moved": 0, "new_nodes": 0, "new_elems": 0, "del_elems": 0,
             "del_nodes": 0, "attr": 0, "ref": 0}

    def real(i):
        return idmap.get(str(i), str(i))

    def need_node(nid, why):
        """put back a node this batch deleted, because something needs it again.

        Undo replays a whole history, so "delete the node" can arrive before the
        "restore the element that hangs on it" that follows it.  The delete was
        only legal while the element was gone, so the element is the later intent
        and the node belongs in the file.
        """
        g = ghost.pop(nid, None)
        if g is None:
            return False
        ncont.append(g)
        nidx[nid] = g
        touched.append(nid)
        warn.append(f"node {nid} had been deleted in this session - it is back "
                    f"because {why} hangs on it")
        return True

    def stub(nid, twin):
        """last resort for a node id nothing ever described: half a kilometre
        from the element's other end, so it survives as a draggable stub
        instead of rejecting the whole batch.  x/y are metres here."""
        src = nidx.get(twin)
        ne = ET.SubElement(ncont, "NODE")
        ne.set("id", nid)
        ne.set("name", f"H2EDIT{nid}")
        ne.set("alias", f"reconstructed by editor: node {nid} was referenced "
                        f"but never created")
        ne.set("height", "0.0")
        try:
            ne.set("x", str(float(src.get("x") or 0.0)))
            ne.set("y", str(float(src.get("y") or 0.0) + 500.0))
        except (AttributeError, TypeError):
            ne.set("x", "0.0")
            ne.set("y", "0.0")
        nidx[nid] = ne
        touched.append(nid)
        warn.append(f"node {nid} does not exist - placed 0.5 km from the "
                    f"element's other end so the save goes through (drag it "
                    f"into place)")
        return ne

    def resolve(eid, raws):
        """pending node ids -> live ones.  None means the element has no known
        position at all and cannot be placed."""
        ids = []
        for raw in raws:
            nid = real(raw)
            if nid not in nidx and not need_node(nid, f"element {eid}"):
                nid = None
            ids.append(nid)
        twin = next((i for i in ids if i), None)
        if twin is None:
            return None
        for i, nid in enumerate(ids):
            if nid is None:
                nid = real(raws[i])
                if not nid.isdigit():      # a temp id is not something to write
                    return None
                stub(nid, twin)
                ids[i] = nid
        return ids

    def keep_id(want, kind, raw):
        """a restored element/node keeps its old id; a client temp id (never
        created on the server) gets a real one and is remembered."""
        want = str(want if want is not None else "")
        if want.isdigit():
            eid = want
        elif want in idmap:
            eid = idmap[want]
        else:
            eid = str(ctr[kind])
            ctr[kind] += 1
            idmap[str(raw)] = eid
            warn.append(f"restore_{kind}: {raw} was never saved - "
                        f"inserted as {eid}")
        ctr[kind] = max(ctr[kind], int(eid) + 1)
        return eid

    def node_lonlat(nid):
        n = nidx.get(nid)
        if n is None or not n.get("x"):
            return None
        return tuple(_to_wgs.transform(float(n.get("x")), float(n.get("y"))))

    def relength(nids):
        """recompute the length of every element touching one of these ids."""
        want = {real(i) for i in nids if i is not None}
        if not want:
            return
        for e in eidx.values():
            refs = e.findall("NODE")
            if e.get("type") not in (None, "pipe"):
                continue        # point devices carry no length in this file
            if len(refs) != 2 or not any(real(r.get("id")) in want
                                         for r in refs):
                continue
            pa, pb = (node_lonlat(real(r.get("id"))) for r in refs)
            if pa and pb:
                e.set("length", f"{_hav(pa, pb):.3f}")

    def do(op):
        kind = op.get("op")
        if kind == "multi":
            for o in op.get("ops", []):
                do(o)
        elif kind == "move":
            nid = real(op["id"])
            n = nidx.get(nid)
            if n is None or n.get("x") is None:
                warn.append(f"move: node {nid} not found - skipped")
                return
            x, y = _to_laea.transform(float(op["lon"]), float(op["lat"]))
            n.set("x", f"{x:.6f}")
            n.set("y", f"{y:.6f}")
            moved.append(nid)
            stats["moved"] += 1
        elif kind == "attr":
            tgt = (eidx if op.get("kind") == "elem" else nidx).get(
                real(op["id"]))
            if tgt is None:
                warn.append(f"attr: {op.get('kind')} {op['id']} not found "
                            f"- skipped")
                return
            for k, v in (op.get("set") or {}).items():
                if v is None or v == "":
                    tgt.attrib.pop(k, None)
                else:
                    tgt.set(k, str(v))
            for k in op.get("rm") or []:
                tgt.attrib.pop(k, None)
            stats["attr"] += 1
        elif kind == "set_ref":
            e = eidx.get(real(op["id"]))
            refs = e.findall("NODE") if e is not None else []
            k = int(op.get("k", 0))
            if len(refs) <= k:
                warn.append(f"set_ref: element {op['id']} has no end {k} "
                            f"- skipped")
                return
            tgt = real(op["node"])
            if tgt not in nidx and not need_node(tgt, f"element {op['id']}"):
                warn.append(f"set_ref: node {op['node']} does not exist - "
                            f"element {op['id']} keeps its old end, skipped")
                return
            refs[k].set("id", tgt)
            relength([tgt, refs[1 - k].get("id")])
            stats["ref"] += 1
        elif kind == "add_node":
            nid = str(ctr["n"])
            ctr["n"] += 1
            idmap[str(op["tmp"])] = nid
            x, y = _to_laea.transform(float(op["lon"]), float(op["lat"]))
            ne = ET.SubElement(ncont, "NODE")
            ne.set("alias", op.get("alias") or "")
            ne.set("height", "0.0")
            ne.set("x", f"{x:.6f}")
            ne.set("y", f"{y:.6f}")
            ne.set("name", op.get("name") or f"H2EDIT{nid}")
            ne.set("id", nid)
            nidx[nid] = ne
            stats["new_nodes"] += 1
        elif kind == "add_elem":
            eid = str(ctr["e"])
            ctr["e"] += 1
            idmap[str(op["tmp"])] = eid
            ty = op.get("type") or "pipe"
            ne = ET.SubElement(econt, "ELEMENT")
            # types the file does not use yet (storage, metering station, ...)
            # inherit the attribute set of a valve: the smallest valid shape
            for k, v in (tmpl.get(ty) or tmpl.get("valve") or {}).items():
                ne.set(k, v)
            ne.set("type", ty)
            for k, v in (op.get("attrs") or {}).items():
                if k != "id" and v not in (None, ""):
                    ne.set(k, str(v))
            ne.set("name", (op.get("attrs") or {}).get("name")
                     or f"H2EDIT{eid}")
            ne.set("id", eid)
            ids = resolve(eid, [op["from"], op["to"]])
            if ids is None:
                econt.remove(ne)
                idmap.pop(str(op["tmp"]), None)
                warn.append(f"add_elem: neither end of {op['tmp']} exists - "
                            f"element not created")
                return
            for i, nid in enumerate(ids):
                ch = ET.SubElement(ne, "NODE")
                ch.set("id", nid)
                ch.set("connection", str(i))
            eidx[eid] = ne
            relength(ids)
            stats["new_elems"] += 1
        elif kind == "del_elem":
            e = eidx.pop(real(op["id"]), None)
            if e is None:
                warn.append(f"del_elem: {op['id']} is not in the file "
                            f"(already deleted in this session) - skipped")
                return
            econt.remove(e)
            stats["del_elems"] += 1
        elif kind == "del_node":
            nid = real(op["id"])
            n = nidx.get(nid)
            if n is None:
                warn.append(f"del_node: {nid} is not in the file "
                            f"(already deleted in this session) - skipped")
                return
            if any(nid in [real(r.get("id")) for r in e.findall("NODE")]
                   for e in eidx.values()):
                warn.append(f"del_node: {nid} is still used by an element - "
                            f"kept, reconnect or delete that element first")
                return
            ncont.remove(n)
            nidx.pop(nid)
            ghost[nid] = n
            stats["del_nodes"] += 1
        elif kind == "restore_elem":
            a = dict(op.get("attrs") or {})
            eid = keep_id(a.pop("id", None) or op.get("id"), "e", op.get("id"))
            old = eidx.pop(eid, None)             # never duplicate an id
            if old is not None:
                econt.remove(old)
            raws = [r.get("id") for r in (op.get("refs") or [])]
            ids = resolve(eid, raws) if raws else None
            if ids is None:
                warn.append(f"restore_elem: {eid} has no node that still "
                            f"exists - not restored")
                if old is not None:               # keep what was there instead
                    econt.append(old)
                    eidx[eid] = old
                return
            ne = ET.SubElement(econt, "ELEMENT")
            for k, v in a.items():
                if v is not None:
                    ne.set(k, str(v))
            ne.set("id", eid)
            for i, r in enumerate(op.get("refs") or []):
                ch = ET.SubElement(ne, "NODE")
                for k, v in r.items():
                    ch.set(k, ids[i] if k == "id" else str(v))
            eidx[eid] = ne
            relength(ids)
        elif kind == "restore_node":
            a = dict(op.get("attrs") or {})
            nid = keep_id(a.pop("id", None) or op.get("id"), "n", op.get("id"))
            old = nidx.pop(nid, None)
            if old is not None:
                ncont.remove(old)
            ne = ET.SubElement(ncont, "NODE")
            for k, v in a.items():
                if v is not None:
                    ne.set(k, str(v))
            ne.set("id", nid)
            nidx[nid] = ne
        else:
            errs.append(f"unknown op: {kind}")

    for op in ops:
        try:
            do(op)
        except Exception as exc:                     # keep the remaining ops
            errs.append(f"{op.get('op')}: {type(exc).__name__}: {exc}")
    # nothing may reference a node that is not in the file: put back whatever
    # this batch deleted, otherwise park it on the element's other end
    for e in list(eidx.values()):
        for r in e.findall("NODE"):
            nid = r.get("id")
            if nid in nidx or need_node(nid, f"element {e.get('id')}"):
                continue
            twin = next((x.get("id") for x in e.findall("NODE")
                         if x.get("id") in nidx), None)
            if twin is None:
                errs.append(f"element {e.get('id')}: node {nid} is gone and "
                            f"the element has no other end to rebuild it from")
            else:
                stub(nid, twin)
    relength(moved + touched)
    root.set("lastIncrementID", str(max(ctr["n"], ctr["e"]) - 1))
    return root, stats, idmap, errs, warn


def check(topo, root):
    """structural validity of the edited tree (what SimEdit needs)."""
    problems = []
    # only <NODES> children are real nodes - <NODE> inside an ELEMENT is a
    # connection reference, so counting those would hide dangling refs
    ncont = root.find("NODES")
    nlist = [n.get("id") for n in ncont.findall("NODE") if n.get("id")]
    nids, eids = set(nlist), []
    if len(nlist) != len(nids):
        problems.append(f"{len(nlist) - len(nids)} duplicate node ids")
    for e in root.find("ELEMENTS"):
        eid = e.get("id")
        eids.append(eid)
        refs = e.findall("NODE")
        if len(refs) != 2:
            problems.append(f"element {eid}: {len(refs)} NODE refs, need 2")
        for r in refs:
            if r.get("id") not in nids:
                problems.append(f"element {eid}: dangling NODE ref "
                                f"{r.get('id')}")
        if e.get("type") == "pipe":
            try:
                ln = float(e.get("length") or 0)
            except ValueError:
                problems.append(f"element {eid}: length is not numeric")
                continue
            if ln <= 0:
                problems.append(f"element {eid}: length {ln} km <= 0")
            try:
                dn = float(e.get("diameter") or 0)
            except ValueError:
                problems.append(f"element {eid}: diameter is not numeric")
                continue
            if not (C.DN_RANGE[0] <= dn <= C.DN_RANGE[1]):
                problems.append(f"element {eid}: DN {dn} outside "
                                f"{C.DN_RANGE[0]}-{C.DN_RANGE[1]} mm (warn)")
    if len(eids) != len(set(eids)):
        problems.append(f"{len(eids) - len(set(eids))} duplicate element ids")
    return problems


def _reject(src, ops, errs, problems, warn, stats):
    """a rejected save must still be reproducible: keep the exact batch."""
    try:
        d = C.WORK / "rejected"
        d.mkdir(exist_ok=True)
        (d / f"{int(time.time())}_{src.parent.name}.json").write_text(
            json.dumps({"file": str(src), "errors": errs,
                        "problems": problems, "warnings": warn,
                        "stats": stats, "ops": ops}, indent=1),
            encoding="utf-8")
    except OSError:
        pass


def save(topo, ver, ops, note="", as_new=False):
    """apply ops, validate, then write in place or as a new version."""
    src = _xml_path(topo, ver)
    name = src.name
    if not ops and not as_new:          # nothing changed - leave the file alone
        return {"ok": True, "version": src.parent.name, "problems": [],
                "stats": {}, "idmap": {}, "path": str(src), "warnings": [],
                "noop": True, "sha": sha256_file(src)}
    root, stats, idmap, errs, warn = apply_ops(src, ops)
    problems = [] if errs else check(topo, root)
    if errs or [p for p in problems if "(warn)" not in p]:
        _reject(src, ops, errs, problems, warn, stats)
        return {"ok": False, "errors": errs, "problems": problems,
                "stats": stats, "idmap": idmap, "warnings": warn}
    pm = _read_manifest(src.parent)
    if as_new:
        vdir = C.TOPOLOGIES / f"v{_next_ver():04d}"
        vdir.mkdir(parents=True, exist_ok=True)
        out = vdir / name
        man = {"version": vdir.name, "parent_version": src.parent.name,
               "parent": {name: sha256_file(src)},
               "outputs": {name: {"sha256": None, "manual_edits": stats,
                                  "integrity": "ok"}},
               "note": f"manual edits in editor: {note}".strip()}
    else:
        vdir, out = src.parent, src
        bk = C.WORK / "ed_backups"
        bk.mkdir(exist_ok=True)
        shutil.copy2(src, bk / f"{vdir.name}_{int(time.time())}_{name}")
        man = pm or {"version": vdir.name}
        man.setdefault("outputs", {}).setdefault(name, {})
        man["outputs"][name]["manual_edits"] = stats
        man["outputs"][name]["integrity"] = "ok"
        man["note"] = ((pm.get("note") + " | ") if pm.get("note") else "") + \
            f"manual edits in editor: {note}".strip()
    ET.ElementTree(root).write(out, encoding="utf-8", xml_declaration=True)
    with open(vdir / "edit_log.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"at": int(time.time()), "topo": topo,
                            "note": note, "stats": stats, "ops": ops,
                            "warnings": warn}) + "\n")
    man["outputs"][name]["sha256"] = sha256_file(out)
    (vdir / "manifest.json").write_text(json.dumps(man, indent=1),
                                        encoding="utf-8")
    return {"ok": True, "version": vdir.name, "problems": problems,
            "stats": stats, "idmap": idmap, "path": str(out),
            "warnings": warn, "sha": man["outputs"][name]["sha256"]}


# ---------------------------------------------------------------- rebuild

def _rebuild(topo, ver):
    from . import joins, refs, viz
    from .geo import CountryIndex, NutsIndex
    from .topo import parse_xml
    path = _xml_path(topo, ver)

    def say(s):
        _BUILD["log"].append(s)
        print(s, flush=True)

    say(f"topology.db <- {path.parent.name}")
    tc = sqlite3.connect(C.TOPOLOGY_DB)
    tc.execute("delete from nodes where topology=?", (topo,))
    tc.execute("delete from elements where topology=?", (topo,))
    tc.commit()
    parse_xml(topo, path, tc, CountryIndex(C.NUTS_SHP), NutsIndex(C.NUTS_SHP))
    tc.commit()
    say("j08 (evidence colours)")
    jc = sqlite3.connect(C.JOINS_DB)
    joins.j08(jc, tc)
    jc.commit()
    say("refs (source register)")
    refs.build()
    say("map")
    viz.map_version(_vnum(ver), topo)
    say("done")


def rebuild_thread(topo, ver):
    with _BUILD_LOCK:
        if _BUILD["running"]:
            return False
        _BUILD.update(running=True, log=[], done=None, ver=ver)

    def run():
        try:
            _rebuild(topo, ver)
            _BUILD["done"] = "ok"
        except Exception as exc:
            _BUILD["done"] = f"failed: {exc}"
            _BUILD["log"].append(f"failed: {type(exc).__name__}: {exc}")
        finally:
            _BUILD["running"] = False
    threading.Thread(target=run, daemon=True).start()
    return True


# ---------------------------------------------------------------- server

class Handler(BaseHTTPRequestHandler):
    topo = "H2"
    ver = None               # pinned by serve(); empty request version -> this
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *a):
        pass

    def handle(self):
        """a tab that reloads mid-poll drops the socket - noise, not a fault"""
        try:
            super().handle()
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True

    def _send(self, code, body, ctype="application/json", gz=True):
        if isinstance(body, str):
            body = body.encode()
        head = {"Content-Type": ctype, "Cache-Control": "no-store"}
        if gz and len(body) > 4096 and "gzip" in (
                self.headers.get("Accept-Encoding") or ""):
            body = gzip.compress(body, 5)
            head["Content-Encoding"] = "gzip"
        self.send_response(code)
        for k, v in head.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        topo = q.get("topo", [self.topo])[0]
        ver = q.get("version", [""])[0] or self.ver
        try:
            if u.path in ("/", "/index.html"):
                p = _xml_path(topo, ver)
                self._send(200, _HTML.replace("__VER__", p.parent.name)
                           .replace("__TOPO__", topo).replace("__FILE__",
                                                              p.name),
                           "text/html; charset=utf-8", gz=False)
            elif u.path == "/api/state":
                self._send(200, json.dumps(state(topo, ver),
                                           separators=(",", ":")))
            elif u.path == "/api/status":
                self._send(200, json.dumps(_BUILD))
            elif u.path == "/api/xml":
                self._send(200, _xml_path(topo, ver).read_bytes(),
                           "application/xml; charset=utf-8")
            elif u.path == "/api/versions":
                self._send(200, json.dumps({"versions": _versions(),
                                            "file": _xml_path(topo).name}))
            else:
                self._send(404, '{"error":"not found"}')
        except Exception as exc:
            self._send(500, json.dumps({"error": f"{type(exc).__name__}: "
                                                 f"{exc}"}))

    def do_POST(self):
        u = urlparse(self.path)
        try:
            b = self._body()
            topo = b.get("topo") or self.topo
            ver = b.get("version") or self.ver
            if u.path == "/api/save":
                self._send(200, json.dumps(save(topo, ver,
                                                b.get("ops") or [],
                                                b.get("note") or "",
                                                bool(b.get("new_version")))))
            elif u.path == "/api/rebuild":
                ok = rebuild_thread(topo, ver)
                self._send(200, json.dumps({"started": ok,
                                            "running": _BUILD["running"],
                                            "done": _BUILD["done"]}))
            else:
                self._send(404, '{"error":"not found"}')
        except Exception as exc:
            self._send(500, json.dumps({"error": f"{type(exc).__name__}: "
                                                 f"{exc}"}))


def serve(port=8777, ver=None, topo="H2"):
    Handler.topo = topo
    Handler.ver = ver
    p = _xml_path(topo, ver)
    ThreadingHTTPServer.allow_reuse_address = True
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"editing {p}\nopen http://127.0.0.1:{port}   (Ctrl-C stops)")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")


_HTML = r"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>__TOPO__ editor __VER__</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css">
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
<style>
 html,body{height:100%;margin:0;font:12px/1.5 monospace}
 #map{position:absolute;inset:0}
 #bar{position:absolute;top:0;left:0;right:0;z-index:1000;background:#1118;
  color:#eee;padding:6px 8px;display:flex;gap:6px;align-items:center;
  flex-wrap:wrap}
 #bar b{color:#ffd400}
 button{font:12px monospace;padding:3px 8px;cursor:pointer;
  border:1px solid #888;background:#f4f4f4;border-radius:4px}
 button.on{background:#ffd400;border-color:#a07c00}
 button.warn{background:#ffe08a}
 button:disabled{opacity:.4;cursor:default}
 #panel{position:absolute;top:46px;right:8px;z-index:1000;width:300px;
  max-height:calc(100% - 60px);overflow:auto;background:#fff;
  border-radius:6px;box-shadow:0 1px 6px #0006;padding:8px;display:none}
 #panel h3{margin:0 0 6px;font-size:12px}
 #panel label{display:block;color:#555;margin-top:4px}
 #panel input{width:100%;font:12px monospace;border:1px solid #bbb;
  border-radius:3px;padding:2px;box-sizing:border-box}
 #panel .row{display:flex;gap:6px;margin-top:8px}
 #log{position:absolute;bottom:8px;right:8px;z-index:1000;width:430px;
  max-height:34%;overflow:auto;background:#0d1117d8;color:#cfe3c8;
  padding:6px 8px;border-radius:6px;display:none;white-space:pre-wrap}
 #msg{position:absolute;bottom:8px;left:50%;transform:translateX(-50%);
  z-index:1000;background:#111d;color:#fff;padding:6px 12px;
  border-radius:6px;display:none;max-width:70%}
 .legend{background:#fffd;padding:6px 8px;border-radius:6px;
  box-shadow:0 1px 4px #0006;font:11px/1.6 monospace}
 .tt{position:absolute;z-index:900;display:none;pointer-events:none;
  background:#fff;border:1px solid #666;padding:4px 6px;max-width:380px;
  box-shadow:0 1px 5px rgba(0,0,0,.35);font:11px/1.45 monospace}
 .legend i{width:14px;height:3px;display:inline-block;margin-right:5px;
  vertical-align:middle}
 .nd{width:9px;height:9px;border-radius:50%;background:#2b6cb0;
  border:1px solid #fff;box-sizing:border-box}
 .nd.ndnew{background:#d7191c}
 .nd.ndsel{background:#ffd400;width:13px;height:13px}
 .leaflet-tooltip{font:11px/1.4 monospace}
</style></head><body>
<div id="map"></div>
<div id="bar">
 <span id="who"><b>__TOPO__</b> __VER__ <span id="dirty"></span></span>
 <button id="m-select" class="on">select (1)</button>
 <button id="m-move">move nodes (2)</button>
 <button id="m-draw">draw pipe (3)</button>
 <button id="m-recon">reconnect end (4)</button>
 <button id="m-del">delete (5)</button>
 <button id="m-lasso">lasso (6)</button>
 <button id="undo" disabled>undo</button>
 <button id="redo" disabled>redo</button>
 <button id="save">save in place</button>
 <button id="savenew">save as new version</button>
 <button id="rebuild" class="warn">rebuild DB + map</button>
 <a id="dl" href="/api/xml?topo=__TOPO__" style="color:#ffd400">xml</a>
 <span id="hint"></span>
</div>
<div id="panel"></div>
<div id="log"></div>
<div id="msg"></div>
<script>
const TOPO='__TOPO__',canvas=L.canvas({padding:0.5});
const map=L.map('map',{preferCanvas:true}).setView([49.5,12],5);
L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png',
 {maxZoom:19,attribution:'&copy; OpenStreetMap'}).addTo(map);
const G={};['base','new','link','edit','hi'].forEach(k=>G[k]=
 L.layerGroup().addTo(map));
const N=new Map(),E=new Map();
let VER=null,mode='select',pend=[],undoS=[],redoS=[],sel=null,draft=null,
    vis={},tseq=0,busy=false;

function msg(t,ms){const m=document.getElementById('msg');
 m.textContent=t;m.style.display='block';clearTimeout(m._t);
 m._t=setTimeout(()=>m.style.display='none',ms===0?6e5:(ms||2600));}
function esc(s){return String(s==null?'':s).replace(/[&<>"]/g,
 c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));}
function hav(a,b){const R=6371,d2=Math.PI/360,dl=(b[1]-a[1])*d2,
 dn=(b[0]-a[0])*d2,la=a[1]*d2,h=Math.sin(dl/2)**2+Math.cos(la)*
 Math.cos(b[1]*d2)*Math.sin(dn/2)**2;
 return R*2*Math.asin(Math.min(1,Math.sqrt(h)));}
function pos(id){const n=N.get(id);return n&&n.lon!=null?[n.lat,n.lon]:null;}
function elen(e){const a=pos(e.a),b=pos(e.b);
 return a&&b?hav([a[1],a[0]],[b[1],b[0]]):null;}

// ---------- rendering
function clsOf(e){if(e.state==='new')return e.link?'link':'new';
 if(e.state==='edit'||e.state==='restored')return 'edit';return 'base';}
function style(e){const c=clsOf(e);return {
 color:c==='base'?e.col:(c==='link'?'#3b82f6':c==='new'?'#d7191c'
  :'#ff6d00'),weight:c==='base'?2.2:3.6,opacity:c==='base'?0.85:1};}
/* facilities are SIMONE storage/metering station elements - the usage kind
   from h2inframap lives in the alias, so show it like the map does */
const FACN={storage:'underground storage',production:'H2 production',
 demand:'industrial demand',distribution:'distribution project',
 terminal:'terminal / port'};
function facKind(a){const m=/\bkind=([a-z]+)/.exec(a||'');return m?m[1]:'';}
function tip(e){const a=e.attrs||{},k=facKind(a.alias);
 let h='<b>'+e.id+'</b> '+(k?(FACN[k]||k)+' · '+e.t:(e.t||''))+
 '<br>'+esc(a.name)+(a.alias?' · '+esc(a.alias):'')+
 '<br>DN '+(a.diameter||'?')+' mm · '+(e.len!=null?e.len.toFixed(1):'?')+
 ' km · ends '+e.a+'/'+e.b;
 if(e.state&&e.state!=='base')h+='<br><b>'+e.state+'</b>';
 if(e.info)h+='<br>'+Object.entries(e.info).map(([k,v])=>k+': '+esc(v))
  .join('<br>');return h;}
function redraw(e){if(e.lyr){G[clsOf(e)].removeLayer(e.lyr);e.lyr=null;}
 if(pos(e.a)==null||pos(e.b)==null)return;
 const l=L.polyline([pos(e.a),pos(e.b)],style(e));l.eid=e.id;
 l.on('click',ev=>{L.DomEvent.stopPropagation(ev);
  if(mode==='del')delElem(e.id);else if(mode==='select')selElem(e.id);
  else handlePoint(ev.latlng);});
 e.lyr=l;G[clsOf(e)].addLayer(l);}
function touchOf(nid){E.forEach(e=>{if(e.dead)return;
 if(e.a!==nid&&e.b!==nid)return;e.len=elen(e);
 if(e.state!=='new')e.state='edit';redraw(e);});}
function setDirty(){document.getElementById('dirty').innerHTML=
 pend.length?' <b>'+pend.length+' unsaved</b>':'';
 document.getElementById('undo').disabled=!undoS.length;
 document.getElementById('redo').disabled=!redoS.length;}

// ---------- ops (model + visuals); each returns its inverse ops
function applyOp(op){
 switch(op.op){
 case 'move':{const n=N.get(op.id);if(!n||n.lon==null)return [];
  const old=[n.lon,n.lat];n.lon=+op.lon;n.lat=+op.lat;
  if(n.state!=='new')n.state='moved';touchOf(op.id);
  return [{op:'move',id:op.id,lon:old[0],lat:old[1]}];}
 case 'add_node':{N.set(String(op.tmp),{lon:+op.lon,lat:+op.lat,
   a:{name:op.name||('H2EDIT'+op.tmp),alias:op.alias||''},state:'new'});
  refreshNodes();return [{op:'del_node',id:String(op.tmp)}];}
 case 'add_elem':{const e={id:String(op.tmp),t:op.type||'pipe',
   a:String(op.from),b:String(op.to),state:'new',link:false,info:null,
   col:'#9aa5b1',attrs:Object.assign({},op.attrs),
   rattrs:[{connection:'0'},{connection:'1'}]};
  e.len=elen(e);E.set(e.id,e);redraw(e);
  return [{op:'del_elem',id:String(op.tmp)}];}
 case 'del_elem':{const e=E.get(op.id);if(!e)return [];
  const refs=[Object.assign({},e.rattrs[0],{id:e.a}),
              Object.assign({},e.rattrs[1],{id:e.b})];
  if(e.lyr)G[clsOf(e)].removeLayer(e.lyr);e.dead=true;e.lyr=null;
  E.delete(op.id);
  return [{op:'restore_elem',id:e.id,attrs:Object.assign({},e.attrs),
    refs:refs}];}
 case 'restore_elem':{const rs=op.refs||[];
  const g=c=>{const r=rs.find(r=>String(r.connection)===c)||rs[
   c==='0'?0:1]||{};return String(r.id);};
  const e={id:String(op.id),t:(op.attrs||{}).type,a:g('0'),b:g('1'),
   state:'restored',link:false,info:null,col:'#9aa5b1',
   attrs:Object.assign({},op.attrs),
   rattrs:rs.map(r=>{const o=Object.assign({},r);delete o.id;return o;})};
  e.len=elen(e);E.set(e.id,e);redraw(e);return [{op:'del_elem',id:op.id}];}
 case 'del_node':{const n=N.get(op.id);if(!n)return [];
  if(vis[op.id]){map.removeLayer(vis[op.id]);delete vis[op.id];}
  N.delete(op.id);
  return [{op:'restore_node',id:op.id,attrs:Object.assign({},n.a),
    lon:n.lon,lat:n.lat}];}
 case 'restore_node':{N.set(String(op.id),{lon:op.lon,lat:op.lat,
   a:Object.assign({},op.attrs),state:'restored'});refreshNodes();
  return [{op:'del_node',id:String(op.id)}];}
 case 'set_ref':{const e=E.get(op.id);if(!e)return [];
  const k=op.k|0,old=k?e.b:e.a;
  if(k)e.b=String(op.node);else e.a=String(op.node);
  e.len=elen(e);if(e.state!=='new')e.state='edit';redraw(e);
  return [{op:'set_ref',id:e.id,k:k,node:old}];}
 case 'attr':{const isE=op.kind==='elem';const o=isE?E.get(op.id)
  :N.get(op.id);if(!o)return [];
  const tgt=isE?(o.attrs||{}):o.a,back={},rm=[];
  for(const k in (op.set||{})){back[k]=tgt[k];
   if(op.set[k]===null||op.set[k]===''){delete tgt[k];rm.push(k);}
   else tgt[k]=String(op.set[k]);}
  (op.rm||[]).forEach(k=>{back[k]=tgt[k];delete tgt[k];});
  if(isE){o.state=o.state==='new'?'new':'edit';redraw(o);}
  return [{op:'attr',kind:op.kind,id:op.id,set:back,rm:rm}];}
 }return [];}
function run(ops){const inv=[];ops.forEach(o=>applyOp(o).forEach(x=>inv.
 push(x)));pend.push(...ops);
 undoS.push({fwd:ops,inv:inv.reverse()});   // undo a group back to front
 redoS=[];setDirty();}

// ---------- node handles
function refreshNodes(){
 if(map.getZoom()<9){Object.keys(vis).forEach(k=>{map.removeLayer(vis[k]);
  delete vis[k];});return;}
 const b=map.getBounds(),keep={},drag=mode==='move';let cnt=0;
 N.forEach((v,k)=>{if(v.lon==null||!b.contains([v.lat,v.lon]))return;
  if(++cnt>2500)return;keep[k]=1;let m=vis[k];
  if(!m){m=L.marker([v.lat,v.lon],{draggable:true,riseOnHover:true,
    icon:L.divIcon({className:'',iconSize:[9,9],iconAnchor:[4,4],
     html:'<div class="nd"></div>'})});
   m.nid=k;
   m.on('drag',()=>{const p=m.getLatLng();
    E.forEach(e=>{if(e.dead||(e.a!==k&&e.b!==k))return;
     const A=e.a===k?p:pos(e.a),B=e.b===k?p:pos(e.b);
     if(A&&B&&e.lyr)e.lyr.setLatLngs([A,B]);});});
   m.on('dragend',()=>{const p=m.getLatLng();
    run([{op:'move',id:k,lon:+p.lng.toFixed(6),lat:+p.lat.toFixed(6)}]);
    refreshNodes();});
   m.on('click',ev=>{L.DomEvent.stopPropagation(ev);
    if(mode==='del')delNode(k);else if(mode==='select')selNode(k);
    else handlePoint(m.getLatLng());});
   vis[k]=m;m.addTo(map);}
  m.setLatLng([v.lat,v.lon]);
  if(m.dragging)(drag?m.dragging.enable():m.dragging.disable());
  const d=m._icon&&m._icon.firstChild;
  if(d)d.className='nd'+(v.state==='new'?' ndnew':'')+
   (sel&&sel.kind==='node'&&sel.id===k?' ndsel':'');});
 Object.keys(vis).forEach(k=>{if(!keep[k]){map.removeLayer(vis[k]);
  delete vis[k];}});}
map.on('moveend zoomend',refreshNodes);

// ---------- selection / panel
function clearSel(){sel=null;selSet={n:new Set(),e:new Set()};
 G.hi.clearLayers();
 document.getElementById('panel').style.display='none';refreshNodes();}
function showPanel(h){const p=document.getElementById('panel');
 p.innerHTML=h;p.style.display='block';}
function highlight(e){G.hi.clearLayers();
 if(pos(e.a)&&pos(e.b))G.hi.addLayer(L.polyline([pos(e.a),pos(e.b)],
  {color:'#ffd400',weight:6,opacity:.9}));}
function selElem(id){const e=E.get(id);if(!e)return;
 sel={kind:'elem',id:id};highlight(e);refreshNodes();
 const a=e.attrs||{};
 showPanel('<h3>element '+id+' · '+(e.t||'')+(e.state!=='base'?
  ' · <span style="color:#c33">'+e.state+'</span>':'')+'</h3>'+
 '<label>name</label><input id="f-name" value="'+esc(a.name)+'">'+
 '<label>alias</label><input id="f-alias" value="'+esc(a.alias)+'">'+
 '<label>diameter mm</label><input id="f-dn" value="'+esc(a.diameter)+'">'+
 '<label>length km (recomputed on move)</label><input value="'+
  (e.len!=null?e.len.toFixed(3):'')+'" disabled>'+
 '<div class="row"><button id="f-apply">apply</button><button id="f-del"'+
  '>delete</button></div>'+
 '<label>ends (mode 4 reconnects the selected end)</label><div>'+e.a+
 ' → '+e.b+'</div>'+
 (e.info?'<div style="margin-top:8px;border-top:1px solid #ccc">'+
  Object.entries(e.info).map(([k,v])=>'<label>'+k+'</label><div>'+esc(v)+
   '</div>').join('')+'</div>':''));
 document.getElementById('f-apply').onclick=()=>{const set={};
  [['name','f-name'],['alias','f-alias'],['diameter','f-dn']].
   forEach(([k,i])=>{const v=document.getElementById(i).value;
    if(v!==(a[k]||''))set[k]=v;});
  if(!Object.keys(set).length)return msg('nothing changed');
  run([{op:'attr',kind:'elem',id:id,set:set}]);selElem(id);};
 document.getElementById('f-del').onclick=()=>delElem(id);}
function selNode(id){const n=N.get(id);if(!n)return;
 sel={kind:'node',id:id};refreshNodes();
 showPanel('<h3>node '+id+(n.state==='new'?
  ' · <span style="color:#c33">new</span>':'')+'</h3>'+
 '<label>name</label><input id="g-name" value="'+esc((n.a||{}).name)+'">'+
 '<label>alias</label><input id="g-alias" value="'+esc((n.a||{}).alias)+
 '"><div class="row"><button id="g-apply">apply</button>'+
 '<button id="g-del">delete</button></div>'+
 '<label>lon / lat</label><div>'+(n.lon!=null?(n.lon+', '+n.lat):
  '(no coordinates)')+'</div>');
 document.getElementById('g-apply').onclick=()=>{const set={},g=
  document.getElementById('g-name'),al=document.getElementById('g-alias');
  if(g.value!==((n.a||{}).name||''))set.name=g.value;
  if(al.value!==((n.a||{}).alias||''))set.alias=al.value;
  if(!Object.keys(set).length)return msg('nothing changed');
  run([{op:'attr',kind:'node',id:id,set:set}]);};
 document.getElementById('g-del').onclick=()=>delNode(id);}
function delElem(id){run([{op:'del_elem',id:String(id)}]);clearSel();
 msg('element '+id+' deleted · Ctrl-Z undoes');}
function delNode(id){let used=0;E.forEach(e=>{if(e.a===id||e.b===id)
 used++;});
 if(used)return msg('node '+id+' still used by '+used+
  ' element(s) - delete/reconnect those first');
 run([{op:'del_node',id:String(id)}]);clearSel();refreshNodes();
 msg('node '+id+' deleted');}
function reconTo(nid){if(!sel||sel.kind!=='elem')
 return msg('select a pipe first, then click the node');
 const e=E.get(sel.id);const k=prompt('which end of '+e.id+'?\n0 = '+e.a+
  '\n1 = '+e.b,'1');
 if(k!=='0'&&k!=='1')return;
 run([{op:'set_ref',id:e.id,k:+k,node:String(nid)}]);
 selElem(e.id);msg('end '+k+' of '+e.id+' now at '+nid);}

// ---------- map clicks
function snap(latlng,px){let best=null,bd=(px||16)+1;
 N.forEach((v,k)=>{if(v.lon==null)return;
  const p=map.latLngToContainerPoint([v.lat,v.lon]),
   q=map.latLngToContainerPoint(latlng),d=Math.hypot(p.x-q.x,p.y-q.y);
  if(d<bd){bd=d;best=k;}});return best;}
function handlePoint(latlng){
 if(mode==='draw'){
  const nid=snap(latlng,16),pt=[latlng.lat,latlng.lng];
  const key=nid||('t'+(++tseq));
  if(!nid)run([{op:'add_node',tmp:key,lon:+pt[1].toFixed(6),
   lat:+pt[0].toFixed(6)}]);
  if(!draft){draft={from:key};return msg('start '+key+
   ' · click the next point',2000);}
  if(key===draft.from)return msg('pick a different end point');
  const tmp='t'+(++tseq);
  run([{op:'add_elem',tmp:tmp,from:draft.from,to:key,type:'pipe',
   attrs:{name:'H2EDIT-'+tmp,diameter:'1000.0',subsystem:'101'}}]);
  draft={from:key};refreshNodes();
  msg('pipe '+tmp+' · '+(E.get(tmp).len||0).toFixed(1)+
   ' km · keep clicking, Esc stops');return;}
 if(mode==='recon'){const nid=snap(latlng,26);
  if(!nid)return msg('no node there (zoom in closer)');reconTo(nid);}}
/* a click uses the same nearest-feature search as the hover halo, so whatever
   the dark halo marks is what Delete or a click acts on - no 1 px needlework */
map.on('click',ev=>{
 if(mode==='lasso'||lasso||dragB)return;
 const pt=ev.containerPoint,nd=nearNode(pt,10),e=nd?null:nearElem(pt,14);
 if(mode==='del'){if(nd)delNode(nd);else if(e)delElem(e.id);
  else msg('nothing under the cursor - wait for the dark halo, then click');
  return;}
 if(mode==='recon'){const nid=snap(ev.latlng,26);
  if(nid)reconTo(nid);else if(e)selElem(e.id);
  else msg('no node within reach - zoom in');return;}
 if(mode==='select'){if(nd)selNode(nd);else if(e)selElem(e.id);
  else clearSel();return;}
 handlePoint(ev.latlng);});

// ---------- hover: the element NEAREST the cursor. Leaflet's canvas hit test
// returns whatever was drawn last, which in a dense network is rarely the
// line you are pointing at.
const TT=document.createElement('div');TT.className='tt';
document.getElementById('map').appendChild(TT);
/* dark halo under the data: shows which line or node the tooltip is about */
const HLR=L.canvas({padding:0.4}).addTo(map);  // canvas exists now
const HL=L.geoJSON(null,{renderer:HLR,interactive:false,
 style:()=>({color:'#0b1026',weight:7,opacity:.4}),
 pointToLayer:(f,ll)=>L.circleMarker(ll,{radius:10,color:'#0b1026',
  weight:3,fill:false,opacity:.45})}).addTo(map);
function halo(x){HL.clearLayers();
 const c=HLR._container;      // getContainer() does not exist in Leaflet 1.9
 if(c){c.style.zIndex='-1';c.style.pointerEvents='none';}
 if(!x)return;
 if(x.node){const n=N.get(x.id);
  if(n&&n.lon!=null)HL.addData({type:'Feature',
   geometry:{type:'Point',coordinates:[n.lon,n.lat]}});return;}
 const A=pos(x.a),B=pos(x.b);
 if(A&&B)HL.addData({type:'Feature',geometry:{type:'LineString',
  coordinates:[[A[1],A[0]],[B[1],B[0]]]}});}
let lastH=0;
function nearNode(pt,rad){let best=null,bd=rad||8;
 N.forEach((v,k)=>{if(v.lon==null)return;
  const p=map.latLngToContainerPoint([v.lat,v.lon]);
  const d=Math.hypot(p.x-pt.x,p.y-pt.y);
  if(d<bd){bd=d;best=k;}});return best;}
function nearElem(pt,rad){const lim=rad||12,b=map.getBounds(),
 s=b.getSouth()-0.5,n=b.getNorth()+0.5,w=b.getWest()-0.5,e2=b.getEast()+0.5;
 let best=null,bs=1e18,bd=1e18;
 E.forEach(e=>{if(e.dead)return;const A=pos(e.a),B=pos(e.b);
  if(!A||!B)return;
  // cheap geo box first: projecting 11k endpoints per move is too slow
  if((A[0]<s&&B[0]<s)||(A[0]>n&&B[0]>n)||
     (A[1]<w&&B[1]<w)||(A[1]>e2&&B[1]>e2))return;
  const pa=map.latLngToContainerPoint(A),pb=map.latLngToContainerPoint(B);
  const dx=pb.x-pa.x,dy=pb.y-pa.y,l2=dx*dx+dy*dy;
  let t=l2?((pt.x-pa.x)*dx+(pt.y-pa.y)*dy)/l2:0;t=t<0?0:t>1?1:t;
  const d=Math.hypot(pa.x+t*dx-pt.x,pa.y+t*dy-pt.y);
  if(d>lim+2)return;
  const sc=d-(e.state!=='base'?2:0);   // what you just edited stays on top
  if(sc<bs){bs=sc;bd=d;best=e;}});
 return bd<=lim?best:null;}
map.on('mousemove',ev=>{const now=performance.now();
 if(now-lastH<60)return;lastH=now;
 const pt=ev.containerPoint,box=map.getContainer();
 const nd=map.getZoom()>=9?nearNode(pt):null,e=nd?null:nearElem(pt);
 if(!nd&&!e){TT.style.display='none';box.style.cursor='';halo(null);return;}
 const key=nd?'n'+nd:'e'+e.id;
 if(TT._k!==key){TT._k=key;halo(nd?{node:1,id:nd}:e);
  TT.innerHTML=nd?(function(){const n=N.get(nd),a=n.a||{};
   return '<b>node '+nd+'</b><br>'+esc(a.name||'')+
    (a.alias?' · '+esc(a.alias):'')+'<br>'+n.lon.toFixed(5)+', '+
    n.lat.toFixed(5)+(n.state&&n.state!=='base'?'<br><b>'+n.state+'</b>':'');})()
   :tip(e);}
 TT.style.display='block';
 let x=pt.x+14,y=pt.y+14;
 if(x+TT.offsetWidth>box.clientWidth-8)x=pt.x-TT.offsetWidth-14;
 if(y+TT.offsetHeight>box.clientHeight-8)y=pt.y-TT.offsetHeight-14;
 TT.style.left=x+'px';TT.style.top=y+'px';
 box.style.cursor='pointer';});
map.on('mouseout',()=>{TT.style.display='none';halo(null);});

// ---------- lasso: group select, shift, delete
let lasso=null,dragB=null,selSet={n:new Set(),e:new Set()};
const LCR=L.canvas({padding:0.3}).addTo(map);
const LCL=L.polygon([],{color:'#ffd400',weight:2,dashArray:'5 4',
 fillColor:'#ffd400',fillOpacity:.07,interactive:false,
 renderer:LCR}).addTo(map);
const LCG=L.polyline([],{color:'#ffd400',weight:2,dashArray:'2 5',
 interactive:false,renderer:LCR}).addTo(map);
function selCount(){return selSet.n.size+selSet.e.size;}
function inPoly(p,poly){let ins=false;
 for(let i=0,j=poly.length-1;i<poly.length;j=i++){const a=poly[i],b=poly[j];
  if(((a.y>p.y)!==(b.y>p.y))&&
     (p.x<(b.x-a.x)*(p.y-a.y)/(b.y-a.y)+a.x))ins=!ins;}
 return ins;}
function bboxOf(pts){let x0=1e18,y0=1e18,x1=-1e18,y1=-1e18;
 pts.forEach(p=>{x0=Math.min(x0,p.x);y0=Math.min(y0,p.y);
  x1=Math.max(x1,p.x);y1=Math.max(y1,p.y);});return {x0:x0,y0:y0,x1:x1,y1:y1};}
function selBBox(){const pts=[];
 selSet.n.forEach(k=>{const p=pos(k);if(p)
  pts.push(map.latLngToContainerPoint(p));});
 return pts.length?bboxOf(pts):null;}
/* an edge belongs to the group when both ends are inside; its end nodes come
   along so a shift keeps the group connected instead of tearing it apart */
function lassoPick(poly,add){const nn=new Set(),ee=new Set();
 E.forEach(e=>{if(e.dead)return;const A=pos(e.a),B=pos(e.b);if(!A||!B)return;
  if(inPoly(map.latLngToContainerPoint(A),poly)&&
     inPoly(map.latLngToContainerPoint(B),poly))ee.add(e.id);});
 ee.forEach(id=>{const e=E.get(id);if(e){nn.add(e.a);nn.add(e.b);}});
 N.forEach((v,k)=>{if(v.lon==null)return;
  if(inPoly(map.latLngToContainerPoint([v.lat,v.lon]),poly))nn.add(k);});
 if(!add)selSet={n:new Set(),e:new Set()};
 nn.forEach(k=>selSet.n.add(k));ee.forEach(k=>selSet.e.add(k));showGroup();}
function showGroup(){G.hi.clearLayers();
 if(!selCount()){document.getElementById('panel').style.display='none';
  if(!sel)G.hi.clearLayers();return;}
 const yc={color:'#ffd400',weight:6,opacity:.9};
 selSet.e.forEach(id=>{const e=E.get(id);if(!e||e.dead)return;
  const A=pos(e.a),B=pos(e.b);if(A&&B)G.hi.addLayer(L.polyline([A,B],yc));});
 const nc={radius:5,color:'#ffd400',weight:2,fillColor:'#fff',
  fillOpacity:.9,interactive:false};
 selSet.n.forEach(k=>{const p=pos(k);if(p)G.hi.addLayer(L.circleMarker(p,nc));});
 let out=0;
 E.forEach(e=>{if(e.dead||selSet.e.has(e.id))return;
  if(selSet.n.has(e.a)||selSet.n.has(e.b))out++;});
 showPanel('<h3>lasso · '+selSet.e.size+' element(s), '+selSet.n.size+
  ' node(s)</h3><div>drag inside the selection to shift it · lasso again'
  +' to replace, Shift-lasso to add</div>'+
  (out?'<label>'+out+' pipe(s) outside follow their end node</label>':'')+
  '<div class="row"><button id="g-del">delete group</button>'+
  '<button id="g-clear">clear</button></div>');
 document.getElementById('g-del').onclick=selDelete;
 document.getElementById('g-clear').onclick=clearSel;}
function selDelete(){if(!selCount())return msg('nothing selected');
 const ops=[],gone=new Set(selSet.e);
 gone.forEach(id=>{if(E.get(id))ops.push({op:'del_elem',id:String(id)});});
 const used={};                       // nodes a surviving element still needs
 E.forEach(e=>{if(e.dead||gone.has(e.id))return;used[e.a]=1;used[e.b]=1;});
 let pruned=0;
 selSet.n.forEach(k=>{if(used[k]||!N.get(k))return;
  ops.push({op:'del_node',id:String(k)});pruned++;});
 if(!ops.length)return msg('selection holds nothing that can be deleted');
 const ne=gone.size;
 run(ops);clearSel();          // the group no longer exists - drop its marks
 msg(ne+' element(s) + '+pruned+' free node(s) deleted · Ctrl-Z undoes');}
function selShift(dLat,dLon){const ops=[];
 selSet.n.forEach(k=>{const n=N.get(k);if(!n||n.lon==null)return;
  ops.push({op:'move',id:k,lon:+(n.lon+dLon).toFixed(6),
   lat:+(n.lat+dLat).toFixed(6)});});
 if(!ops.length)return msg('no node with coordinates in the selection');
 run(ops);showGroup();refreshNodes();
 msg(ops.length+' node(s) shifted · Ctrl-Z undoes');}
map.on('mousedown',ev=>{
 if(mode!=='lasso'||(ev.originalEvent.button||0)!==0)return;
 const b=selBBox(),p=ev.containerPoint;
 if(b&&p.x>=b.x0-14&&p.x<=b.x1+14&&p.y>=b.y0-14&&p.y<=b.y1+14)
  dragB={p0:p,ll0:ev.latlng,moved:false};
 else lasso={pts:[p],lls:[ev.latlng],add:!!ev.originalEvent.shiftKey};
 map.dragging.disable();TT.style.display='none';});
map.on('mousemove',ev=>{
 if(lasso){lasso.pts.push(ev.containerPoint);lasso.lls.push(ev.latlng);
  LCL.setLatLngs(lasso.lls);}
 else if(dragB){if(ev.containerPoint.distanceTo(dragB.p0)>4)dragB.moved=true;
  LCG.setLatLngs([dragB.ll0,ev.latlng]);}});
map.on('mouseup',ev=>{
 if(lasso){const L0=lasso;lasso=null;LCL.setLatLngs([]);const b=bboxOf(L0.pts);
  if(L0.pts.length<3||b.x1-b.x0<8||b.y1-b.y0<8){   // a click, not a lasso
   const pt=ev.containerPoint,nd=nearNode(pt,10),e=nd?null:nearElem(pt,14);
   if(!L0.add)selSet={n:new Set(),e:new Set()};
   if(nd)selSet.n.add(nd);else if(e){selSet.e.add(e.id);
    selSet.n.add(e.a);selSet.n.add(e.b);}   // so a drag can shift it too
   showGroup();map.dragging.enable();
   msg(selCount()+' node(s), '+selSet.e.size+' element(s) selected');return;}
  lassoPick(L0.pts,L0.add);map.dragging.enable();
  msg(selSet.e.size+' element(s), '+selSet.n.size+
   ' node(s) selected · drag to shift, Delete to remove',4500);return;}
 if(dragB){const d=dragB;dragB=null;LCG.setLatLngs([]);
  map.dragging.enable();
  if(!d.moved)return;
  const p1=map.containerPointToLatLng(ev.containerPoint);
  selShift(p1.lat-d.ll0.lat,p1.lng-d.ll0.lng);return;}
 map.dragging.enable();});
map.on('mouseout',()=>{lasso=null;dragB=null;LCL.setLatLngs([]);
 LCG.setLatLngs([]);map.dragging.enable();});
/* releasing the button outside the map (over the toolbar) must not leave
   panning switched off */
document.addEventListener('mouseup',()=>{if(!lasso&&!dragB)return;
 lasso=null;dragB=null;LCL.setLatLngs([]);LCG.setLatLngs([]);
 map.dragging.enable();});

// ---------- modes
const MODES=['select','move','draw','recon','del','lasso'];
const HINTS={select:'click near a pipe or node to inspect / edit attributes',
 move:'drag the dots - incident pipe lengths are recomputed',
 draw:'click to chain new pipes · snaps to nodes · Esc stops',
 recon:'select a pipe, then click the node an end should attach to',
 del:'click near a pipe (or a free node) to delete it',
 lasso:'draw a loop around a region · drag inside it to shift · Del deletes'
  + ' the pipes plus any node left free'};
function setMode(m){mode=m;draft=null;lasso=null;dragB=null;
 LCL.setLatLngs([]);LCG.setLatLngs([]);
 map.boxZoom[m==='lasso'?'disable':'enable']();
 map.doubleClickZoom[m==='lasso'?'disable':'enable']();
 MODES.forEach(k=>document.getElementById('m-'+k).className=
  k===m?'on':'');
 document.getElementById('hint').textContent=HINTS[m];refreshNodes();}
MODES.forEach(k=>document.getElementById('m-'+k).onclick=()=>setMode(k));

// ---------- undo / redo
function doUndo(){const u=undoS.pop();if(!u)return;
 u.inv.forEach(o=>applyOp(o));pend.push(...u.inv);redoS.push(u);
 if(sel&&sel.kind==='elem'&&!E.get(sel.id))clearSel();
 if(selCount())showGroup();
 refreshNodes();setDirty();}
function doRedo(){const u=redoS.pop();if(!u)return;
 u.fwd.forEach(o=>applyOp(o));pend.push(...u.fwd);undoS.push(u);
 if(selCount())showGroup();
 refreshNodes();setDirty();}
document.getElementById('undo').onclick=doUndo;
document.getElementById('redo').onclick=doRedo;

// ---------- save / rebuild
function remapIds(m){const fix=id=>{const s=String(id);return m[s]||s;};
 const nn=new Map(),ne=new Map();
 N.forEach((v,k)=>{nn.set(fix(k),v);});
 E.forEach((v,k)=>{const k2=fix(k);v.id=k2;v.a=fix(v.a);v.b=fix(v.b);
  ne.set(k2,v);if(v.lyr)v.lyr.eid=k2;});
 N.clear();nn.forEach((v,k)=>N.set(k,v));
 E.clear();ne.forEach((v,k)=>E.set(k,v));}
async function post(url,body){const r=await fetch(url,{method:'POST',
 headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
 const j=await r.json().catch(()=>({error:'bad response '+r.status}));
 if(j.error)throw new Error(j.error);return j;}
async function doSave(asNew){if(busy)return;
 if(!pend.length)return msg('nothing to save');
 const note=prompt((asNew?'Note for the new version manifest':'Note for '+
  'this save')+'\n(what did you change?)','manual visual edits');
 if(note===null)return;
 busy=true;msg('saving '+pend.length+' operations…',0);
 try{const r=await post('/api/save',{topo:TOPO,version:VER,ops:pend,
   note:note,new_version:asNew});
  if(!r.ok){busy=false;return msg('REJECTED · '+((r.errors||[]).concat(
   r.problems||[])).slice(0,4).join(' | '),12000);}
  remapIds(r.idmap||{});pend=[];undoS=[];redoS=[];VER=r.version;  document.getElementById('dl').href='/api/xml?topo='+TOPO+'&version='+VER;
  document.title=TOPO+' editor '+VER;
  document.getElementById('who').innerHTML='<b>'+TOPO+'</b> '+VER+
   ' <span id="dirty"></span>';
  refreshNodes();setDirty();busy=false;
  msg('saved -> '+r.path+(r.problems.length?' · notes: '+r.problems.
   slice(0,3).join(' ; '):'')+(r.warnings&&r.warnings.length?' · '+
   r.warnings.length+' note(s): '+r.warnings.slice(0,3).join(' ; '):''),
   r.warnings&&r.warnings.length?16000:8000);}
 catch(e){busy=false;msg('save failed: '+e.message,9000);}}
document.getElementById('save').onclick=()=>doSave(false);
document.getElementById('savenew').onclick=()=>doSave(true);
const LOG=document.getElementById('log');
async function rebuild(){try{const r=await post('/api/rebuild',{topo:TOPO,
 version:VER});
 if(!r.started)return msg('a rebuild is already running');}
 catch(e){return msg('rebuild failed: '+e.message);}
 LOG.style.display='block';let last=0;
 const t=setInterval(async()=>{try{const s=await(await fetch(
  '/api/status')).json();
  LOG.textContent=(s.log||[]).slice(last).join('\n')+(s.done?
   '\n=== '+s.done:'');last=(s.log||[]).length;
  if(s.done){clearInterval(t);msg('rebuild '+s.done,6000);}}
  catch(e){}},2500);}
document.getElementById('rebuild').onclick=rebuild;

// ---------- keys
document.addEventListener('keydown',ev=>{
 if(ev.target.tagName==='INPUT')return;
 const c=ev.ctrlKey||ev.metaKey;
 if(c&&ev.key.toLowerCase()==='z'){ev.preventDefault();
  ev.shiftKey?doRedo():doUndo();return;}
 if(c&&ev.key.toLowerCase()==='s'){ev.preventDefault();doSave(false);
  return;}
 if(ev.key==='Escape'){draft=null;clearSel();return;}
 if(ev.key==='Delete'||ev.key==='Backspace'){
  if(selCount()){selDelete();return;}
  if(sel&&sel.kind==='elem')delElem(sel.id);else if(sel&&sel.kind==='node')
   delNode(sel.id);return;}
 const i=['1','2','3','4','5','6'].indexOf(ev.key);
 if(i>=0)setMode(MODES[i]);});

// ---------- load
(async function(){msg('loading '+TOPO+' …',0);
 const s=await(await fetch('/api/state?topo='+TOPO)).json();
 if(s.error)return msg('load failed: '+s.error,0);
 VER=s.version;
 document.getElementById('dl').href='/api/xml?topo='+TOPO+'&version='+VER;
 document.title=TOPO+' editor '+VER;
 s.nodes.forEach(([id,lon,lat,a])=>N.set(String(id),
  {lon:lon,lat:lat,a:a,state:'base'}));
 const pre=s.prefix||[];
 s.elems.forEach(([id,t,a,b,col,info,attrs,r0,r1])=>{
  const nm=attrs.name||'';
  const e={id:String(id),t:t,a:String(a),b:String(b),col:col,info:info,
   attrs:attrs,rattrs:[r0||{connection:'0'},r1||{connection:'1'}],
   link:col==='#3b82f6',
   state:pre.some(p=>nm.startsWith(p))?'new':'base'};
  e.len=elen(e);E.set(e.id,e);});
 let i=0;const all=[...E.values()];
 (function batch(){const t0=performance.now();
  while(i<all.length&&performance.now()-t0<40)redraw(all[i++]);
  if(i<all.length)requestAnimationFrame(batch);
  else{refreshNodes();msg(all.length+' elements · '+N.size+
   ' nodes · '+s.version,3500);setDirty();}})();
 const leg=L.control({position:'bottomleft'});
 leg.onAdd=function(){const d=L.DomUtil.create('div','legend');
  d.innerHTML='<b>'+esc(s.version)+'</b><br>'+
   '<i style="background:#a855f7"></i>project-attributed<br>'+
   '<i style="background:#009e73"></i>source-verified<br>'+
   '<i style="background:#ffffff;border:1px solid #999"></i>unverified'+
   '<br><i style="background:#d7191c"></i>inserted / new<br>'+
   '<i style="background:#3b82f6"></i>connector<br>'+
   '<i style="background:#ff6d00"></i>edited here<br>'+
   '<i style="background:#ffd400"></i>selected · zoom in for node dots';
  return d;};leg.addTo(map);setMode('select');})();
</script></body></html>
"""
