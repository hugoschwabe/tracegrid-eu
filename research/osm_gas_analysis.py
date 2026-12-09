import json, sqlite3, math
from collections import defaultdict
from pathlib import Path
import numpy as np
from pyproj import Transformer

ways = json.load(open('/tmp/eu_gas_pipes.json'))['elements']
world = json.load(open('/tmp/world.geo.json'))['features']

t35 = Transformer.from_crs('EPSG:4326', 'EPSG:3035', always_xy=True)

def pip(lon, lat, ring):
    inside = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i]; xj, yj = ring[j]
        if (yi > lat) != (yj > lat) and lon < (xj - xi) * (lat - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside

bbox = []
for f in world:
    g = f['geometry']
    outers = g['coordinates'] if g['type'] == 'Polygon' else [mp[0] for mp in g['coordinates']]
    xs = [p[0] for r in outers for p in r]; ys = [p[1] for r in outers for p in r]
    bbox.append((f['id'], min(xs), max(xs), min(ys), max(ys), outers))

def country(lon, lat):
    for cc, x0, x1, y0, y1, outers in bbox:
        if x0 <= lon <= x1 and y0 <= lat <= y1:
            for ring in outers:
                if pip(lon, lat, ring):
                    return cc
    return '??'

stats = defaultdict(lambda: dict(ways=0, km=0.0, op=0, name=0))
allxy = []
for w in ways:
    geom = w.get('geometry')
    if not geom or len(geom) < 2:
        continue
    lon = geom[len(geom)//2]['lon']; lat = geom[len(geom)//2]['lat']
    cc = country(lon, lat)
    s = stats[cc]
    s['ways'] += 1
    t = w['tags']
    if t.get('operator') or t.get('operator:xx'): s['op'] += 1
    if t.get('name') or t.get('ref'): s['name'] += 1
    pts = t35.transform(np.array([p['lon'] for p in geom]), np.array([p['lat'] for p in geom]))
    xy = np.stack(pts, 1)
    s['km'] += float(np.hypot(*(xy[1:] - xy[:-1]).T).sum()) / 1000
    allxy.append(xy)

osm = np.vstack(allxy).astype(np.float32)
cell = 20000.0
grid = defaultdict(list)
for i, (x, y) in enumerate(osm):
    grid[(int(x // cell), int(y // cell))].append(i)
idx = {k: osm[np.array(v)] for k, v in grid.items()}

con = sqlite3.connect(Path(__file__).resolve().parent.parent / 'work' / 'topology.db')
rows = con.execute("select country, mid_lon, mid_lat from elements where topology='CH4' and type='pipe' and mid_lon is not null").fetchall()
tp_xy = np.array(t35.transform(np.array([r[1] for r in rows]), np.array([r[2] for r in rows])), dtype=np.float32).T

dist = np.full(len(tp_xy), np.inf)
tp_cell = defaultdict(list)
for i, (x, y) in enumerate(tp_xy):
    tp_cell[(int(x // cell), int(y // cell))].append(i)
for (cx, cy), ids in tp_cell.items():
    cand = []
    for dx in (-1,0,1):
        for dy in (-1,0,1):
            if (cx+dx, cy+dy) in idx: cand.append(idx[(cx+dx, cy+dy)])
    if not cand: continue
    C = np.vstack(cand)
    P = tp_xy[np.array(ids)]
    d = np.linalg.norm(P[:,None,:]-C[None,:,:], axis=2).min(1)
    dist[np.array(ids)] = d
dist_km = dist/1000

tot_km = sum(s['km'] for s in stats.values())
print(f"OSM gas ways: {len(ways)}  total km: {tot_km:,.0f}")
print(f"{'cc':>3} {'ways':>5} {'km':>8} {'op%':>4} {'name%':>6}")
for cc, s in sorted(stats.items(), key=lambda kv: -kv[1]['km']):
    if s['km'] < 100 and cc != '??': continue
    print(f"{cc:>3} {s['ways']:>5} {s['km']:>8,.0f} {100*s['op']//max(s['ways'],1):>4} {100*s['name']//max(s['ways'],1):>6}")
print('\nCH4 pipe midpoints -> nearest OSM gas vertex:')
for lim in (2, 5, 10, 25, 50):
    print(f"  <{lim:>2} km: {100*np.mean(dist_km<lim):5.1f}%")
ccs = [r[0] for r in rows]
for cc in ('DE','PL','ES','FR','IT','CZ','AT','NL','BE','HU'):
    m = np.array([c == cc for c in ccs])
    if m.sum():
        print(f"  {cc}: n={m.sum():>5}  <10km={100*np.mean(dist_km[m]<10):5.1f}%  <25km={100*np.mean(dist_km[m]<25):5.1f}%")
