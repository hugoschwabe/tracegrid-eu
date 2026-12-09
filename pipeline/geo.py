import math
import struct

from pyproj import Transformer

_to_wgs = Transformer.from_crs("EPSG:3035", "EPSG:4326", always_xy=True)


def to_wgs(x, y):
    return _to_wgs.transform(x, y)   # -> lon, lat


def km_between(lon1, lat1, lon2, lat2):
    R = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R * math.asin(math.sqrt(a))


# ---------- shapefile (polygons) ----------

def read_dbf(path):
    with open(path, "rb") as f:
        hdr = f.read(32)
        nrec = struct.unpack("<I", hdr[4:8])[0]
        hlen = struct.unpack("<H", hdr[8:10])[0]
        rlen = struct.unpack("<H", hdr[10:12])[0]
        fields = []
        f.seek(32)
        while True:
            fd = f.read(32)
            if fd[0:1] == b"\r":
                break
            name = fd[:11].split(b"\x00")[0].decode("latin-1")
            typ = chr(fd[11])
            size = fd[16]
            fields.append((name, typ, size))
        f.seek(hlen)
        recs = []
        for _ in range(nrec):
            row = f.read(rlen)
            if not row or row[0:1] == b"*":
                continue
            off = 1
            r = {}
            for name, typ, size in fields:
                raw = row[off:off + size]
                off += size
                if typ in ("N", "F"):
                    s = raw.decode("latin-1").strip()
                    try:
                        r[name] = float(s) if "." in s else int(s)
                    except ValueError:
                        r[name] = None
                else:
                    r[name] = raw.decode("latin-1", "replace").strip()
            recs.append(r)
        return recs


def read_shp_polygons(path):
    """Return list (per record) of list of rings [(x,y),...]; None for null shape."""
    out = []
    with open(path, "rb") as f:
        f.seek(100)                          # skip file header
        f.seek(0, 2)
        total = f.tell()
        f.seek(100)
        while f.tell() < total:
            rh = f.read(8)
            if len(rh) < 8:
                break
            clen = struct.unpack(">I", rh[4:8])[0] * 2
            rec = f.read(clen)
            if len(rec) < 4:
                break
            st = struct.unpack("<i", rec[:4])[0]
            if st == 0:
                out.append(None)
                continue
            rings = _poly_rings(rec, 3 if st == 15 else 2)
            out.append(rings)
    return out


def _poly_rings(rec, dim):
    """Parse polygon/multipatch content; auto-detect presence of record bbox."""
    for hdr in (68, 36, 4):
        if len(rec) < hdr + 8:
            continue
        nparts, npts = struct.unpack("<ii", rec[hdr:hdr + 8])
        need = hdr + 8 + 4 * nparts + dim * 8 * npts
        if nparts < 0 or npts < 0 or need != len(rec):
            continue
        parts = struct.unpack(f"<{nparts}i", rec[hdr + 8:hdr + 8 + 4 * nparts])
        vals = struct.unpack(f"<{npts * dim}d", rec[hdr + 8 + 4 * nparts:need])
        coords = list(zip(vals[0::dim], vals[1::dim]))
        rings = []
        for i, p in enumerate(parts):
            end = parts[i + 1] if i + 1 < nparts else npts
            rings.append(coords[p:end])
        return rings
    return []


