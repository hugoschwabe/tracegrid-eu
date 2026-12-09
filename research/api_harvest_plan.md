# API Harvest Plan — where, how, what

Goal: pull structured machine data (no scraping, no bot-blocks) for the object classes with the biggest atlas gaps. All endpoints keyless, polite (1 req/s, cached, hashed, `raw/`-archived like all research docs). Everything lands as `sources/research/api_<id>/` with meta.json + `.tier_overrides.json` entry (tier 3 = B), then `ingest`/`index`.

## 1. Where + what

| # | Endpoint (where) | What we pull | Feeds (atlas objects) | Tier |
|---|---|---|---|---|
| 1 | GIE AGSI+ API `https://agsi.gie.eu/api/assets` (+ `/aggregated`) | full UGS register: name, operator, country, working gas, max injection/withdrawal, cushion gas | 237 UGS nodes (existence, capacity, alias) | B |
| 2 | GIE ALSI+ API `https://alsi.gie.eu/api/assets` | LNG terminals: name, operator, country, send/regas capacity, tanks | 58 LNG nodes | B |
| 3 | TYNDP 2024 gas project list (XLSX download on tyndp.entsog.eu) | project id/name, TYNDP code, member states, length, **DN/pressure**, CAPEX, commissioning year, status (PCID/PMI), start/end points | CH4 route/DN gaps, new-build vs existing check | B |
| 4 | TYNDP 2024 H2 project list (XLSX, same portal, H2 edition) | H2 project id, **new vs repurposed**, length, DN, pipeline corridor, year | H2 pipes RP/NB validation, alias project ids (spec §17 O-1) | B |
| 5 | EU H2 Infrastructure Map backend (`hydrogen-map.ec.europa.eu` JSON/GeoJSON layers, incl. downloadable scenario network) | H2 network geometry per scenario year, EHB project ids | H2 route gaps (IT/ES/FR/DE backbone) | B |
| 6 | ENTSOG Transparency Platform JSON `transparency.entsog.eu/api/v1` (points, technical data, indicators) | IP list with coordinates, design capacity, direction; some DN/pressure technical fields | cross-border IC nodes (202), route existence checks | B |
| 7 | Open Power System Data `opsd.eu` power_plants CSV | plant name, tech, capacity, lat/lon, **ENTSO-E UUID** | 551 TPP nodes (200 already carry ids → direct join) | B |
| 8 | data.europa.eu CKAN API `data.europa.eu/api/hub/search/datasets?q=...` | discovery only: dataset distributions per country keyword (gas/hydrogen network) | backlog feeding into `links`-style harvest | B (per dataset) |

Not used: ENTSO-E Transparency API (needs token), GEM (C-tier), OSM (dropped).

## 1b. Verified endpoint status (probed 2026-11-11)

| Endpoint | Status | Exact URL |
|---|---|---|
| AGSI+ assets | ✅ live JSON | `https://agsi.gie.eu/api/assets` |
| ALSI+ assets | ✅ live JSON | `https://alsi.gie.eu/api/assets` |
| TYNDP 2024 Annex A (projects) | ✅ on entsog.eu | `https://www.entsog.eu/sites/default/files/2026-03/TYNDP%202024%20Annex%20A%20-%20List%20of%20projects_0.xlsx` |
| TYNDP 2024 Annex C1 (CH4 caps) | ✅ | `.../2026-03/TYNDP%202024_Annex%20C1_Natural%20Gas%20Infrastructure%20Capacities.xlsx` |
| TYNDP 2024 Annex C2 (H2 caps) | ✅ | `.../2026-03/TYNDP%202024_Annex%20C2_Hydrogen%20Infrastructure%20Capacities.xlsx` |
| TYNDP 2026 Annex A1 (draft) | ✅ | `.../2026-10/INV0460-26%20TYNDP%202026%20Annex%20A%20List%20of%20Projects%20rev4.xlsx` |
| TYNDP 2026 Annex C1/C2 (draft) | ✅ | `.../2026-10/AnnexC1_CH4_TYNDP2026.xlsx`, `.../AnnexC2_H2_TYNDP2026_0.xlsx` |
| ENTSOG Transparency API | ⚠️ 400 without params | `/api/v1/indicators` requires `indicator,geography,date,licence` (licence = free registration) — defer |
| data.europa.eu CKAN hub | ⚠️ 400 | retry with `Accept: application/json` header |
| OPSD power plants | ❌ DROPPED | real host `data.open-power-system.org` works but "latest" snapshots are 2020-10-01/2020-08-25 (project stalled) → violates 5y freshness rule |
| H2 Infrastructure Map backend | ❌ DEFERRED | hydrogen-map.ec.europa.eu unreachable from this network (DNS + webfetch); EHB fallback also dead |
| ENTSOG Transparency API | ⚠️ DEFERRED | needs free licence key registration at transparency.entsog.eu (manual step) |

