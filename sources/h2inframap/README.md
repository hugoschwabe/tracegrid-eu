# h2inframap.eu — ENTSOG Hydrogen Infrastructure Map (backend access)

The interactive map at <https://www.h2inframap.eu/#map> is an ArcGIS Experience
Builder app. Its content is served by a **public ArcGIS FeatureServer** — every
layer can be read with a plain HTTP GET, no token, no scraping of the JS app.

## Discovery chain (kept for reference)

| step | id | what |
| --- | --- | --- |
| page | `https://www.h2inframap.eu/` | embeds `https://experience.arcgis.com/experience/406fcfc1e7824b7eb60e04cfd1329d0b/` |
| experience item | `406fcfc1e7824b7eb60e04cfd1329d0b` | "Hydrogen Infrastructure Map EXB Q4 2025", owner `ENTSOGSysDev` → `.../content/items/<id>/data?f=json` → single data source `WEB_MAP` |
| web map item | `053ad0c8c3b74ff59128ca7cbc32c227` | "Hydrogen Infrastructure Map 2025Q4 v15" → 8 operational layers, all on one service |
| feature service | `https://services9.arcgis.com/xSsJeibXqRtsnmY7/arcgis/rest/services/Hydrogen_Infrastructure_Map_2024Q4_WFL1/FeatureServer` | the actual data (name still says 2024Q4, content is the 2025Q4 release) |

## Layers (counts as of 2026-11-30)

| id | layer | geometry | features |
| --- | --- | --- | --- |
| 7 | Transmission | polyline | 235 |
| 6 | High Pressure Distribution | polyline | 18 |
| 0 | Distribution (projects) | point | 57 |
| 1 | Demand And Production | point | 286 |
| 2 | Terminals And Ports | point | 34 |
| 3 | Storage | point | 77 |
| 4 | Capitals | point | 31 |
| 5 | BigCities | point | 48 |

Fields on the two line layers (names truncated to 10 chars by the publisher):
`Project_Na(me)`, `Promoter_N(ame)`, `Project_Ty(pe)` = New / Conversion of
existing infrastructure / Mix, `Maturity_S(tatus)`, `Commission` (first
commissioning, e.g. `12/2027`), `Share_of_t(hydrogen)` (`100`, `10`,
`Hydrogen blends`, …), `Increment` / `Peak_Incre` (GWh/d), `Location`,
`Descriptio(n)`, `Website`, `PCI_PMI` (PCI / PMI / No), `Shape__Length`.

## Query examples

```bash
S=https://services9.arcgis.com/xSsJeibXqRtsnmY7/arcgis/rest/services/Hydrogen_Infrastructure_Map_2024Q4_WFL1/FeatureServer

# everything, as GeoJSON in WGS84 (page through with resultOffset, max 2000/req)
curl "$S/7/query?where=1=1&outFields=*&returnGeometry=true&f=geojson&resultRecordCount=1000"

# only PCI transmission projects, no geometry
curl "$S/7/query?where=PCI_PMI='PCI'&outFields=Project_Na,Commission&f=json&returnGeometry=false"

# counts
curl "$S/6/query?where=1=1&returnCountOnly=true&f=json"
```

`scratchpad/h2inframap_fetch.py` pulls all eight layers into this folder
(`<layer>.geojson`, `fields.json`) and derives `edges.csv` / `nodes.csv`.

## What this data is — and is not

* It is a **project catalogue**, not a network model: one feature per project
  (253 line features, 184 distinct transmission project names — multi-part
  projects such as "German Core Network (16)/(17)" appear as several features
  and as MultiLineStrings). There are **no node ids and no connectivity**:
  snapping the 1081 line endpoints onto an ~11 m grid only produces 143 shared
  points, so an edge list cannot be derived from it.
* 2 of the 253 line features have attributes but **no geometry**.
* `Shape__Length` is empty for 72 of 253 features and is planar Web-Mercator
  length (inflated at European latitudes) — recompute lengths geodesically.
* The same ArcGIS organisation does expose a real node/edge graph, but it is
  **natural gas**, not hydrogen: `Nodes` (249 points, `Code`, `Category` =
  Hub / Storage / LNGTerminals / …) and `Arcs` (403 lines with `Origin`/`Term`
  codes, every code resolves — 0 dangling refs), plus
  `UpdateAGOL/GazSystems2D` (522 pts) + `UpdateAGOL/Polylines_NemoTopology`
  (618 lines) and the scenario tables `lineinfo` / `pointinfo` / `IPFlowsv2`
  (TYNDP 2018 BESTLOW etc.).

## Cross-check against our topology (v0016)

`scratchpad/h2inframap_vs_v0016.py` and `scratchpad/h2inframap_gaps.py`
(length-weighted, sampled every ~5 km, lat-corrected km):

* h2inframap corridors: 81 274 km drawn; **90 %** lie within 10 km of a pipe in
  our H2 topology, 4 % are more than 50 km away.
* our base pipes: 89 % within 10 km of an h2inframap corridor.
* our **newly inserted** pipes: 76 % within 10 km, 59 % within 2 km.
* `reports/h2inframap_gaps.csv` ranks every corridor feature by kilometres with
  no pipe of ours within 10 km. Largest uncovered projects: SmartSwitch (BG)
  2 365 km, Greek transmission retrofit 1 185 km, Nordic Hydrogen Route
  Bothnian Bay Swedish part 701 + 547 km, Spanish hydrogen backbone 2030 (PCI
  network) 284 km, IGB 3to5 240 km, Baltic Sea Hydrogen Collector section A
  199 km.