def point_in_ring(x, y, ring):
    inside = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i]
        xj, yj = ring[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def point_in_rings(x, y, rings):
    """rings: outer rings + holes in shapefile order (even-odd)."""
    c = 0
    for r in rings:
        if point_in_ring(x, y, r):
            c += 1
    return c % 2 == 1


class CountryIndex:
    """Point-in-polygon over NUTS level-0 country polygons (WGS84 lon/lat)."""

    def __init__(self, shp_path):
        import os
        dbf = str(shp_path)[:-4] + ".dbf"
        recs = read_dbf(dbf)
        polys = read_shp_polygons(shp_path)
        self.polys = []
        for r, p in zip(recs, polys):
            if p and r.get("LEVL_CODE") == 0:
                xs = [pt[0] for ring in p for pt in ring]
                ys = [pt[1] for ring in p for pt in ring]
                self.polys.append((r["CNTR_CODE"], min(xs), min(ys), max(xs), max(ys), p))

    def country(self, lon, lat):
        for cc, x0, y0, x1, y1, p in self.polys:
            if x0 <= lon <= x1 and y0 <= lat <= y1 and point_in_rings(lon, lat, p):
                return cc
        return None


class NutsIndex:
    """Level-3 NUTS polygons, bucketed by country for speed."""

    def __init__(self, shp_path):
        import os
        recs = read_dbf(str(shp_path)[:-4] + ".dbf")
        polys = read_shp_polygons(shp_path)
        self.by_cc = {}
        for r, p in zip(recs, polys):
            if p and r.get("LEVL_CODE") == 3:
                cc = r["CNTR_CODE"]
                xs = [pt[0] for ring in p for pt in ring]
                ys = [pt[1] for ring in p for pt in ring]
                self.by_cc.setdefault(cc, []).append(
                    (r["NUTS_ID"], min(xs), min(ys), max(xs), max(ys), p))

    def nuts3(self, lon, lat, cc):
        for nid, x0, y0, x1, y1, p in self.by_cc.get(cc, []):
            if x0 <= lon <= x1 and y0 <= lat <= y1 and point_in_rings(lon, lat, p):
                return nid
        return None


# ---------- WKB (gpkg geometry) ----------

def _tail_pts(b, rng):
    """ArcGIS-style curve blobs: last record '01 <kind:4> <n:4>' followed by
    n points of 16/24/32 bytes filling the tail exactly."""
    for stride in (32, 24, 16):
        h = len(b) - 9
        while h >= 1:
            if b[h] == 1 and b[h + 3] == 0 and b[h + 4] == 0:
                n = struct.unpack("<I", b[h + 5:h + 9])[0]
                if 1 <= n <= 20000 and h + 9 + n * stride == len(b):
                    step = stride // 8
                    vals = struct.unpack("<" + str(n * step) + "d", b[h + 9:])
                    pts = list(zip(vals[0::step], vals[1::step]))
                    if not rng or all(rng[0] <= x <= rng[1] and rng[2] <= y <= rng[3]
                                      for x, y in pts):
                        return 2, pts
                    break
            h -= 1
    return None, []


def wkb_parse(b, rng=None):
    """Return (base_kind, [(x,y),...]) flattened over all parts. Handles Z/M via type offsets."""
    if not b or len(b) < 5:
        return None, []
    if b[:4] == b"GPKS":                     # gpkg magic header (legacy check)
        env_ind = struct.unpack("<i", b[20:24])[0]
        env_len = {0: 0, 1: 32, 2: 48, 3: 48, 4: 64}.get(env_ind, 0)
        b = b[24 + env_len:]
    elif b[:2] == b"GP" and len(b) >= 8:     # GeoPackageBinary: 'GP' ver flags srs(4)
        env_ind = (b[3] >> 1) & 0x07
        env_len = {0: 0, 1: 32, 2: 48, 3: 48, 4: 64}.get(env_ind, 0)
        b = b[8 + env_len:]
    if len(b) < 5:
        return None, []
    e = "<" if b[0] == 1 else ">"
    coords = []

    def rd(off, e):
        kind = struct.unpack(e + "I", b[off:off + 4])[0]
        base = kind % 1000
        extra = 16 if kind >= 3000 else (8 if kind >= 1000 else 0)
        off += 4
        if base == 1:
            v = struct.unpack(e + "2d", b[off:off + 16])
            coords.append(v)
            return off + 16 + extra
        if base in (2, 3):
            n = struct.unpack(e + "I", b[off:off + 4])[0]
            off += 4
            stride = 16 + extra
            for _ in range(n):
                coords.append(struct.unpack(e + "2d", b[off:off + 16]))
                off += stride
            return off
        if base in (4, 5, 6, 7):
            n = struct.unpack(e + "I", b[off:off + 4])[0]
            off += 4
            for _ in range(n):
                pk = struct.unpack("<I", b[off + 1:off + 5])[0] if off + 5 <= len(b) else 0
                if (b[off] in (0, 1) and pk < 0x10000 and pk % 1000 in (1, 2, 3, 4, 5, 6, 7)
                        and pk != 0):
                    off = rd(off + 1, "<" if b[off] == 1 else ">")
                else:
                    off = rd(off, e)
            return off
        return len(b)

    try:
        rd(1, e)
    except struct.error:
        pass
    if not coords:
        base2, pts = _tail_pts(b, rng)
        if pts:
            return base2, pts
    base = struct.unpack(e + "I", b[1:5])[0] % 1000
    return base, coords


# ---------- spatial grid ----------

class Grid:
    def __init__(self, cell_km=10.0):
        self.cell = cell_km / 111.0
        self.cells = {}

    def add(self, lon, lat, val):
        k = (int(lon / self.cell), int(lat / self.cell))
        self.cells.setdefault(k, []).append((lon, lat, val))

    def near(self, lon, lat, max_km):
        r = int(max_km / 111.0 / self.cell) + 1
        cx, cy = int(lon / self.cell), int(lat / self.cell)
        best = (float("inf"), None)
        for i in range(cx - r, cx + r + 1):
            for j in range(cy - r, cy + r + 1):
                for (x, y, v) in self.cells.get((i, j), ()):
                    d = km_between(lon, lat, x, y)
                    if d < best[0]:
                        best = (d, v)
        return best if best[0] <= max_km else (None, None)


def clusters(points, eps_km):
    """Union-find clustering: points = [(id, lon, lat)]. Returns {id: cluster_id}."""
    g = Grid(cell_km=eps_km)
    parent = {p[0]: p[0] for p in points}

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for pid, lon, lat in points:
        near = g.near(lon, lat, eps_km)
        if near[1] is not None:
            union(pid, near[1])
        g.add(lon, lat, pid)
    return {pid: find(pid) for pid, _, _ in points}