### Harvested 2026-11-11 via `pipeline_research.py api` (all ✅, tier B, promoted + indexed)
- `api:agsi_assets` / `api:alsi_assets`: GIE country-level aggregate trees (per-site endpoints need API key) → 25/18 CSV rows (EU + per-country storage/LNG capacities, gas day 2026-11-10).
- `api:tyndp2024_annexA/C1/C2` + `api:tyndp2026_annexA1/C1/C2`: project lists + CH4/H2 capacity annexes as XLSX (ingest `a_xlsx` extracted all 16 new files; index now 740 docs / 614,536 blocks).

## 2. How (pipeline changes)

New `api` command in `research/pipeline_research.py`:

1. `api list` — show endpoints + last-fetched timestamps.
2. `api fetch <id|all>` — GET each endpoint (browser UA for portal HTML→file link discovery where the direct URL drifts, e.g. TYNDP XLSX), save verbatim to `raw/api_<id>/` + `meta.json` (url, accessed_at, sha256, http_status). Registry entry `api:<id>`, tier B, `origin: 'api'`.
3. `api convert <id|all>` — normalise to flat tables under `sources/research/api_<id>/`:
   - AGSI/ALSI JSON → `storage.csv` / `lng.csv` (columns: name, operator, cc, working_gas_mwh, injection_mwh_day, lat/lon if present)
   - TYNDP XLSX → `tyndp_gas.csv`, `tyndp_h2.csv` (project_id, name, cc_list, length_km, dn_mm, pressure, status, year, start, end, new_or_repurposed)
   - H2 map GeoJSON → `h2_network_<scenario>.geojson` (kept as geojson so `catalog.py` picks up geo features)
   - OPSD CSV → filter EU + gas/h2-relevant techs → `power_plants.csv` (entsoe_id kept for direct join)
   - ENTSOG TP JSON → `ip_points.csv`
   - every table ships with `README.txt` (source URL, retrieval date, column glossary) so `prove.py` quotes resolve.
4. Promote is automatic for `api_*` (same tier-override mechanism); then `ingest` + `index`.

Join keys for later evidence generation: UGS/LNG by normalized name+cc; TPP by ENTSO-E UUID; H2 projects by EHB/alias project id (tests spec O-1 hypothesis); TYNDP gas by name+length+corridor fuzzy match.

## 3. Order of execution

1. 1+2 (AGSI/ALSI) — trivial JSON, instant UGS/LNG coverage → ingest test.
2. 3+4 (TYNDP XLSX) — biggest route/DN/H2 value; needs link discovery on tyndp.entsog.eu.
3. 7 (OPSD) — one CSV, TPP join win.
4. 5 (H2 map layers) — reverse-engineer map backend; fallback: downloadable layer zip from the site.
5. 6 (ENTSOG TP) — JSON endpoints undocumented; probe `/api/v1/` listing.
6. 8 (CKAN) — discovery wave feeding existing `check→triage→fetch` chain.

Success criteria: UGS+LNG class coverage ≥90% with B-evidence; ≥1 geo feature source for H2 routes; TPP id-join verified on the 200 known; all files hashed + tier-overridden + in FTS index.

## 4. UPDATE 2026-11-12 — DONE with GIE API key (see research/.secrets, x-key header)

- `GET https://agsi.gie.eu/api/assets` + `x-key` -> FULL per-site tree (EU>country>operator>site)
  with lat/lon, type (DSR/AQ/CA), WGV, fill%, inj/wdr capacities -> 127 UGS sites.
- `GET https://alsi.gie.eu/api/assets` + `x-key` -> 39 LNG terminals with lat/lon, type,
  inventory, send-out, DTMI/DTRS, contracted/available capacity.
- Converter: `research/convert_registers.py` -> `raw/api_agsi_sites/agsi_ugs_sites.csv`,
  `raw/api_alsi_sites/alsi_lng_sites.csv` (raw JSON kept next to them for provenance).
- Registered tier 3 (config TIER_RULES += agsi/alsi). Re-ingest manifest_hash=42bdf60abc2dee14,
  FTS 950 docs, catalog 173,408 feats, joins rebuilt.
- TPP pivot (ENTSO-E UR key takes days): WRI Global Power Plant Database v1.3.0
  (datasets.wri.org, tier 4 supplement per Aufgabenstellung §3/§6) ->
  `raw/wri_gppd/global_power_plant_database.csv`, 34,936 plants, 3,998 gas (520 EU).
  ISO3 country mapping added to catalog._cc.
- infra_feats after rebuild: ugs 9, lng 5, tpp 58, cs 9, ic 15 matches — low hitrate is a
  finding: topology infra-node coordinates are coarse; per-object check must use
  name-based matching + register attrs, not proximity alone.
